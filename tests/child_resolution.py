"""Synthetic read-only resolver and parent observations on one clock."""
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
from child_resolution import CACHE, IPS, STATUS, TABLE, verify
from fleet_endurance import build_directory
from qualify import digest
from matter_grants import GatewayPair
from matter_gateways import Bench

KNOWN, NEW = "fd33::1", "fd00:2::4"
QUERY = NEW + " fffe query canEvict=0 timeout="
RETRY = NEW + " fffe retry canEvict=1 timeout=15 retryDelay=30 rampDown=0"
OTHER = "fd00:2::40 0400 cache canEvict=1\n"


class Resolution(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        _, self.pin = run_path(str(HERE / "power_return.py"))["candidate"](self.root)
        report = self.root / "build-fleet-qualification/report.json"
        profile = json.loads(report.read_text())
        for row in profile["builds"]:
            build = self.root / build_directory(row["board"], True)
            with (build / "config/sdkconfig.h").open("a") as header:
                for name, value in (("TIMEOUT", 3), ("RETRY_DELAY", 15), ("MAX_RETRY_DELAY", 120)):
                    print(f"#define CONFIG_OPENTHREAD_ADDRESS_QUERY_{name} {value}", file=header)
            row["inputs"] = {key: digest(build / key) for key in ("CMakeCache.txt", "config/sdkconfig.h")}
        report.write_text(json.dumps(profile))
        self.pin = digest(report)
        lab = Bench(GatewayPair(self.root, self.pin, ("s3", "p4")))
        g, p = lab.exchange("a", STATUS), lab.exchange("b", STATUS)
        raw = run_path(str(HERE / "sleepy_child.py"))["transcript"]("p4", 0x800, 2)
        table, childip = raw.split("open-br> ot child table\n")[1].split("ot childip\n")
        missing = childip.replace("0802: fd22:0:0:0:0:0:0:4\n", "")
        present = missing.replace("Done", "0802: fd00:2:0:0:0:0:0:4\nDone")
        self.rows = []
        self.path = self.root / "log"

        def add(ms, board, cmd, reply):
            start = [(1700000000000 + ms)*10**6, (10000 + ms)*10**6]
            self.rows.append(dict(start=start, end=[t+20*10**6 for t in start], board=board,
                                  command=cmd, reply=reply))

        add(0, "s3", STATUS, g)
        add(100, "p4", STATUS, p)
        add(200, "p4", TABLE, table)
        add(300, "s3", CACHE, OTHER + "Done")
        add(450, "s3", CACHE, OTHER + QUERY + "3\nDone")
        add(550, "p4", IPS, missing)
        add(750, "p4", IPS, present)
        for ms, timeout in ((1000, 2), (1750, 2), (2380, 1)):
            add(ms, "s3", CACHE, QUERY + str(timeout) + "\nDone")
        add(2870, "s3", CACHE, RETRY + "\nDone")
        add(3000, "p4", TABLE, table)
        add(3100, "p4", STATUS, p)
        add(3200, "s3", STATUS, g)

    def check(self, rows):
        self.path.write_text("".join(json.dumps(row)+"\n" for row in rows))
        return verify(self.path, KNOWN, NEW, self.root, self.pin)

    def test_timing_and_cli_privacy(self):
        report = self.check(self.rows)
        self.assertEqual(report, dict(diagnostic_only=True, registration_bracket_ns=[100000000, 320000000],
                                      query_timeout_bracket_ns=[1930000000, 2440000000], retry_remaining_s=15))
        args = [sys.executable, "-B", HERE.parent / "tools/child_resolution.py", self.path, KNOWN,
                NEW, "--build-root", self.root, "--report-sha256", self.pin]
        self.assertEqual(json.loads(subprocess.check_output(args)), report)
        for index, value in ((5, KNOWN), (5, "fd00:2::40"), (-1, "a"*64)):
            bad = list(args)
            bad[index] = value
            result = subprocess.run(bad, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            for private in (KNOWN, NEW, self.pin, str(self.root), "a672a601d2ce37d8"):
                self.assertNotIn(private, result.stdout + result.stderr)

    def test_ambiguous_child_or_parent(self):
        for index, old, new in ((5, KNOWN, "fd33::5"), (6, "0802: fd33", "0801: fd33"),
                                (6, "0802: fd00", "0801: fd00"), (6, "fd00:2:", "fd00:3:"),
                                (5, "Done", "0802: fd00:2::4\nDone"),
                                (6, "Done", "0802: fd00:2::4\nDone"),
                                (11, "a672a601d2ce37d8", "a672a601d2ce37dd"),
                                (2, "|0|0|0|", "|1|0|0|"), (12, "b"*16, "c"*16),
                                (1, "partition=12", "partition=13"), (13, "a"*16, "d"*16)):
            self.reject(index, old, new)

    def reject(self, index, old, new):
        rows = self.rows.copy()
        text = rows[index]["reply"]
        self.assertIn(old, text)
        rows[index] = dict(rows[index], reply=text.replace(old, new))
        with self.subTest(index=index, new=new), self.assertRaises(ValueError):
            self.check(rows)

    def test_missing_or_contradictory_cache_evidence(self):
        for index, old, new in ((3, OTHER, QUERY + "3\n"), (3, "Done", ""), (4, NEW, "fd00:2::40"),
                                (4, "Done", QUERY+"3\nDone"), (7, QUERY+"2", NEW+" 0800 cache canEvict=1"),
                                (8, QUERY+"2", NEW+" 0800 snoop canEvict=1 timeout=2"),
                                (8, "timeout=2", "timeout=3"), (9, "Done", "Error 1: Failed"),
                                (10, "timeout=15", "timeout=10"), (10, "rampDown=0", "rampDown=1"),
                                (10, "retryDelay=30", "retryDelay=15"), (10, "fffe", "0800")):
            self.reject(index, old, new)

    def test_unrelated_cache_fields(self):
        entry = OTHER.rstrip() + " transTime=4294967295 eid=fd33::1\n"
        rows = self.rows.copy()
        rows[3] = dict(rows[3], reply=entry + "Done")
        self.check(rows)
        for bad in (entry.replace("fd33::1", ":::"), entry.replace("4294967295", "4294967296"),
                    "fd33::2 0400 snoop canEvict=1 timeout=65536\n",
                    "fd33::2 fffe retry canEvict=1 timeout=1 retryDelay=65536 rampDown=0\n"):
            self.reject(3, OTHER, bad)

    def test_lease_intervention_and_config(self):
        self.reject(2, "         2 |     3 |", "       237 |     3 |")
        self.reject(11, "         2 |     3 |", "       239 |     3 |")
        self.reject(0, "boot_restore=", "ot eidcache clear\nboot_restore=")
        header = self.root / build_directory("s3", True) / "config/sdkconfig.h"
        header.write_text(header.read_text().replace("QUERY_TIMEOUT 3", "QUERY_TIMEOUT 6"))
        with self.assertRaises(ValueError):
            self.check(self.rows)

    def test_order_and_bounds(self):
        for index in (0, 2, 3, 4, 5, 6, 10, 13):
            with self.subTest(missing=index), self.assertRaises(ValueError):
                self.check(self.rows[:index]+self.rows[index+1:])
        for axis in (0, 1):
            rows = self.rows.copy()
            start = list(rows[6]["start"])
            start[axis] = rows[5]["end"][axis]
            rows[6] = dict(rows[6], start=start)
            with self.assertRaises(ValueError):
                self.check(rows)
        with self.assertRaises(ValueError):
            self.check(self.rows[:7]+self.rows[10:])
        with self.assertRaises(ValueError):
            self.check(self.rows*10)

    def test_clock_and_poll_boundaries(self):
        for gap, expected in ((100_000_000, True), (100_000_001, False)):
            rows = self.rows.copy()
            wall, mono = rows[-1]["end"]
            rows[-1] = dict(rows[-1], end=[wall + gap, mono])
            if expected:
                self.check(rows)
            else:
                with self.assertRaises(ValueError):
                    self.check(rows)
        for gap in (1_000_000_000, 1_000_000_001):
            rows = self.rows.copy()
            rows[-1] = dict(rows[-1], end=[t + gap for t in rows[-1]["start"]])
            if gap == 1_000_000_000:
                self.check(rows)
            else:
                with self.assertRaises(ValueError):
                    self.check(rows)
        rows = self.rows.copy()
        rows[5] = dict(rows[5], command="ot eidcache clear")
        with self.assertRaises(ValueError):
            self.check(rows)


if __name__ == "__main__":
    unittest.main()
