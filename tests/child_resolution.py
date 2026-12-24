"""Synthetic read-only resolver and parent observations on one clock."""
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
from child_resolution import CACHE, IPS, STATUS, TABLE, verify
from fleet_endurance import HOST_LINKS, build_directory
from qualify import digest
from matter_grants import GatewayPair
from matter_gateways import Bench

KNOWN, NEW = "fd33::1", "fd00:2::4"
QUERY = NEW + " fffe query canEvict=0 timeout="
RETRY = NEW + " fffe retry canEvict=1 timeout=15 retryDelay=30 rampDown=0"
OTHER = "fd00:2::40 0400 cache canEvict=1\n"
ARM = b"report_trace=armed\x00"
END = b"report_trace=end seen=%u admitted=%u first_us=%u elapsed_us=%u conflict=%u\n\x00"


def trace(gateway_status):
    def record(ms, command, reply):
        start = [n + ms * 10**6 for n in gateway_status["start"]]
        return dict(start=start, end=[n + 20 * 10**6 for n in start], board=gateway_status["board"],
                    command=command, reply=reply)

    return [record(240, f"lab reporttrace fd00:1::4 {NEW}", "report_trace=armed"),
            record(21600, "lab reporttrace end",
                   "report_trace=end seen=1 admitted=1 first_us=21160000 elapsed_us=21360000 conflict=0"),
            record(21700, STATUS, gateway_status["reply"])]


def write_rows(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def observations(root, pin, gateway, parent):
    lab = Bench(GatewayPair(root, pin, (gateway, parent)))
    g, p = lab.exchange("a", STATUS), lab.exchange("b", STATUS)
    raw = run_path(str(HERE / "sleepy_child.py"))["transcript"](parent, 0x800, 2)
    table, childip = raw.split("open-br> ot child table\n")[1].split("ot childip\n")
    missing = childip.replace("0802: fd22:0:0:0:0:0:0:4\n", "")
    present = missing.replace("Done", "0802: fd00:2:0:0:0:0:0:4\nDone")
    rows = []

    def add(ms, board, cmd, reply):
        start = [(1700000000000 + ms)*10**6, (10000 + ms)*10**6]
        rows.append(dict(start=start, end=[t+20*10**6 for t in start], board=board,
                         command=cmd, reply=reply))

    add(0, gateway, STATUS, g)
    add(100, parent, STATUS, p)
    add(200, parent, TABLE, table)
    add(300, gateway, CACHE, OTHER + "Done")
    add(450, gateway, CACHE, OTHER + QUERY + "3\nDone")
    add(550, parent, IPS, missing)
    add(750, parent, IPS, present)
    for ms, timeout in ((1000, 2), (1750, 2), (2380, 1)):
        add(ms, gateway, CACHE, QUERY + str(timeout) + "\nDone")
    add(2870, gateway, CACHE, RETRY + "\nDone")
    add(3000, parent, TABLE, table)
    add(3100, parent, STATUS, p)
    add(3200, gateway, STATUS, g)
    return rows


def matrix(tmp, root, pin, *, traced=False):
    fixture = run_path(str(HERE / "cold_udp.py"))
    udp, tap, console = tmp / "udp", tmp / "tap", tmp / "console"
    tap.write_bytes(fixture["capture"](*fixture["frames"]()).getvalue())
    udp.write_text(fixture["evidence"](fixture["log"]()).getvalue())
    for gateway, parent in permutations(HOST_LINKS, 2):
        rows = observations(root, pin, gateway, parent)
        write_rows(console, rows)
        args = [sys.executable, HERE.parent / "tools/child_resolution.py",
                console, KNOWN, NEW, "--build-root", root, "--report-sha256", pin,
                "--udp-log", udp, "--tap", tap, "--macs", *fixture["udp"]["MACS"][:2]]
        if traced:
            path = tmp / "trace"
            write_rows(path, trace(rows[0]))
            args.extend(["--report-trace", path])
        out = subprocess.check_output(args)
        result = json.loads(out)
        assert result["diagnostic_only"] and result["retry_remaining_s"] == 15
        assert result["udp"]["timeouts"] == 2 and result["udp"]["echo_ms"] == 1000
        if traced:
            assert result["report_trace"]["seen"] == result["report_trace"]["admitted"] == 1
            lo, hi = result["report_trace"]["ingress_after_third_send_ns"]
            assert 900_000_000 <= lo <= 990_000_000 <= hi <= 1_000_000_000
            assert all(value not in out.decode() for value in (KNOWN, NEW, "fd00:1::4", "OBR1-", pin))
            # Same tap and client. A denied report nine seconds after the
            # first request would only appear in the gateway observation.
            early = trace(rows[0])
            early[1]["reply"] = ("report_trace=end seen=2 admitted=1 first_us=9150000 "
                                 "elapsed_us=21360000 conflict=0")
            write_rows(path, early)
            rejected = subprocess.run(args, capture_output=True)
            assert rejected.returncode == 2 and not rejected.stdout and b"Traceback" not in rejected.stderr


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
        self.path = self.root / "log"
        self.rows = observations(self.root, self.pin, "s3", "p4")

    def check(self, rows):
        write_rows(self.path, rows)
        return verify(self.path, KNOWN, NEW, self.root, self.pin)

    def trace_inputs(self, markers=ARM + END):
        # Rebind the status evidence to the fake gateway's actual ELF, including
        # when deliberately omitting one or both trace format strings.
        report = self.root / "build-fleet-qualification/report.json"
        profile = json.loads(report.read_text())
        elf = self.root / build_directory("s3", True) / "open_br_ping.elf"
        elf.write_bytes(elf.read_bytes().split(b"report_trace=")[0] + markers)
        gateway = next(row for row in profile["builds"] if row["board"] == "s3")
        gateway["app_elf_sha256"] = digest(elf)
        report.write_text(json.dumps(profile))
        self.pin = digest(report)
        self.rows = observations(self.root, self.pin, "s3", "p4")
        self.check(self.rows)
        fixture = run_path(str(HERE / "cold_udp.py"))
        udp, tap = self.root / "udp", self.root / "tap"
        tap.write_bytes(fixture["capture"](*fixture["frames"]()).getvalue())
        udp.write_text(fixture["evidence"](fixture["log"]()).getvalue())
        path = self.root / "report-trace"
        write_rows(path, trace(self.rows[0]))
        return ((self.path, KNOWN, NEW, self.root, self.pin),
                dict(udp_log=udp, tap=tap, macs=fixture["udp"]["MACS"][:2], report_trace=path))

    def test_report_trace_and_cli_privacy(self):
        args, opts = self.trace_inputs()
        result = verify(*args, **opts)
        self.assertEqual(result["report_trace"]["seen"], 1)
        self.assertEqual(result["report_trace"]["admitted"], 1)
        path = opts["report_trace"]
        with self.assertRaises(ValueError):
            verify(*args, report_trace=path)
        cli = [sys.executable, "-B", HERE.parent / "tools/child_resolution.py", self.path, KNOWN, NEW,
               "--build-root", self.root, "--report-sha256", self.pin, "--udp-log", opts["udp_log"],
               "--tap", opts["tap"], "--macs", *opts["macs"], "--report-trace", path]
        for valid in (True, False):
            if not valid:
                path.write_text(path.read_text().replace("conflict=0", "conflict=1"))
            run = subprocess.run(cli, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0 if valid else 2)
            if valid:
                self.assertEqual(json.loads(run.stdout), result)
            for secret in (KNOWN, NEW, "fd00:1::4", self.pin, str(self.root), *opts["macs"],
                           "a"*16, "OBR1-", "a672a601d2ce37d8", "reporttrace"):
                self.assertNotIn(secret, run.stdout + run.stderr)

    def test_report_trace_requires_elf_support(self):
        for markers in (b"", ARM, END):
            args, opts = self.trace_inputs(markers)
            with self.subTest(markers=markers), self.assertRaises(ValueError):
                verify(*args, **opts)

    def test_report_trace_identity_and_counts(self):
        args, opts = self.trace_inputs()
        rows = trace(self.rows[0])

        def reject(changed):
            write_rows(opts["report_trace"], changed)
            with self.assertRaises(ValueError):
                verify(*args, **opts)

        for i in range(3):
            reject(rows[:i] + rows[i+1:])
            reject(rows[:i] + rows[i:i+1] + rows[i:])
            reject(rows[:i] + [dict(rows[i], board="p4")] + rows[i+1:])
        for i, key, old, new in (
                (0, "command", NEW, "fd00:2::5"), (0, "command", "fd00:1::4", "fd00:1::5"),
                (0, "reply", "armed", "busy"), (1, "command", "end", "clear"),
                (1, "reply", "seen=1", "seen=0"), (1, "reply", "seen=1", "seen=2"),
                (1, "reply", "admitted=1", "admitted=0"), (1, "reply", "admitted=1", "admitted=2"),
                (1, "reply", "conflict=0", "conflict=1"), (2, "reply", "a"*16, "c"*16),
                (2, "reply", "partition=12", "partition=13")):
            self.assertIn(old, rows[i][key])
            changed = dict(rows[i])
            changed[key] = changed[key].replace(old, new)
            with self.subTest(index=i, changed=old, value=new):
                reject(rows[:i] + [changed] + rows[i+1:])

    def test_report_trace_clock_binding(self):
        args, opts = self.trace_inputs()
        rows = trace(self.rows[0])
        for old, new in (("21160000", "20000000"),  # before the third request
                         ("21160000", "20900000"),  # too far before the echo
                         ("21160000", "21300000"),  # after the echo
                         ("21360000", "20360000"), ("21360000", "22360000")):
            changed = dict(rows[1], reply=rows[1]["reply"].replace(old, new))
            write_rows(opts["report_trace"], [rows[0], changed, rows[2]])
            with self.subTest(old=old, new=new), self.assertRaises(ValueError):
                verify(*args, **opts)
        for i, shift in ((0, -40), (0, 70), (1, -300), (2, -100)):
            row = dict(rows[i])
            for key in ("start", "end"):
                row[key] = [t + shift * 10**6 for t in row[key]]
            write_rows(opts["report_trace"], rows[:i] + [row] + rows[i+1:])
            with self.subTest(index=i, shift=shift), self.assertRaises(ValueError):
                verify(*args, **opts)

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

    def test_correlated_controller_timing(self):
        fixture = run_path(str(HERE / "cold_udp.py"))
        udp, tap = self.root / "udp", self.root / "tap"
        tap.write_bytes(fixture["capture"](*fixture["frames"]()).getvalue())
        udp.write_text(fixture["evidence"](fixture["log"]()).getvalue())
        self.check(self.rows)
        args = self.path, KNOWN, NEW, self.root, self.pin
        macs = fixture["udp"]["MACS"][:2]
        report = verify(*args, udp_log=udp, tap=tap, macs=macs)
        self.assertEqual(report["udp"]["first_send_before_query_read_ns"], 50_000_000)
        self.assertEqual(report["udp"]["timeouts"], 2)
        self.assertNotIn(NEW, json.dumps(report))
        for option in (dict(udp_log=udp), dict(tap=tap), dict(udp_log=udp, tap=tap),
                       dict(udp_log=udp, tap=tap, macs=macs[::-1])):
            with self.assertRaises(ValueError):
                verify(*args, **option)
        # A corrupt tap must fail privately, even when the host log and
        # both consoles are independently valid.
        valid = tap.read_bytes()
        tap.write_bytes(valid[:-1])
        result = subprocess.run([sys.executable, HERE.parent / "tools/child_resolution.py",
                                 self.path, KNOWN, NEW, "--build-root", self.root, "--report-sha256", self.pin,
                                 "--udp-log", udp, "--tap", tap, "--macs", *macs], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        for value in (KNOWN, NEW, str(self.root), self.pin, *macs, "OBR1-"):
            self.assertNotIn(value, result.stdout + result.stderr)
        tap.write_bytes(valid)
        # The standalone tap parser allows up to 250 ms of wall variation.
        # Correlation against the consoles uses the tighter 100 ms bound.
        for skew in (100_000_000, 100_000_001):
            events = fixture["log"]()
            events[-1]["time_ns"] += skew
            udp.write_text(fixture["evidence"](events).getvalue())
            if skew == 100_000_000:
                verify(*args, udp_log=udp, tap=tap, macs=macs)
            else:
                with self.assertRaises(ValueError):
                    verify(*args, udp_log=udp, tap=tap, macs=macs)
        udp.write_text(fixture["evidence"](fixture["log"]()).getvalue())
        # Each console trace is valid alone. Cross-check both clocks,
        # the Ethernet prefix and NEW against the independent host log.
        for shift, before, after in ((30, "", ""), (-50, "", ""), (0, "fd00:1:", "fd00:9:"),
                                    (0, "fd00:2:", "fd00:3:")):
            rows = []
            for row in self.rows:
                r = dict(row)
                for stamp in ("start", "end"):
                    r[stamp] = [n + shift * 10**6 for n in r[stamp]]
                r["reply"] = r["reply"].replace(before, after)
                rows.append(r)
            self.path.write_text("".join(json.dumps(row)+"\n" for row in rows))
            addr = NEW.replace(before, after)
            verify(self.path, KNOWN, addr, self.root, self.pin)
            with self.subTest(shift=shift, prefix=before), self.assertRaises(ValueError):
                verify(self.path, KNOWN, addr, self.root, self.pin, udp_log=udp, tap=tap, macs=macs)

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
    if len(sys.argv) == 5 and sys.argv[1] in ("--fleet", "--trace-fleet") and sys.argv[3] == "--report-sha256":
        with tempfile.TemporaryDirectory() as tmp:
            matrix(Path(tmp), Path(sys.argv[2]).resolve(), sys.argv[4], traced=sys.argv[1] == "--trace-fleet")
        print("PASS  synthetic cold UDP and resolver observations across 12 ordered gateway/parent pairs")
        if sys.argv[1] == "--trace-fleet":
            print("PASS  12 matching gateway traces and 12 rejected early reports on unchanged taps")
    else:
        unittest.main()
