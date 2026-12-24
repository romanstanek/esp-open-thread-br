"""Synthetic tap evidence for loss of a selected leader and a later election."""
from io import BytesIO
from ipaddress import IPv6Network
from pathlib import Path
from runpy import run_path
import json
import subprocess
import sys
import tempfile
import unittest

from route_expiry_packets import ra_frame, rio_option

fixture = run_path(str(Path(__file__).with_name("handoff_wire.py")))
HOST, PEER, A, B, BASE, S, MS, timeline, pcap, capture = (
    fixture[k] for k in ("HOST", "PEER", "A", "B", "BASE", "S", "MS", "timeline", "pcap", "capture"))
from power_cut import verify

# The fixed-ingress fixture orders the MACs host, B, A. The selected
# gateway in this trial is A, with B surviving the cut.
client, survivor, old = fixture["MACS"]
MACS = (client, old, survivor)
CUT = BASE + 6500 * MS
START, END = BASE + 15500 * MS, BASE + 16500 * MS
REQUESTS = "A" * 9 + "B" * 7 + "AA" + "B" * 7
REPLIES = "A" * 6 + "B---" + "B" * 6 + "---" + "B" * 6


def trial(size=8, requests=REQUESTS, replies=REPLIES):
    rows = timeline(requests, replies, size=size)
    # Probe 6 left via A before the cut. Its late reply through B must
    # not count as the first recovered post-cut request.
    rows[6, 1] = CUT + 125 * MS, rows[6, 1][1]
    return rows


def replay(rows, *, size=8, count=len(REQUESTS), cut=CUT, start=START, end=END, macs=MACS, **opts):
    return verify(BytesIO(pcap(rows)), HOST, PEER, macs, count, size, cut, start, end, **opts)


def ping(size, delays):
    text = capture(size, BASE // S % 86400 - 43200, delays)
    return text.replace("fd01::1", str(HOST)).replace("fd02::2", str(PEER)).replace("hlim=254", "hlim=62")


class PowerCut(unittest.TestCase):
    def test_full_election_cli(self):
        # A second loss window straddles the role change two minutes later.
        requests = "A" * 39 + "B" * 118 + "A" * 12 + "B" * 64
        replies = "B" * 31 + "-" * 10 + "B" * 115 + "-" * 16 + "B" * 61
        with tempfile.TemporaryDirectory() as folder:
            tap = Path(folder) / "tap.pcap"
            log = Path(folder) / "ping.txt"
            tap.write_bytes(pcap(timeline(requests, replies, size=1232)))
            log.write_text(ping(1232, [25 if r == "B" else None for r in replies]))
            command = [sys.executable, str(Path(__file__).resolve().parents[1] / "tools/power_cut.py"),
                       str(tap), str(HOST), str(PEER), "--macs", *MACS, "--require-windows", "--count", "233", "--size", "1232",
                       "--ping", str(log), "--cut-ns", str(BASE + 30500 * MS),
                       "--promotion-start-ns", str(BASE + 156 * S), "--promotion-end-ns", str(BASE + 158 * S)]
            run = subprocess.run(command, capture_output=True, text=True, check=True)
            result = json.loads(run.stdout)
            self.assertNotIn(str(PEER), run.stdout)
            self.assertEqual(result["changes"], [39, 157, 169])
            self.assertEqual(result["max_reply_gap_ns"], 17 * S)
            self.assertEqual(result["by_send_phase"]["uncertain"]["missing_old"], 2)
            self.assertEqual(result["by_send_phase"]["before"]["missing_new"], 2)
            self.assertEqual(result["by_send_phase"]["after"]["missing_new"], 3)
            self.assertEqual(result["paths"]["old->new"], 31)
            self.assertEqual(result["sustained_start"], 172)
            self.assertEqual(result["baseline_span_ns"], 30 * S)
            self.assertEqual(result["recovered_span_ns"], 60 * S)
            # Reject a one-second shortfall even with a matching host log.
            for seq in (30, 172):
                shortened = replies[:seq] + "-" + replies[seq+1:]
                rows = timeline(requests, shortened, size=1232)
                delays = [25 if r == "B" else None for r in shortened]
                with self.subTest(seq=seq), self.assertRaisesRegex(ValueError, "30 s baseline"):
                    replay(rows, size=1232, count=233, cut=BASE + 30500 * MS,
                           start=BASE + 156 * S, end=BASE + 158 * S,
                           ping=ping(1232, delays), require_windows=True)
            tap.write_bytes(tap.read_bytes()[:-1])
            bad = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(bad.returncode, 2)
            self.assertNotIn(str(PEER), bad.stderr)
            self.assertFalse(bad.stdout)

    def test_two_outages(self):
        for size in (8, 1232):
            delays = [25 if path != "-" else None for path in REPLIES]
            delays[6] = 625
            result = replay(trial(size), size=size, ping=ping(size, delays))
            with self.assertRaisesRegex(ValueError, "hop limits"):
                replay(trial(size), size=size, ping=ping(size, delays).replace("hlim=62", "hlim=63", 1))
            self.assertEqual(result["requests"], 25)
            self.assertEqual(result["replies"], 19)
            self.assertEqual(result["payload_bytes"], size)
            self.assertEqual(result["changes"], [9, 16, 18])
            self.assertEqual(result["first_new_request"], 9)
            self.assertEqual(result["missing_old"], [7, 8, 16, 17])
            self.assertEqual(result["missing_new"], [9, 18])
            self.assertEqual(result["late_pre_cut_replies"], 1)
            self.assertEqual(result["first_b_after_cut_ns"], 3525 * MS)
            self.assertEqual(result["first_six_start"], 10)
            self.assertEqual(result["sustained_start"], 19)
            self.assertEqual(result["sustained_after_cut_ns"], 12525 * MS)
            self.assertEqual(result["promotion_window_after_cut_ns"], [9 * S, 10 * S])
            self.assertEqual([(c["seq"], c["ingress"], c["promotion"]) for c in result["path_changes"]],
                             [(9, "new", "before"), (16, "old", "uncertain"), (18, "new", "after")])
            self.assertEqual([(r["first"], r["last"], r["old"], r["new"])
                              for r in result["post_cut_loss_runs"]], [(7, 9, 2, 1), (16, 18, 2, 1)])
            for seq, wrong in ((7, 25), (10, None), (19, 300)):
                altered = delays.copy()
                altered[seq] = wrong
                with self.subTest(size=size, seq=seq), self.assertRaises(ValueError):
                    replay(trial(size), size=size, ping=ping(size, altered))

    def test_missing_pre_cut_is_distinct_from_late_arrival(self):
        rows = trial()
        del rows[6, 1]
        report = replay(rows)
        self.assertEqual(report["missing_pre_cut"], [6])
        self.assertEqual(report["late_pre_cut_replies"], 0)
        post = sum(p["missing_new"] + p["missing_old"] for p in report["by_send_phase"].values())
        self.assertEqual(len(report["missing_pre_cut"]) + post, report["requests"] - report["replies"])
        self.assertEqual(report["post_cut_loss_runs"][0]["first"], 7)
        self.assertEqual(replay(trial())["missing_pre_cut"], [])

    def test_no_reselection_and_reordered_replies(self):
        rows = trial(requests="A" * 9 + "B" * 16)
        # Replies 11 and 20 arrive before 10 and 19, respectively.
        for i in (10, 19):
            rows[i, 1] = BASE + i * S + 1100 * MS, rows[i, 1][1]
        result = replay(rows)
        self.assertEqual(result["changes"], [9])
        self.assertEqual(result["missing_old"], [7, 8])
        self.assertEqual(result["missing_new"], [9, 16, 17, 18])
        self.assertEqual(result["first_b_after_cut_ns"], 4525 * MS)
        self.assertEqual(result["sustained_after_cut_ns"], 13600 * MS)
        self.assertEqual(result["max_recovered_rtt_ns"], 1100 * MS)

    def test_lossless_switch_in_either_direction(self):
        paths = "A" * 7 + "B" * 18
        for forward in (True, False):
            order = paths if forward else paths.translate(str.maketrans("AB", "BA"))
            result = replay(timeline(order, order), macs=MACS if forward else fixture["MACS"])
            self.assertEqual(result["changes"], [7])
            self.assertEqual(result["late_pre_cut_replies"], 0)
            self.assertEqual(result["first_b_after_cut_ns"], 525 * MS)
            self.assertEqual(result["missing_old"], [])
            self.assertEqual(result["missing_new"], [])
            self.assertEqual(result["post_cut_loss_runs"], [])

    def test_pre_cut_withdrawal(self):
        for bits in (64, 128):
            prefix = IPv6Network((PEER, bits), strict=False)
            rows = trial()
            for lifetime in (1800, 0):
                rows["ra"] = CUT - MS, ra_frame(src="fe80::a", src_mac=A,
                    options=[rio_option(prefix, lifetime, length=3)])
                if lifetime:
                    replay(rows)
                else:
                    with self.subTest(bits=bits), self.assertRaises(ValueError):
                        replay(rows)

    def test_wrapped_withdrawal(self):
        prefix = IPv6Network((PEER, 64), strict=False)
        frame = ra_frame(src="fe80::a", src_mac=A, options=[rio_option(prefix, 0)])
        length = len(frame) - 54 + 8
        wrapped = frame[:18] + length.to_bytes(2, "big") + bytes(1) + frame[21:54] + bytes([58]) + bytes(7) + frame[54:]
        rows = trial()
        rows["ra"] = CUT - MS, wrapped
        with self.assertRaises(ValueError):
            replay(rows)

    def test_no_departing_gateway_traffic_after_cut(self):
        # A B reply cannot rescue a request addressed to A after the cut.
        for i in (7, 16):
            rows = trial(replies=REPLIES[:i] + "B" + REPLIES[i+1:])
            with self.subTest(request=i), self.assertRaises(ValueError):
                replay(rows)
        for i in (6, 10, 22):
            rows = trial(replies=REPLIES[:i] + "A" + REPLIES[i+1:])
            with self.subTest(reply=i), self.assertRaises(ValueError):
                replay(rows)
        for lifetime in (0, 1800):
            rows = trial()
            prefix = IPv6Network((PEER, 64), strict=False)
            options = [rio_option(prefix, lifetime)]
            rows["ra"] = CUT + MS, ra_frame(src="fe80::a", src_mac=A, options=options)
            with self.subTest(lifetime=lifetime), self.assertRaises(ValueError):
                replay(rows)
            rows["ra"] = CUT + MS, ra_frame(src="fe80::b", src_mac=B, options=options)
            replay(rows)

    def test_required_baseline_and_final_window(self):
        for seq in (2, 19, 24):
            rows = trial()
            del rows[seq, 1]
            with self.subTest(seq=seq), self.assertRaises(ValueError):
                replay(rows)
        for opts in (dict(cut=BASE + 4500 * MS), dict(end=BASE + 19500 * MS),
                     dict(start=CUT - MS), dict(start=END + MS), dict(end=True),
                     dict(cut=BASE + 6 * S), dict(cut=CUT + 125 * MS),
                     dict(macs=fixture["MACS"]), dict(count=24), dict(count=26), dict(size=1232)):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                replay(trial(), **opts)

    def test_integrity_and_cadence(self):
        for offset in (-400, 400):
            rows = trial()
            stamp, frame = rows[8, 0]
            rows[8, 0] = stamp + offset * MS, frame
            with self.assertRaises(ValueError):
                replay(rows)
        rows = trial()
        del rows[8, 0]
        with self.assertRaises(ValueError):
            replay(rows)
        rows = trial()
        stamp, frame = rows[10, 1]
        rows[10, 1] = stamp, frame[:-1] + bytes([frame[-1] ^ 1])
        with self.assertRaises(ValueError):
            replay(rows)


if __name__ == "__main__":
    unittest.main()
