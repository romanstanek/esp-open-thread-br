"""Synthetic paired wired and mesh history, including prefixes with missing replies."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from soak_neighbors import analyze, mesh_neighbors, mesh_runs, neighbors


def history(n):
    origin = datetime(2026, 12, 1, tzinfo=timezone.utc)
    rounds = [origin + timedelta(seconds=30*i) for i in range(n)]
    pairs = []
    for i in range(n):
        for j, board in enumerate(("s3", "waveshare")):
            pairs.append(SimpleNamespace(index=i, board=board, size=1232 if i % 2 == j else 8,
                                         rtts=(2, 3) if not j else (20, 40)))
    return pairs, rounds


class Neighbors(unittest.TestCase):
    def test_missing_first_matching_and_ties(self):
        pairs, rounds = history(265)
        for i, peak in enumerate((101, 102, 103, 104, 105), 1):
            pairs[2*i+1].rtts = (peak, 10)
        pairs[7].rtts = (None, 40)
        # Exclude center 13 for mesh, 23 for the other board and 33 for a
        # late neighbor. Centers 43 to 243 inclusive give 21 clean controls.
        pairs[2*23].rtts = (1, 1000)
        pairs[2*35+1].rtts = (1000, 30)
        row, second, first = neighbors(pairs, rounds, "soak", {11})
        self.assertEqual((row["board"], row["payload"], row["companion_seq"]), ("waveshare", 1232, 1))
        self.assertTrue(row["wired_loss"])
        self.assertTrue(row["truncated_before"])
        self.assertFalse(row["truncated_after"])
        self.assertEqual({k: v["rtt_ms"] for k, v in row["matched"].items()},
                         dict(previous_same=101, previous_other=102, next_other=104, next_same=105,
                              companion=40))
        self.assertEqual(row["matched"]["companion"]["controls"],
                         dict(count=21, median_ms=40, p95_ms=40, at_least_as_large=21))
        self.assertEqual(row["matched"]["next_same"]["controls"]["at_least_as_large"], 0)
        self.assertEqual(second["slow_sequences"], [1])
        self.assertEqual(second["companion_seq"], 0)
        self.assertEqual(second["matched"]["companion"]["controls"]["median_ms"], 2)
        self.assertEqual(first["slow_sequences"], [0])
        self.assertEqual(first["companion_seq"], 1)
        rounds[243] += timedelta(microseconds=1)
        row = neighbors(pairs, rounds, "soak", {11})[0]
        self.assertEqual(row["matched"]["companion"]["controls"]["count"], 20)

    def test_missing_neighbor_and_two_affected_slots(self):
        pairs, rounds = history(3)
        pairs[0].rtts = (1000, 1001)
        pairs[2].rtts = (None, 1000)
        a, b = neighbors(pairs, rounds, "soak", {0})
        self.assertTrue(a["mesh_loss"])
        self.assertEqual(a["unavailable"], dict(previous_same="outside_prefix",
                         previous_other="outside_prefix", next_other="incomplete_pair",
                         companion="both_affected"))
        self.assertEqual(a["matched"], dict(next_same=dict(rtt_ms=3, controls=None)))
        self.assertIsNone(b["companion_seq"])
        self.assertEqual(b["matched"]["previous_other"]["rtt_ms"], 1001)

    @patch("soak_neighbors.diagnostic_pairs")
    def test_validated_prefix(self, replay):
        pairs, rounds = history(17)
        pairs[4].rtts = (None, 10)
        pairs[-1].rtts = (1001, 10)
        rtts = [(35, 31)] * 17
        rtts[3] = (None, 32)

        def validated(*args, mesh_rtts, **kwargs):
            mesh_rtts.extend(rtts)
            return dict(health_issues=["issue"], probes=dict(mesh_losses=[dict(round=3)])), pairs, rounds

        replay.side_effect = validated
        report = analyze("dir", "root", "soak", btmf=True, limit=3)
        replay.assert_called_once_with("dir", "root", "soak", True, allow_wired_loss=True, mesh_rtts=rtts)
        self.assertTrue(report["diagnostic_only"])
        self.assertFalse(report["passed"])
        self.assertEqual(report["health_issues"], ["issue"])
        self.assertEqual(report["mesh_loss_rounds"], [])
        self.assertEqual(report["mesh_events"], [])
        row, = report["events"]
        self.assertTrue(row["truncated_after"])
        self.assertEqual(row["unavailable"]["next_other"], "outside_prefix")
        self.assertIsNone(row["matched"]["companion"]["controls"])
        event, = analyze("dir", "root", "soak", limit=4)["mesh_events"]
        self.assertEqual(event["unavailable"]["next_other"], "outside_prefix")
        self.assertIsNone(event["matched"]["previous_same"]["difference_controls"])
        self.assertIsNone(event["mp10_ms"])
        self.assertEqual(event["p4_ms"], 32)
        for limit in (0, 18):
            with self.assertRaises(ValueError):
                analyze("dir", "root", "soak", limit=limit)
        rtts[3] = (32, 32)
        with self.assertRaises(ValueError):
            analyze("dir", "root", "soak")

    def test_mesh_runs(self):
        rows = [(35, None), (1000, 34), (36, 1008), (37, 35), (None, 999), (33, 36), (34, 1001)]
        run, mp, loss, last = mesh_runs(rows)
        self.assertEqual(run, dict(initiator="p4", first_round=0, s3_payload=1232, rtts_ms=[None, 1008],
                                   opposite_initiator_ms=[35, 36], intervening_ms=[34]))
        self.assertEqual((mp["first_round"], mp["s3_payload"], mp["rtts_ms"]), (1, 8, [1000]))
        self.assertEqual(loss["rtts_ms"], [None])
        self.assertEqual(last["first_round"], 6)
        self.assertEqual(mesh_runs([(None, None), (34, 35), (999, 1000)])[1]["rtts_ms"], [None, 1000])

    def test_mesh_pair_matching(self):
        pairs, rounds = history(265)
        rtts = [(30, 32)] * len(rounds)
        rtts[1:6] = [(32, 34), (47, 34), (36, None), (31, 39), (40, 41)]
        pairs[2*11].rtts = (None, 12)
        pairs[2*25+1].rtts = (1000, 10)
        rtts[32] = (None, 34)
        # Remaining centers 43 through 243. Only the latter ties the
        # observed difference and only in the previous round.
        rtts[242] = (47, 34)
        event, _ = mesh_neighbors(pairs, rounds, "soak", rtts)
        self.assertEqual((event["round"], event["mp10_ms"], event["p4_ms"]), (3, 36, None))
        self.assertTrue(event["truncated_before"])
        self.assertFalse(event["truncated_after"])
        slot = event["matched"]["previous_other"]
        self.assertEqual((slot["difference_ms"], slot["minimum_ms"]), (13, 34))
        self.assertEqual(slot["difference_controls"],
                         dict(count=21, median_ms=-2, p95_ms=-2, at_least_as_large=1))
        self.assertEqual(slot["minimum_controls"],
                         dict(count=21, median_ms=30, p95_ms=30, at_least_as_large=1))
        self.assertEqual(event["matched"]["next_other"]["difference_ms"], -8)
        self.assertEqual(event["matched"]["next_same"]["minimum_ms"], 40)
        rounds[243] += timedelta(microseconds=1)
        row = mesh_neighbors(pairs, rounds, "soak", rtts)[0]["matched"]["previous_other"]
        self.assertEqual(row["difference_controls"]["at_least_as_large"], 0)

    def test_mesh_adjacent_loss(self):
        pairs, rounds = history(3)
        rtts = [(None, None), (32, None), (35, 30)]
        first, second = mesh_neighbors(pairs, rounds, "soak", rtts)
        self.assertEqual(first["unavailable"]["next_other"], "incomplete_pair")
        self.assertEqual(second["unavailable"]["previous_other"], "incomplete_pair")
        self.assertEqual(second["matched"]["next_other"]["difference_ms"], 5)
        self.assertIsNone(second["matched"]["next_other"]["minimum_controls"])
        with self.assertRaises(ValueError):
            mesh_neighbors(pairs, rounds, "soak", rtts[:-1])

    def test_misaligned(self):
        pairs, rounds = history(6)
        with self.assertRaises(ValueError):
            neighbors(pairs[:-1], rounds, "soak", set())
        pairs[0], pairs[1] = pairs[1], pairs[0]
        with self.assertRaises(ValueError):
            neighbors(pairs, rounds, "soak", set())


if __name__ == "__main__":
    unittest.main()
