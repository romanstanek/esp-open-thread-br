"""Synthetic campaign and simultaneous tap evidence. Never access a device."""
import json
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
from handoff_taps import inspect_edge, inventory, review_taps
from handoff_rotation import MODES, schedule
from handoff_tap_fixture import INVENTORY, make_tap

all_passes = runpy.run_path(str(HERE / "handoff_trial.py"))["all_passes"]


class CampaignTap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        all_passes(cls.root)
        cls.campaign, cls.taps = cls.root / "campaign", cls.root / "taps"
        cls.taps.mkdir()
        (cls.taps / "inventory.json").write_text(json.dumps(INVENTORY))
        for mode in MODES:
            for alternate in (False, True):
                session = mode + ("-alternate" if alternate else "-first")
                (cls.taps / session).mkdir()
                for a, b, _ in schedule(alternate):
                    stem = cls.campaign / session / ("session-" + a + b)
                    data = make_tap(stem.with_suffix(".ping").read_text(), a, b, staged=mode == "staged",
                                    large=stem.with_suffix(".large").read_text())
                    (cls.taps / session / (stem.name + ".pcap")).write_bytes(data)
        cls.stem = cls.campaign / "staged-first/session-mp"
        cls.large = cls.stem.with_suffix(".large").read_text()
        cls.ping = cls.stem.with_suffix(".ping").read_text()

    def edge(self, data):
        path = self.root / "test.pcap"
        path.write_bytes(data)
        return inspect_edge(self.stem, path, INVENTORY, "staged", "m", "p", "UTC")[0]

    def test_campaign(self):
        result = review_taps(self.campaign, self.taps, self.root, zone="UTC")
        self.assertEqual((result["trials"], result["sustained"], result["final_on_survivor"],
                          result["staged_guard_on_survivor"]), (48, 48, 48, 24))
        self.assertEqual((result["preflight_replies"], result["small_requests"], result["small_replies"]),
                         (144, 1440, 1440))
        output = subprocess.check_output([sys.executable, HERE.parent / "tools/handoff_taps.py",
                                          self.campaign, self.taps, "--build-root", self.root, "--zone", "UTC"])
        self.assertEqual(json.loads(output), result)
        for key, row in result["events"].items():
            self.assertEqual(row["first_new_request"], 10)
            self.assertEqual(row["preflight_paths"], {"old->old": 3})
            self.assertGreater(row["withdrawal_ra"]["command_to_ra_ns"], 0)
            self.assertEqual(row["withdrawal_ra"]["old_requests_after"],
                             [] if key.startswith("staged") else [9])
        for private in ("fe80:", "fd11:", "fd22:", INVENTORY["host"], str(self.root), "17672688"):
            self.assertNotIn(private, json.dumps(result))

    def test_lost_reply_after_withdrawal(self):
        # Sequence 24 leaves through the survivor after the zero RIO.
        # The host and tap both miss its reply, then see normal traffic.
        ping = "".join(line for line in self.ping.splitlines(keepends=True) if "icmp_seq=24 " not in line)
        ping = ping.replace("36 packets received, 0.0%", "35 packets received, 2.8%")
        path = self.stem.with_suffix(".ping")
        self.addCleanup(path.write_text, self.ping)
        path.write_text(ping)
        row = self.edge(make_tap(ping, "m", "p", staged=True, large=self.large))
        self.assertEqual(row["missing_old"], [])
        self.assertEqual(row["missing_new"], [24])
        self.assertEqual(row["withdrawal_ra"]["missing_new_after"], [24])
        self.assertTrue(row["guard_on_survivor"])
        self.assertTrue(row["final_on_survivor"])
        with self.assertRaises(ValueError):
            self.edge(make_tap(self.ping, "m", "p", staged=True, large=self.large))

    def test_campaign_rejects_reuse_and_day_shift(self):
        a, b, _ = schedule(True)[-1]
        name = "staged-alternate/session-" + a + b
        capture = (self.taps / name).with_suffix(".pcap")
        timing = (self.campaign / name).with_suffix(".stop")
        original, stop = capture.read_bytes(), timing.read_text()
        try:
            capture.unlink()
            capture.hardlink_to(self.taps / "staged-first" / capture.name)
            with self.assertRaisesRegex(ValueError, "reused tap"):
                review_taps(self.campaign, self.taps, self.root, zone="UTC")
            capture.unlink()
            shifted = bytearray(original)
            offset = 24
            while offset < len(shifted):
                sec, _, size, _ = struct.unpack_from("<4I", shifted, offset)
                struct.pack_into("<I", shifted, offset, sec + 86400)
                offset += 16 + size
            capture.write_bytes(shifted)
            timing.write_text(json.dumps({k: t + 86400 * 10**9 for k, t in json.loads(stop).items()}))
            with self.assertRaisesRegex(ValueError, "exceeds board uptime"):
                review_taps(self.campaign, self.taps, self.root, zone="UTC")
        finally:
            capture.unlink(missing_ok=True)
            capture.write_bytes(original)
            timing.write_text(stop)

    def test_staged_paths(self):
        delayed = self.edge(make_tap(self.ping, "m", "p", staged=True, large=self.large, switch_seq=23))
        self.assertFalse(delayed["guard_on_survivor"])
        self.assertTrue(delayed["final_on_survivor"])
        failed = self.edge(make_tap(self.ping, "m", "p", staged=True, large=self.large, switch_seq=36))
        self.assertFalse(failed["sustained"])
        self.assertFalse(failed["final_on_survivor"])

    def test_conflicts(self):
        for data in (make_tap(self.ping, "m", "p", staged=True),
                     make_tap(self.ping, "m", "p", staged=True, large=self.large, preflight_days=-1),
                     make_tap(self.ping, "p", "m", staged=True, large=self.large),
                     make_tap(self.ping, "m", "p", zero_ms=21000, large=self.large),
                     make_tap(self.ping, "m", "p", staged=True, large=self.large)[:-1],
                     make_tap(self.ping.replace("hlim=254", "hlim=253"), "m", "p", staged=True,
                              large=self.large)):
            with self.assertRaises(ValueError):
                self.edge(data)

    def test_invalid_clocks(self):
        path = self.stem.with_suffix(".stop")
        original = path.read_text()
        timing = json.loads(original)
        data = make_tap(self.ping, "m", "p", staged=True, large=self.large)
        try:
            for bad in (dict(timing, command_ns=True), dict(timing, ack_ns=timing["launch_ns"]),
                        dict(timing, command_ns=timing["command_ns"] - 10**9),
                        {k: v + 86400 * 10**9 for k, v in timing.items()}):
                path.write_text(json.dumps(bad))
                with self.assertRaises(ValueError):
                    self.edge(data)
        finally:
            path.write_text(original)

    def test_inventory(self):
        path = self.root / "private.json"
        text = json.dumps(INVENTORY)
        for key in ("mac", "link_local"):
            path.write_text(text.replace(INVENTORY["routers"]["s"][key], INVENTORY["routers"]["m"][key]))
            with self.assertRaises(ValueError):
                inventory(path)
        script = HERE.parent / "tools/handoff_taps.py"
        proc = subprocess.run([sys.executable, script, self.campaign, self.root, "--zone", "UTC"],
                              text=True, capture_output=True)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn(str(self.root), proc.stderr)
        self.assertFalse(proc.stdout)


if __name__ == "__main__":
    unittest.main()
