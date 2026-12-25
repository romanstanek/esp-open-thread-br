"""Synthetic macOS ping6 captures for the large-payload handoff preflight."""
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean, pstdev
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from handoff_preflight import verify
from paired_echo import review

HOST, PEER = "fd01::1", "fd02::2"


def capture(size, start, delays):
    """Each reply timestamp includes the RTT of its one-second probe."""
    received = [ms for ms in delays if ms is not None]
    lines = [f"PING6({48+size}=40+8+{size} bytes) {HOST} --> {PEER}"]
    for seq, ms in enumerate(delays):
        if ms is None:
            continue
        stamp = datetime(2026, 1, 1, 12) + timedelta(seconds=start + seq, milliseconds=ms)
        lines.append(f"{stamp:%H:%M:%S.%f} {size+8} bytes from {PEER}, "
                     f"icmp_seq={seq} hlim=254 time={ms:.3f} ms")
    sent, got = len(delays), len(received)
    lines += ["", f"--- {PEER} ping6 statistics ---",
              f"{sent} packets transmitted, {got} packets received, {100*(sent-got)/sent:.1f}% packet loss",
              f"round-trip min/avg/max/std-dev = {min(received):.3f}/{mean(received):.3f}/"
              f"{max(received):.3f}/{pstdev(received):.3f} ms"]
    return "\n".join(lines) + "\n"


LARGE = capture(1232, 0, [400, 450, 500])
# The subsequent small trial may lose packets even when the preflight passed.
SMALL = [40] * 12 + [None] + [40] * 11
PING = capture(8, 3, SMALL)


class PairedEcho(unittest.TestCase):
    def setUp(self):
        self.logs = {}
        for step, size in enumerate((8, 1232, 1232, 8, 8, 1232, 1232, 8)):
            order = ("s3", "waveshare") if step < 4 else ("waveshare", "s3")
            for i, peer in enumerate(order):
                paired = 2 <= step <= 5
                start = 43170 + step * 8 + i * (0.005 if paired else 3)
                base = 450 if size == 1232 else 40
                text = capture(size, start, [base + (i * 10 if paired else 0)] * 3)
                self.logs[step, peer] = text if peer == "s3" else text.replace(PEER, "fd02::3")

    def replay(self):
        return review(lambda step, peer: self.logs[step, peer])

    def test_midnight_and_order(self):
        result = self.replay()
        self.assertTrue(result["diagnostic_only"])
        for size, stats in result["payloads"].items():
            self.assertEqual(stats["matched_increases"], 6)
            self.assertEqual(stats["matched_median_change_us"], 5000)
            self.assertEqual(stats["min_inferred_overlap_us"], 445000 if size == 1232 else 35000)
            self.assertEqual(stats["inferred_later_slower"], 6)
            self.assertEqual(stats["inferred_later_minus_earlier_us"], 10000)
            self.assertEqual(stats["max_inferred_skew_us"], 5000)
            self.assertEqual(stats["concurrent_median_us"], 455000 if size == 1232 else 45000)

    def test_inferred_send_order_changes_inside_train(self):
        # Preserve the reply times while moving the inferred second send earlier.
        self.logs[3, "waveshare"] = (self.logs[3, "waveshare"].replace("icmp_seq=1 hlim=254 time=50.000",
                                                                     "icmp_seq=1 hlim=254 time=60.000")
                                      .replace("50.000/50.000/50.000/0.000", "50.000/53.333/60.000/4.714"))
        result = self.replay()["payloads"][8]
        self.assertEqual(result["inferred_order_reversals"], 1)
        self.assertEqual(result["inferred_later_slower"], 5)

    def test_invalid_streams(self):
        original = self.logs[3, "s3"]
        for text in (original.replace(HOST, "fd01::4"), original.replace(PEER, "fd02::3"),
                     capture(8, 43194, [10, 20, 30, 40]), capture(8, 43194, [40, None, 40]),
                     capture(8, 43193, [40]*3), capture(8, 43194.005, [40]*3),
                     capture(8, 43194.015, [40]*3), self.logs[4, "s3"]):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.logs[3, "s3"] = text
                self.replay()

    def test_duplicate_or_off_prefix_endpoint(self):
        originals = self.logs.copy()
        for address in (PEER, "fd03::3"):
            self.logs = {k: v.replace("fd02::3", address) for k, v in originals.items()}
            with self.assertRaises(ValueError):
                self.replay()


class Preflight(unittest.TestCase):
    def test_large_before_lossy_trial(self):
        result = verify(LARGE, PING)
        self.assertEqual((result["min_ms"], result["max_ms"], result["late_1hz"]), (400, 500, 0))

    def test_routed_endpoints(self):
        def trial(host, peer):
            # Keep both logs internally consistent, including all replies.
            return verify(*(text.replace(HOST, host).replace(PEER, peer) for text in (LARGE, PING)))

        for host, peer in (("2001:db8:1:1::1", "2001:db8:1:2::2"), ("2001:db8::1", PEER),
                           (HOST, "fc02::2")):
            with self.subTest(host=host, peer=peer):
                self.assertEqual(trial(host, peer)["max_ms"], 500)
        for host, peer in ((HOST, "fd01::2"), ("fe80::1", PEER), (HOST, "fe80::2"),
                           ("fd01::", PEER), (HOST, "fd02::"), (HOST, "ff02::1"),
                           ("::ffff:c000:201", PEER)):
            with self.subTest(host=host, peer=peer), self.assertRaises(ValueError):
                trial(host, peer)

    def test_one_second_boundary(self):
        result = verify(capture(1232, 0, [999, 1000, 1001]), capture(8, 4, SMALL))
        self.assertEqual(result["late_1hz"], 2)

    def test_midnight_and_handoff_gap(self):
        self.assertEqual(verify(capture(1232, 43197, [400, 450, 500]),
                                capture(8, 43200, SMALL))["max_ms"], 500)
        # Last large reply at 12:00:02.500000, first small at 12:00:07.500000.
        verify(LARGE, capture(8, 7, [500] + SMALL[1:]))
        for start, first in ((7, 500.001), (2, 500)):
            with self.subTest(start=start), self.assertRaises(ValueError):
                verify(LARGE, capture(8, start, [first] + SMALL[1:]))

    def test_reordered_replies(self):
        lines = capture(1232, 0, [1500, 400, 500]).splitlines(keepends=True)
        lines[1], lines[2] = lines[2], lines[1]
        lines.insert(1, "12:00:01.000000 Request timeout for seq 0\n")
        self.assertEqual(verify("".join(lines), PING)["late_1hz"], 1)

    def test_large_send_cadence(self):
        # Keep RTTs, arrival order and the gap to the small trial valid.
        ping = capture(8, 4, SMALL)
        for stamp, early, late, too_early, too_late in (
                ("01.450000", "00.950000", "01.950000", "00.949999", "01.950001"),
                ("02.500000", "02.000000", "03.000000", "01.999999", "03.000001")):
            for allowed in (early, late):
                verify(LARGE.replace("12:00:" + stamp, "12:00:" + allowed), ping)
            for bad in (too_early, too_late):
                with self.subTest(stamp=bad), self.assertRaises(ValueError):
                    verify(LARGE.replace("12:00:" + stamp, "12:00:" + bad), ping)
        # A fresh last reply cannot rescue a stale or compressed train.
        for first, second in (("11:00:00.400000", "11:00:01.450000"),
                              ("12:00:01.800000", "12:00:01.950000")):
            with self.subTest(first=first), self.assertRaises(ValueError):
                verify(LARGE.replace("12:00:00.400000", first).replace("12:00:01.450000", second), ping)

    def test_overlap_before_last_large_reply(self):
        # A late first small reply can hide a send during the preflight.
        with self.assertRaises(ValueError):
            verify(LARGE, capture(8, 2, [600] + SMALL[1:]))
        # Sequence zero arrived first but was sent after sequence one.
        with self.assertRaises(ValueError):
            verify(LARGE, PING
                   .replace("icmp_seq=0 ", "icmp_seq=99 ", 1)
                   .replace("icmp_seq=1 ", "icmp_seq=0 ", 1)
                   .replace("icmp_seq=99 ", "icmp_seq=1 ", 1))

    def test_large_integrity(self):
        lines = LARGE.splitlines(keepends=True)
        for damaged in (
            "", LARGE + LARGE, "".join(lines[1:]), "".join(lines[:-1]),
            LARGE + lines[-1], LARGE.replace(lines[2], ""), LARGE.replace(lines[2], lines[2]*2),
            capture(1232, 0, [400, None, 500]), capture(1232, 0, [400, 450, 500, 550]),
            capture(8, 0, [400, 450, 500]), LARGE.replace("1240 bytes", "16 bytes", 1),
            LARGE.replace("icmp_seq=2", "icmp_seq=1"), LARGE.replace("icmp_seq=2", "icmp_seq=3"),
            LARGE.replace("3 packets received", "2 packets received"),
            LARGE.replace("0.0% packet loss", "4.2% packet loss"),
            LARGE.replace("hlim=254", "hlim=0", 1), LARGE.replace("hlim=254", "hlim=256", 1),
            LARGE.replace("time=450.000", "time=nan"),
            LARGE.replace("12:00:01.450000", "12:00:00.399999"),
            LARGE.replace("12:00:00.400000 ", ""), LARGE.replace("400.000/450.000", "410.000/450.000"),
            LARGE.replace("/450.000/", "/455.000/"), LARGE.replace("/40.825 ms", "/50.825 ms"),
            LARGE.replace(f"from {PEER}", "from fd02::3", 1),
            LARGE.replace(f"--- {PEER}", "--- fd02::3"),
        ):
            with self.subTest(damaged=damaged), self.assertRaises(ValueError):
                verify(damaged, PING)

    def test_trial_binding(self):
        for wrong in ("", PING.replace(HOST, "fd01::3"), PING.replace(PEER, "fd02::3"),
                      PING.replace("40.000/40.000", "40.000/45.000"),
                      PING.replace("12:00:03.040000", "12:00:03.010000 Request timeout for seq 0\n12:00:03.040000"),
                      PING.replace(f"--- {PEER}", "--- fd02::3"),
                      PING.replace(f"from {PEER}", "from fd02::3", 1), PING.replace("16 bytes", "1240 bytes", 1),
                      capture(1232, 3, SMALL), capture(8, 2, SMALL), capture(8, -30, SMALL)):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                verify(LARGE, wrong)


if __name__ == "__main__":
    unittest.main()
