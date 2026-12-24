"""Simulated commissioning on pinned gateway pairs, without hardware or device credentials."""
from io import BytesIO
from itertools import permutations
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
from fleet_endurance import HOST_LINKS
from grant_fixture import Gateways
from matter_commands import verify
from matter_grants import GatewayPair, STATS, STATUS, review_interval, window

fixture = run_path(str(HERE / "matter_handoff.py"))
ENDPOINTS = tuple(fixture[key] for key in ("HOST", "FIRST", "SECOND"))
MACS = fixture["MACS"]


class Bench(Gateways):
    def __init__(self, pair):
        super().__init__(ENDPOINTS, fixture["PORT"])
        self.pair = pair
        data = fixture["paired"]()
        self.wire = data["paired_capture"].read()
        self.commands = data["paired_commands"]
        self.rows = [json.loads(line) for line in self.commands.splitlines()]

    # Two complete grant transitions must fit the fixture's 10 ms command gap.
    def time_ns(self):
        self.ticks += 1
        self.ms = self.ticks // 5
        return self.ticks * 200_000

    def monotonic_ns(self):
        return self.ticks * 200_000

    def exchange(self, r, command):
        if command != STATUS:
            return super().exchange(r, command)
        stats = super().exchange(r, STATS)
        board = self.pair.boards[r]
        key = "p4" if board == "p4" else "uart"
        locator = "0400" if r == "a" else "0800"
        return (f"boot_restore=not_started\napp_elf_sha256={self.pair.images[r]}\n"
                f"{HOST_LINKS[board]} role=router channel=20 rcp=test\n"
                f"thread_router rloc16={locator} partition=12\n{key}_boot_id={r*16}\n" + stats)

    def capture(self, path, exchange=None, rows=None):
        rows = rows or self.rows
        self.ticks = (rows[0]["started_ms"] - 4) * 5
        with window(path, ENDPOINTS, self.port, exchange or self.exchange, exclusive=lambda: True,
                    clock=self, pair=self.pair):
            self.requests += sum(row["outbound"]["count"] for row in rows)
            self.replies += sum(row["inbound"]["count"] for row in rows)
            self.ticks = (rows[-1]["completed_ms"] + 1) * 5

    def review(self, *paths):
        return verify(BytesIO(self.wire), *ENDPOINTS, MACS, self.path, self.commands,
                      grants=paths, pair=self.pair)


def matrix(root, builds, pin):
    observations = run_path(str(HERE / "matter_child.py"))["observations"]
    for a, b in permutations(HOST_LINKS, 2):
        lab = Bench(GatewayPair(builds, pin, [a, b]))
        path = root / f"{a}-{b}"
        lab.capture(path)
        child = observations(lab, root)
        report = verify(BytesIO(lab.wire), *ENDPOINTS, MACS, lab.path, lab.commands,
                        grants=[path], pair=lab.pair, child_observations=child)
        assert report["child"]["before"]["age_s"] < report["child"]["before"]["timeout_s"]
        assert report["child"]["after"]["age_s"] < report["child"]["after"]["timeout_s"]
        assert not lab.started and report["gateway_boards"] == dict(a=a, b=b)
        assert report["fleet_report_sha256"] == pin and report["grant_windows"][0]["commands"] == 6
        assert "boot_id" not in json.dumps(report)


class GatewayTrial(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.images, self.pin = run_path(str(HERE / "power_return.py"))["candidate"](self.root)
        self.pair = GatewayPair(self.root, self.pin, ("s3", "p4"))
        self.lab = Bench(self.pair)
        self.log = self.root / "grant"

    def test_all_orientations(self):
        matrix(self.root, self.root, self.pin)

    def test_reject_wrong_pair_before_authorization(self):
        with self.assertRaises(ValueError):
            GatewayPair(self.root, self.pin, ("s3", "s3"))
        with self.assertRaises(ValueError):
            GatewayPair(self.root, "0"*64, ("s3", "p4"))
        for i, (old, new) in enumerate((("0800", "0400"), ("partition=12", "partition=13"),
                                        ("channel=20", "channel=21"), ("303a", "303b"),
                                        (self.images["p4"], self.images["mp10"]))):
            def wrong(r, command):
                text = self.lab.exchange(r, command)
                return text.replace(old, new) if r == "b" else text
            with self.subTest(old=old), self.assertRaises(ValueError):
                self.lab.capture(self.root / str(i), wrong)
            self.assertEqual(self.lab.grants, {"a": 0, "b": 0})

    def test_changed_after_authorization_closes_both(self):
        def reboot(r, command):
            text = self.lab.exchange(r, command)
            return text.replace("a"*16, "c"*16) if self.lab.started else text
        with self.assertRaisesRegex(ValueError, "gateway changed"):
            self.lab.capture(self.log, reboot)
        self.assertEqual(self.lab.requests, 0)
        self.assertFalse(self.lab.started)

    def test_replay_rejects_reboot_between_windows(self):
        second = self.root / "later"
        self.lab.capture(self.log, rows=self.lab.rows[:3])
        self.lab.capture(second, rows=self.lab.rows[3:])
        self.assertEqual(len(self.lab.review(self.log, second)["grant_windows"]), 2)
        second.write_text(second.read_text().replace("b"*16, "c"*16))
        with self.assertRaises(ValueError):
            self.lab.review(self.log, second)

    def test_changed_before_renewal(self):
        self.lab.capture(self.log, rows=self.lab.rows[:3])
        def changed(r, command):
            return self.lab.exchange(r, command).replace("b"*16, "c"*16)
        with self.assertRaisesRegex(ValueError, "gateway changed"):
            self.lab.capture(self.root / "later", changed, self.lab.rows[3:])
        self.assertEqual(self.lab.grants, {"a": 1, "b": 1})
        self.assertFalse(self.lab.started)

    def test_intervening_grant_stops_renewal_before_authorization(self):
        self.lab.capture(self.log, rows=self.lab.rows[:3])
        # B was granted and closed again while both consoles were released.
        # The boot and live fields still match, but replay would reject this gap.
        self.lab.grants["b"] += 1
        previous = self.lab.requests, self.lab.replies
        with self.assertRaises(ValueError):
            self.lab.capture(self.root / "later", rows=self.lab.rows[3:])
        self.assertEqual(self.lab.grants, {"a": 1, "b": 2})
        self.assertEqual((self.lab.requests, self.lab.replies), previous)
        self.assertFalse(self.lab.started)

    def test_renewal_keeps_original_socket(self):
        self.lab.capture(self.log, rows=self.lab.rows[:3])
        self.lab.port += 1
        previous = len(self.lab.calls)
        with self.assertRaisesRegex(ValueError, "changed endpoints"):
            self.lab.capture(self.root / "later", rows=self.lab.rows[3:])
        self.assertEqual(len(self.lab.calls), previous)

    def test_counter_continuity_across_recovery(self):
        self.lab.capture(self.log)
        prior = {}
        _, closed = review_interval([self.log], ENDPOINTS, self.lab.rows, self.lab.path,
                                    pair=self.pair, previous_capture=prior)
        next_log = self.root / "later"
        later = Bench(GatewayPair(self.root, self.pin, ("s3", "p4")))
        for row in later.rows:
            row["started_ms"] += 3000
            row["completed_ms"] += 3000

        def verify_later():
            return review_interval([next_log], ENDPOINTS, later.rows, later.path, after_ns=closed,
                                   pair=later.pair, previous_capture=prior.copy())

        later.capture(next_log)
        raw = next_log.read_text()
        # Only the gateway with a new boot ID may start from zero again.
        for old in (None, "a", "b"):
            next_log.write_text(raw if old is None else raw.replace(old*16, "c"*16))
            with self.subTest(reboot=old), self.assertRaisesRegex(ValueError, "same-boot"):
                verify_later()
        next_log.write_text(raw.replace("a"*16, "c"*16).replace("b"*16, "d"*16))
        verify_later()
        # A survives with its original counters and B reboots.
        next_log.unlink()
        later = Bench(GatewayPair(self.root, self.pin, ("s3", "p4")))
        later.grants["a"] = 1
        later.requests = self.lab.requests
        for row in later.rows:
            row["started_ms"] += 3000
            row["completed_ms"] += 3000
        later.capture(next_log)
        next_log.write_text(next_log.read_text().replace("b"*16, "d"*16))
        verify_later()

    def test_cli(self):
        self.lab.capture(self.log)
        wire, commands = self.root / "wire", self.root / "commands"
        wire.write_bytes(self.lab.wire)
        commands.write_text(self.lab.commands)
        args = [sys.executable, HERE.parent / "tools/matter_commands.py", wire, *map(str, ENDPOINTS),
                "--macs", *MACS, "--expect-path", "a", "b", "--commands", commands, "--grants", self.log]
        selected = ["--build-root", self.root, "--report-sha256", self.pin, "--gateways", "s3", "p4"]
        reply = subprocess.check_output(args + selected, text=True)
        self.assertEqual(json.loads(reply), self.lab.review(self.log))
        self.assertNotIn("boot_id", reply)
        for options in ([], selected[:-3], selected[:-2] + ["p4", "s3"]):
            result = subprocess.run(args + options, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn(str(ENDPOINTS[0]), result.stderr)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--fleet" and sys.argv[3] == "--report-sha256":
        with tempfile.TemporaryDirectory() as tmp:
            matrix(Path(tmp), Path(sys.argv[2]).resolve(), sys.argv[4])
        print("PASS  synthetic Matter commissioning and control across 12 ordered gateway pairs")
    else:
        unittest.main()
