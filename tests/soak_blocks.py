"""Synthetic fixed-wait captures with alternating mesh anomalies."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from soak_blocks import analyze, blocks


def fixture(n=17):
    origin = datetime(2026, 12, 1, tzinfo=timezone.utc)
    rounds = [origin + timedelta(seconds=30*i) for i in range(n)]
    pairs = []
    for i, end in enumerate(rounds):
        for j, board in enumerate(("s3", "waveshare")):
            pairs.append(SimpleNamespace(index=i, board=board, size=1232 if i % 2 == j else 8,
                                         rtts=(40, 20) if j else (3, 4),
                                         received={0: end-timedelta(seconds=2.8), 1: end-timedelta(seconds=3)}))
    rtts = [(35, 36)] * n
    rtts[:7:2] = [(36, None), (35, 1000), (31, 1005), (36, 1009)]
    return pairs, rounds, rtts


class Blocks(unittest.TestCase):
    def test_fixed_wait_contrast(self):
        pairs, rounds, rtts = fixture()
        for i, us in enumerate((100, 10, 110, 20, 120, 30, 130)):
            pairs[2*i+1].received[0] -= timedelta(microseconds=us)
        row, = blocks(pairs, rounds, "soak", rtts)
        self.assertEqual((row["first_round"], row["initiator"], row["controls"]), (0, "p4", 1))
        self.assertEqual(row["contrast"], dict(value_us=95, controls=dict(
            count=1, median_us=0, p95_us=0, at_least_as_large=0)))
        self.assertEqual(row["affected_peak"]["value_us"], 200130)
        self.assertIsNone(row["slots"][0]["p4_ms"])
        self.assertEqual(row["slots"][2]["residual"]["value_us"], 200110)
        self.assertEqual(row["slots"][0]["wired"]["waveshare"]["rtt_ms"], 40)
        self.assertEqual(row["slots"][0]["wired"]["s3"]["controls"]["at_least_as_large"], 1)
        self.assertTrue(row["truncated_before"])
        self.assertTrue(row["truncated_after"])

    def test_clean_windows_and_time_boundary(self):
        pairs, rounds, rtts = fixture(257)
        pairs[2*11+1].rtts = (None, 40)
        pairs[2*26].rtts = (1000, 30)
        rtts[30] = (1000, 35)
        rtts[44] = (36, None)
        # Eligible windows start at 50 to 240 inclusive in steps of ten.
        row, = blocks(pairs, rounds, "soak", rtts)
        self.assertEqual(row["controls"], 20)
        self.assertEqual(row["contrast"]["controls"]["at_least_as_large"], 20)
        self.assertFalse(row["truncated_after"])
        rounds[240] += timedelta(microseconds=1)
        self.assertEqual(blocks(pairs, rounds, "soak", rtts)[0]["controls"], 19)

    def test_both_initiators_and_overlapping_starts(self):
        pairs, rounds, rtts = fixture()
        rtts[8] = (31, 1010)
        for i in (1, 3, 5, 7):
            rtts[i] = (1000, 40)
        rows = blocks(pairs, rounds, "soak", rtts)
        self.assertEqual([(row["first_round"], row["initiator"]) for row in rows],
                         [(0, "p4"), (1, "mp10"), (2, "p4")])
        rtts[3] = (1001, 1010)
        self.assertEqual([row["initiator"] for row in blocks(pairs, rounds, "soak", rtts)], ["mp10"])

    def test_wait_guard_and_missing_pair(self):
        pairs, rounds, rtts = fixture(7)
        pairs[1].rtts = (None, 42)
        pairs[1].received = {1: rounds[0] - timedelta(milliseconds=2595)}
        row, = blocks(pairs, rounds, "soak", rtts)
        self.assertIsNone(row["slots"][0]["wired"]["waveshare"])
        self.assertIsNone(row["contrast"]["controls"])
        self.assertEqual(row["slots"][0]["residual"]["value_us"], -5000)
        self.assertEqual(row["contrast"]["value_us"], -51250)
        pairs[1].received[1] += timedelta(microseconds=1)
        with self.assertRaises(ValueError):
            blocks(pairs, rounds, "soak", [(31, 32)] * 7)

    def test_unfinished_final_pair_suppresses_elapsed_ranks(self):
        pairs, rounds, rtts = fixture()
        pairs[1].rtts = (None, 42)
        pairs[1].received = {1: rounds[0] - timedelta(milliseconds=4400)}
        row, = blocks(pairs, rounds, "soak", rtts)
        self.assertEqual(row["controls"], 1)
        self.assertEqual(row["incomplete_waveshare_rounds"], [0])
        self.assertIsNone(row["contrast"]["controls"])
        self.assertIsNone(row["affected_peak"]["controls"])
        self.assertIsNone(row["slots"][0]["residual"]["controls"])
        self.assertIsNotNone(row["slots"][1]["residual"]["controls"])
        self.assertIsNotNone(row["slots"][0]["wired"]["s3"])

    @patch("soak_blocks.diagnostic_pairs")
    def test_prefix_and_required_opt_in(self, replay):
        pairs, rounds, rtts = fixture()

        def validated(*args, mesh_rtts, **kwargs):
            mesh_rtts.extend(rtts)
            return dict(health_issues=["issue"]), pairs, rounds

        replay.side_effect = validated
        with self.assertRaises(ValueError):
            analyze("dir", "root", "soak")
        replay.assert_not_called()
        report = analyze("dir", "root", "soak", limit=6, fixed_waits=True)
        self.assertFalse(report["passed"])
        self.assertTrue(report["diagnostic_only"])
        self.assertEqual(report["health_issues"], ["issue"])
        self.assertEqual(report["blocks"], [])
        self.assertEqual(analyze("dir", "root", "soak", limit=7, fixed_waits=True)["blocks"][0]["controls"], 0)
        for limit in (0, 18):
            with self.assertRaises(ValueError):
                analyze("dir", "root", "soak", limit=limit, fixed_waits=True)


if __name__ == "__main__":
    unittest.main()
