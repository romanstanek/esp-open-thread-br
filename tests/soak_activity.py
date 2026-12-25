"""Match closed poll intervals to successful controls using synthetic fleet deltas."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from soak_activity import compare


def fixture(values, per_sample=10):
    total = 4 * per_sample
    paths = {"mp10": [[total, 0, 0] for _ in values], "p4": [[0, total, 0] for _ in values]}
    ip = {board: [dict(ip_tx_ok=n, ip_rx_ok=n+1, ip_tx_err=0, ip_rx_err=1) for n in values]
          for board in ("mp10", "p4", "s3", "waveshare")}
    return paths, ip


class Activity(unittest.TestCase):
    def test_fleet_peaks_count_complete_controls_once(self):
        paths, ip = fixture([0] * 22)
        ip["p4"][21] = None
        ip["s3"][1]["ip_tx_ok"] = 10
        ip["p4"][1]["ip_rx_ok"] = 5
        ip["mp10"][0]["ip_tx_ok"] = 1
        event, = compare(paths, ip, [dict(round=0, direction="m")], 10)
        self.assertEqual(event["controls"], 21)
        self.assertEqual(event["fleet_counts_above_p95"], dict(
            value=1, controls=dict(count=20, median=0, p95=0, at_least_as_large=1)))
        ip["waveshare"][0] = None
        event, = compare(paths, ip, [dict(round=0, direction="m")], 10)
        self.assertIsNone(event["fleet_counts_above_p95"])

    def test_match_exact_split_and_exclude_whole_loss_intervals(self):
        paths, ip = fixture([40, 10, 500, 800, 40, 600, 20, 50])
        # All eight intervals are mixed. Change only requests in interval
        # two and only replies in interval five, preserving both totals.
        for i in range(8):
            requests, replies = 18 + int(i == 2), 28 + int(i == 5)
            paths["mp10"][i] = [requests, replies, 0]
            paths["p4"][i] = [40 - requests, 40 - replies, 0]
        losses = [dict(round=r, direction=d) for r, d in ((1, "m"), (9, "m"), (9, "p"), (30, "p"))]
        first, second = compare(paths, ip, losses, 10)
        self.assertEqual(first["sample_bounds"], [0, 1])
        self.assertEqual(second["sample_bounds"], [3, 4])
        self.assertEqual((first["losses"], second["losses"]), (3, 1))
        for event in (first, second):
            self.assertEqual(event["controls"], 4)
            self.assertEqual(set(event["boards"]), set(ip))
        self.assertEqual(first["boards"]["mp10"]["ip_tx_ok"], dict(
            value=40, controls=dict(count=4, median=30, p95=50, at_least_as_large=2)))
        self.assertEqual(second["boards"]["p4"]["ip_rx_ok"], dict(
            value=801, controls=dict(count=4, median=31, p95=51, at_least_as_large=0)))
        self.assertEqual(first["boards"]["waveshare"]["ip_tx_err"], dict(
            value=0, controls=dict(count=4, median=0, p95=0, at_least_as_large=4)))

    def test_counter_gaps_are_per_board(self):
        paths, ip = fixture([10, 12, 15, 30])
        ip["p4"][1] = None
        ip["mp10"][3] = None
        ip["s3"] = [None, ip["s3"][1], None, None]
        event, = compare(paths, ip, [dict(round=10, direction="p")], 10)
        self.assertEqual(event["sample_bounds"], [1, 2])
        self.assertEqual(event["controls"], 3)
        boards = event["boards"]
        self.assertIsNone(boards["p4"])
        self.assertEqual(boards["mp10"]["ip_tx_ok"], dict(
            value=12, controls=dict(count=2, median=12.5, p95=15, at_least_as_large=1)))
        self.assertEqual(boards["waveshare"]["ip_rx_err"], dict(
            value=1, controls=dict(count=3, median=1, p95=1, at_least_as_large=3)))
        self.assertEqual(boards["s3"]["ip_rx_ok"], dict(value=13, controls=None))

    def test_reply_counts_use_synchronous_endpoints(self):
        paths, ip = fixture([10, 10, 11, 11, 11, 10])
        ip["mp10"][3]["ip_tx_ok"] = 10
        ip["p4"][4]["ip_rx_ok"] = 11
        ip["p4"][5] = None
        for direction, src, dst, above in (("p", "p4", "mp10", 1), ("m", "mp10", "p4", 3)):
            event, = compare(paths, ip, [dict(round=0, direction=direction)], 10)
            self.assertEqual(event["reply_counts"], dict(sender=dst, receiver=src, tx=10, rx=11,
                                                          controls=4, same_pair=1, both_one_higher=above))
        events = compare(paths, ip, [dict(round=r, direction="p") for r in (0, 1, 51)], 10)
        self.assertEqual([event["reply_counts"] for event in events], [None, None])

    def test_starting_round_parity(self):
        paths, ip = fixture([99, 10, 100, 12], per_sample=1)
        event, = compare(paths, ip, [dict(round=1, direction="m")], 1)
        self.assertEqual(event["controls"], 1)
        self.assertEqual(event["boards"]["mp10"]["ip_tx_ok"], dict(
            value=10, controls=dict(count=1, median=12, p95=12, at_least_as_large=1)))
        self.assertEqual(compare(paths, ip, [], 1), [])

    def test_no_successful_control(self):
        paths, ip = fixture([10, 10])
        losses = [dict(round=9, direction="m"), dict(round=10, direction="p")]
        first, second = compare(paths, ip, losses, 10)
        for event in (first, second):
            self.assertEqual(event["controls"], 0)
            self.assertEqual(event["boards"]["p4"]["ip_tx_ok"], dict(value=10, controls=None))

    def test_nearest_rank_with_outlier(self):
        paths, ip = fixture([20, 1000, *range(1, 20)])
        event, = compare(paths, ip, [dict(round=0, direction="p")], 10)
        self.assertEqual(event["boards"]["p4"]["ip_tx_ok"]["controls"],
                         dict(count=20, median=10.5, p95=19, at_least_as_large=1))

    def test_incomplete_or_unaligned_intervals(self):
        paths, ip = fixture([10, 20])
        with self.assertRaisesRegex(ValueError, "unknown mesh sender"):
            compare(paths, ip, [dict(round=0, direction="s")], 10)
        for r in (-1, 20):
            with self.assertRaises(ValueError):
                compare(paths, ip, [dict(round=r, direction="m")], 10)
        with self.assertRaises(ValueError):
            compare(paths, dict(ip, s3=ip["s3"][:1]), [], 10)
        with self.assertRaises(ValueError):
            compare(dict(paths, p4=paths["p4"][:1]), ip, [], 10)


if __name__ == "__main__":
    unittest.main()
