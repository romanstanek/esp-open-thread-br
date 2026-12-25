"""Synthetic Ethernet loss, late delivery and recovery. No device or network access."""
from io import BytesIO
import json
from pathlib import Path
from runpy import run_path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from cable_trial import delivery, verify
from cable_fixture import fixture

MS = 1_000_000
SECOND = 1000 * MS


def train():
    # All paths are healthy outside the disconnected interval.
    probes = []
    for seq in range(24):
        path = "new" if 8 <= seq < 16 else "old"
        probes.append(dict(seq=seq, sent_ns=seq * SECOND, rtt_ns=25 * MS, host_rtt_us=25000, request=path, reply=path))
    return probes


def check(probes):
    return delivery(probes, 7500 * MS, 15500 * MS, 16500 * MS, 10 * MS)


class Delivery(unittest.TestCase):
    def test_delayed_replies_do_not_prove_survivor(self):
        probes = train()
        # A reply received during the outage for a request sent before
        # the pull, plus another received after the cable returned.
        probes[7].update(rtt_ns=1250 * MS, reply="new")
        for row in probes[8:15]:
            row.update(rtt_ns=None, reply=None)
        probes[15].update(rtt_ns=600 * MS)
        with self.assertRaisesRegex(ValueError, "no survivor"):
            check(probes)
        probes[14].update(rtt_ns=25 * MS, reply="new")
        result = check(probes)
        self.assertEqual(result["first_survivor_seq"], 14)
        self.assertEqual(result["survivor_replies"], 1)
        self.assertEqual(result["by_send_phase"]["baseline"]["crossing"], [7])
        self.assertEqual(result["by_send_phase"]["baseline"]["late"], [7])
        self.assertEqual(result["by_send_phase"]["disconnected"]["crossing"], [15])

    def test_receipt_order_and_boundaries(self):
        probes = train()
        probes[8]["rtt_ns"] = 2300 * MS
        self.assertEqual(check(probes)["first_survivor_seq"], 9)
        self.assertEqual(check(probes)["max_reply_gap_ns"], 2 * SECOND)
        for seq in (7, 15):
            for offset in (-10, 0, 10):
                probes = train()
                probes[seq]["rtt_ns"] = (500 + offset) * MS
                with self.subTest(seq=seq, offset=offset), self.assertRaisesRegex(ValueError, "uncertainty"):
                    check(probes)

    def test_contradictions_and_short_windows(self):
        for seq, change in ((0, dict(request="new")), (10, dict(request="old")),
                            (13, dict(reply="old")), (18, dict(rtt_ns=None, reply=None))):
            probes = train()
            probes[seq].update(change)
            with self.subTest(seq=seq), self.assertRaises(ValueError):
                check(probes)
        probes = train()
        for row in probes[:3]:
            row.update(rtt_ns=None, reply=None)
        with self.assertRaisesRegex(ValueError, "baseline"):
            check(probes)

    def test_reject_stale_or_late_evidence(self):
        for seq in (0, 7):
            probes = train()
            probes[seq].update(rtt_ns=None, reply=None)
            with self.assertRaisesRegex(ValueError, "baseline"):
                check(probes)
        probes = train()
        probes[7]["rtt_ns"] = SECOND
        with self.assertRaisesRegex(ValueError, "disconnected router"):
            check(probes)
        probes = train()
        for row in probes[8:16]:
            row.update(rtt_ns=None, reply=None)
        probes[8].update(rtt_ns=6400 * MS, reply="new")
        with self.assertRaisesRegex(ValueError, "only late"):
            check(probes)
        probes = train()
        for row in probes[-6:]:
            row["rtt_ns"] = (26 - row["seq"]) * SECOND
        with self.assertRaisesRegex(ValueError, "timely ordered"):
            check(probes)

    def test_delayed_arrival_inside_or_after_tail(self):
        for delay in (5500, 7500):
            probes = train()
            probes[-7]["rtt_ns"] = delay * MS
            with self.subTest(delay=delay), self.assertRaisesRegex(ValueError, "timely ordered"):
                check(probes)

    def test_only_timely_returns_count(self):
        probes = train()
        for row in probes[-6:]:
            row.update(request="new", reply="new")
        report = check(probes)
        self.assertEqual(report["restored_round_trips"], 1)
        self.assertEqual(report["restored_in_final_six"], 0)
        probes[-7]["rtt_ns"] = SECOND
        self.assertEqual(check(probes)["restored_round_trips"], 0)

    def test_staying_on_survivor_is_distinct_from_return(self):
        probes = train()
        for row in probes[16:]:
            row.update(request="new", reply="new")
        report = check(probes)
        self.assertEqual(report["restored_round_trips"], 0)
        self.assertIsNone(report["first_restored_after_up_ns"])


def replay(data, **overrides):
    params = dict(data, zone="UTC", uncertainty_ns=10 * MS)
    params.update(overrides)
    return verify(BytesIO(params.pop("raw")), **params)


class CableTrial(unittest.TestCase):
    def test_directions_and_sizes(self):
        for size in (8, 1232):
            for reverse in (False, True):
                with self.subTest(size=size, reverse=reverse):
                    report = replay(fixture(size=size, reverse=reverse), require_return=True)
                    self.assertEqual((report["requests"], report["replies"]), (40, 38))
                    self.assertEqual(report["by_send_phase"]["disconnected"]["missing"], [10, 11])
                    self.assertEqual(report["first_survivor_after_down_ns"], 2525 * MS)
                    self.assertEqual(report["first_advertisement_after_up_ns"], 2 * SECOND)
                    self.assertEqual(report["first_restored_after_up_ns"], 5525 * MS)
                    self.assertEqual(report["max_reply_gap_ns"], 3 * SECOND)
                    self.assertEqual(report["restored_round_trips"], 10)

    def test_deadline_on_both_clocks(self):
        for size in (8, 1232):
            for tap, host in ((999, 999.999), (999, 1000), (999, 1001), (1000, 999)):
                with self.subTest(size=size, tap=tap, host=host):
                    data = fixture(size, timing={39: (tap, host)})
                    if max(tap, host) < 1000:
                        self.assertEqual(replay(data, require_return=True)["restored_in_final_six"], 6)
                    else:
                        with self.assertRaisesRegex(ValueError, "six timely"):
                            replay(data, require_return=True)

    def test_host_late_baseline_and_survivor(self):
        with self.assertRaisesRegex(ValueError, "healthy baseline"):
            replay(fixture(timing={5: (999, 1001)}))
        result = replay(fixture(timing={13: (999, 1001), 14: (1001, 999)}))
        events = result["by_send_phase"]["disconnected"]
        self.assertEqual(events["late"], [13, 14])
        self.assertEqual(events["host_late"], [13])
        self.assertEqual(events["tap_late"], [14])
        self.assertEqual(result["timely_survivor_replies"], result["survivor_replies"] - 2)

    def test_last_timely_survivor(self):
        timing = {seq: (999, 1001) for seq in range(12, 25)}
        with self.assertRaisesRegex(ValueError, "only late replies"):
            replay(fixture(timing=timing))
        timing[22] = 999, 999.999
        self.assertEqual(replay(fixture(timing=timing))["timely_survivor_replies"], 1)

    def test_reconnect_without_host_reselection(self):
        data = fixture(return_to_a=False)
        self.assertEqual(replay(data)["restored_round_trips"], 0)
        with self.assertRaisesRegex(ValueError, "no restored round trip"):
            replay(data, require_return=True)

    def test_trace_requires_console_evidence(self):
        data = fixture(missing_survivor=True)
        report = replay(data)
        self.assertEqual(report["by_send_phase"]["disconnected"]["missing"], [10, 11, 15])
        self.assertEqual([p["ingress_disconnected"] for p in report["missing_paths"]], [True, True, False])
        self.assertTrue(all(p["survivor_return_stage"] is None for p in report["missing_paths"]))
        self.assertNotIn("console", report)
        with self.assertRaisesRegex(ValueError, "requires console review"):
            replay(data, require_return_trace=True)

    def test_same_missing_survivor_reply_at_five_stages(self):
        # Hold the tap and ping log fixed. Only the independently recorded
        # console observations differ for the missing sequence 15.
        bench = run_path(str(Path(__file__).with_name("cable_console.py")))
        boards = ("mp10", "p4")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bench["candidate"](root)
            pin = bench["enable_trace"](root, boards[1:])
            for size in (8, 1232):
                data = fixture(size, missing_survivor=True)
                rows = bench["capture"](root / f"{size}.jsonl", root, pin, boards, data, trace_return=True)
                for stage in ("not_seen", "rejected_before_admission", "admitted_no_output",
                              "output_error", "output_accepted_locally"):
                    with self.subTest(size=size, stage=stage):
                        seen = stage != "not_seen"
                        admitted = seen and stage != "rejected_before_admission"
                        flags = dict(seen=seen, admitted=admitted, accepted=stage == "output_accepted_locally",
                                     failed=stage == "output_error")
                        evidence = []
                        for line in rows:
                            row = json.loads(line)
                            if row["command"] == "lab returntrace end":
                                for field, present in flags.items():
                                    mask = ((1 << 15) if present else 0)
                                    if field != "failed":
                                        mask |= ((1 << 30) - (1 << 12)) ^ (1 << 15)
                                    row["reply"] = re.sub(rf"{field}=[0-9a-f]{{16}}",
                                                          f"{field}={mask:016x}", row["reply"])
                            if row["command"] == "lab status" and row["board"] == boards[1] and not admitted:
                                # The fourth reply on B is sequence 15.
                                def adjust(match):
                                    n = int(match[1])
                                    return f"replies={n - (n >= 4)} denied={int(seen and n >= 4)}"
                                row["reply"] = re.sub(r"replies=(\d+) denied=0", adjust, row["reply"])
                            evidence.append(json.dumps(row))
                        report = replay(data, polls=evidence, boards=boards, builds=root,
                                        report_sha256=pin, require_return_trace=True)
                        missing = report["console"]["return_trace"]["missing_by_stage"]
                        self.assertEqual(missing["not_seen"], [10, 11] if seen else [10, 11, 15])
                        self.assertIn(15, missing[stage])
                        self.assertEqual(sum(map(len, missing.values())), 3)
                        self.assertEqual(report["replies"], 37)
                        self.assertEqual(report["missing_paths"][-1],
                                         dict(seq=15, phase="disconnected", ingress="new",
                                              ingress_disconnected=False, survivor_return_stage=stage))
                        if stage == "rejected_before_admission":
                            # An unrelated earlier denial cannot explain sequence 15.
                            early = list(map(json.loads, evidence))
                            for row in early:
                                if (row["board"] == boards[1] and row["command"] == "lab status"
                                        and row["start"][0] >= bench["BASE"] + 13 * SECOND):
                                    row["reply"] = row["reply"].replace("denied=0", "denied=1")
                            with self.assertRaisesRegex(ValueError, "denial predates request"):
                                replay(data, polls=map(json.dumps, early), boards=boards, builds=root,
                                       report_sha256=pin, require_return_trace=True)

    def test_mismatched_evidence(self):
        data = fixture()
        for changes in (dict(ping=""), dict(count=39), dict(uncertainty_ns=-1), dict(uncertainty_ns=500*MS),
                        dict(routers=data["routers"][::-1]), dict(up_ns=data["down_ns"]),
                        dict(up_ns=data["up_ns"] + 3 * SECOND), dict(raw=data["raw"][:-1])):
            with self.subTest(fields=list(changes)), self.assertRaises(ValueError):
                replay(data, **changes)

    def test_private_cli(self):
        data = fixture()
        with TemporaryDirectory() as temp:
            tap, log = Path(temp) / "tap.pcap", Path(temp) / "host.ping"
            tap.write_bytes(data["raw"])
            log.write_text(data["ping"])
            args = [sys.executable, TOOLS / "cable_trial.py", tap, str(data["host"]), str(data["peer"]),
                    "--macs", *data["macs"], "--routers", *map(str, data["routers"]), "--ping", log,
                    "--zone", "UTC", "--count", "40", "--size", "8", "--uncertainty-ns", str(10 * MS),
                    "--down-ns", str(data["down_ns"]), "--up-ns", str(data["up_ns"])]
            result = subprocess.run(args, capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(result.stdout), replay(data))
            missing = subprocess.run(args + ["--require-return-trace"], capture_output=True, text=True)
            self.assertEqual((missing.returncode, missing.stdout), (2, ""))
            log.write_text("")
            rejected = subprocess.run(args, capture_output=True, text=True)
            self.assertEqual(rejected.returncode, 2)
            self.assertFalse(rejected.stdout)
            for value in (temp, *data["macs"], *data["routers"], data["host"], data["peer"], data["down_ns"]):
                self.assertNotIn(str(value), result.stdout + result.stderr + rejected.stderr)


if __name__ == "__main__":
    unittest.main()
