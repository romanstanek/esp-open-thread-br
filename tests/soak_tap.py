"""Match a synthetic two-interval smoke run to an independent Ethernet tap."""
from datetime import datetime
from ipaddress import IPv6Address
import json
from pathlib import Path
from runpy import run_path
from struct import pack
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
from soak_tap import analyze

smoke = run_path(str(HERE / "soak_paths.py"))["smoke"]
wire = run_path(str(HERE / "leader_trial.py"))
MACS, MP10, P4 = wire["MACS"], wire["B"], wire["A"]
MS = 10**6
SECOND = 1000 * MS
START = int(datetime.fromisoformat("2026-12-22T20:00:00+00:00").timestamp()) * SECOND


def frames(first=0, stop=2, overrides=None):
    rows = {"start": (START + (30 * first + 3) * SECOND, wire["ARP"]),
            "end": (START + (30 * stop + 5) * SECOND, wire["ARP"])}
    for interval in range(first, stop):
        for peer in range(2):
            size = 1232 if interval == peer else 8
            for seq, rtt in enumerate((30, 32)):
                arrival = START + (5 + 30 * interval + 2 * peer + seq) * SECOND
                sent = arrival - rtt * MS
                data = pack("!II", *divmod(sent // 1000, 10**6)) + bytes(size - 8)
                for reply in (False, True):
                    key = interval, peer, seq, reply
                    opts = dict(host=IPv6Address("fd11::1"), peer=IPv6Address(f"fd22::{peer+1}"),
                                gateway=MP10 if reply or interval == 0 else P4,
                                data=data, ident=100 + interval * 2 + peer, hops=254 if reply else 64)
                    opts.update((overrides or {}).get(key, {}))
                    rows[key] = arrival if reply else sent, wire["echo"](seq, reply, **opts)
    return rows


class SoakTap(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.timeline, _ = smoke(self.root)
        self.capture = self.root / "tap.pcap"

    def check(self, rows, **options):
        self.capture.write_bytes(wire["pcap"](rows))
        return analyze(self.root, self.root, "smoke", self.capture, MACS, **options)

    def test_full_and_partial(self):
        result = self.check(frames())
        self.assertIs(result["diagnostic_only"], True)
        self.assertEqual(result["requests"], 8)
        self.assertEqual(result["paths"], {"mp10->mp10": 4, "p4->mp10": 4})
        for private in (*MACS, "fd11:", "fd22:", str(self.root)):
            self.assertNotIn(private, json.dumps(result))
        for i, path in enumerate(("mp10->mp10", "p4->mp10")):
            selected = frames(i, i + 1)
            partial = self.check(selected, first=i, stop=i+1)
            self.assertEqual(partial["paths"], {path: 4})
            self.assertEqual(partial["requests"], 4)
            with self.assertRaises(ValueError):
                self.check(selected)
            with self.assertRaises(ValueError):
                self.check(frames(), first=i, stop=i+1)
        for first, stop in ((-1, 1), (1, 1), (2, 1), (0, 3)):
            with self.subTest(first=first, stop=stop), self.assertRaises(ValueError):
                self.check(frames(), first=first, stop=stop)

    def test_progress(self):
        self.timeline.write_text("".join(self.timeline.read_text().splitlines(keepends=True)[:-1]))
        with self.assertRaises(ValueError):
            self.check(frames())
        self.assertIs(self.check(frames(), progress=True)["diagnostic_only"], True)

    def test_cli_subset_and_redaction(self):
        self.capture.write_bytes(wire["pcap"](frames(1, 2)))
        args = [sys.executable, HERE.parent / "tools/soak_tap.py", "smoke", self.root, self.capture,
                "--build-root", self.root, "--macs", *MACS, "--first", "1", "--stop", "2"]
        good = subprocess.run(args, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(good.stdout)["paths"], {"p4->mp10": 4})
        bad = subprocess.run(args + ["--first", "0"], capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)
        self.assertFalse(bad.stdout)
        for private in (*MACS, "fd11:", "fd22:", str(self.root)):
            self.assertNotIn(private, good.stdout + good.stderr + bad.stderr)

    def test_path_counts_per_interval(self):
        # Swap one ingress each way. Totals across the run remain unchanged.
        with self.assertRaises(ValueError):
            self.check(frames(overrides={(0, 0, 1, False): dict(gateway=P4),
                                         (1, 0, 1, False): dict(gateway=MP10)}))
        with self.assertRaises(ValueError):
            self.check(frames(overrides={(1, 1, 0, True): dict(gateway=P4)}))

    def test_clock_and_rtt(self):
        for delay, drift, valid in ((100, 0, True), (101, 0, False), (0, 20, True), (0, 21, False)):
            with self.subTest(delay=delay, drift=drift):
                rows = frames()
                for reply in (False, True):
                    key = 1, 1, 1, reply
                    stamp, frame = rows[key]
                    rows[key] = stamp + (delay + drift * reply) * MS, frame
                if valid:
                    self.check(rows)
                else:
                    with self.assertRaises(ValueError):
                        self.check(rows)

    def test_late_sequence_zero(self):
        wired = self.root / "wired.txt"
        lines = wired.read_text().splitlines(keepends=True)
        lines[1:3] = ["12:00:05.970000 Request timeout for seq 0\n", lines[2],
                      lines[1].replace("05.000000", "06.010000").replace("time=30.", "time=1040.")]
        wired.write_text("".join(lines).replace("30.000/31.000/32.000/1.000",
                                                "32.000/536.000/1040.000/504.000", 1))
        rows = frames()
        key = 0, 0, 0, True
        stamp, frame = rows[key]
        rows[key] = stamp + 1010 * MS, frame
        result = self.check(rows)
        self.assertEqual(result["requests"], 8)
        self.assertEqual(result["slow_replies"], [dict(round=0, board="s3", payload=1232, seq=0,
                                                      path="mp10->mp10", host_ms=1040, tap_ms=1040)])
        # Both observed timestamps and RTTs remain within tolerance, but
        # the tap now reports the opposite reply order from the host.
        rows[key] = stamp + 995 * MS, frame
        with self.assertRaisesRegex(ValueError, "reply order"):
            self.check(rows)

    def test_wire_identity_and_order(self):
        for change in (dict(hops=253), dict(ident=999), dict(data=b"x" * 8), dict(seq=1)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.check(frames(overrides={(0, 1, 0, True): change}))
        # Each individual request/reply remains valid but its sequence is reversed.
        rows = frames(overrides={(1, 0, seq, reply): dict(seq=1-seq)
                                 for seq in (0, 1) for reply in (False, True)})
        with self.assertRaises(ValueError):
            self.check(rows)
        for missing in (True, False):
            rows = frames()
            del rows[0, 0, 1, missing]
            with self.assertRaises(ValueError):
                self.check(rows)


class FullSoak(unittest.TestCase):
    def test_two_days_with_split_paths(self):
        # Exercise repeated local clock readings on three calendar dates.
        fixture = run_path(str(HERE / "soak_shortfall.py"))
        origin = int(fixture["START"].timestamp()) * SECOND
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture["fixture"](root, root)
            path = root / "two-days.pcap"
            with path.open("wb") as out:
                out.write(wire["header"](nano=True))
                for i in range(5760):
                    for j, peer in enumerate((IPv6Address("fd22::1"), IPv6Address("fd22::2"))):
                        size = 1232 if i % 2 == j else 8
                        for seq, rtt in enumerate((30, 32)):
                            arrival = origin + (30*i + 5 + 2*j + seq) * SECOND + i*1000
                            sent = arrival - rtt*MS
                            data = pack("!II", *divmod(sent // 1000, 10**6)) + bytes(size - 8)
                            for reply, stamp in enumerate((sent, arrival)):
                                raw = wire["echo"](seq, reply, host=IPv6Address("fd11::1"), peer=peer,
                                                   gateway=MP10 if reply else P4, hops=254 if reply else 64,
                                                   data=data, ident=i*2+j)
                                out.write(wire["record"](raw, stamp % SECOND, stamp // SECOND))
            result = analyze(root, root, "soak", path, MACS)
            self.assertEqual(result["paths"], {"p4->mp10": 23040})
            self.assertEqual(result["sample_bounds"], [0, 576])
            self.assertEqual(result["max_arrival_difference_ns"], 0)
            self.assertEqual(result["max_rtt_difference_ns"], 0)


if __name__ == "__main__":
    unittest.main()
