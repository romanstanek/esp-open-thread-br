"""Use only validated rounds for failback deadlines and mesh timeout windows."""
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
import sys
import tempfile
import unittest

from runpy import run_path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from soak_deadlines import analyze, mesh_context, mesh_windows, paired_windows, windows
from soak_fixtures import mesh
import soak_routes


class Deadlines(unittest.TestCase):
    def test_inclusive_boundaries(self):
        values = [n + offset for n in (500, 1000, 1500, 2000) for offset in (-0.001, 0, 0.001)]
        self.assertEqual(windows(values)["later_than_ms"], {"500": 10, "1000": 7, "1500": 4, "2000": 1})

    def test_pairs(self):
        summary = paired_windows([(500, 500), (500.001, 1), (1, 1000), (1500, 2000.001)])
        bins = summary["pairs_later_than_ms"]
        self.assertEqual(bins["500"], dict(neither=1, first_only=1, second_only=1, both=1))
        self.assertEqual(bins["1000"], dict(neither=3, first_only=0, second_only=0, both=1))
        self.assertEqual(bins["1500"], dict(neither=3, first_only=0, second_only=1, both=0))
        self.assertEqual(bins["2000"], bins["1500"])

    def test_matched_controls(self):
        start = datetime(2026, 12, 1, 23, 59, 59, tzinfo=timezone.utc)
        rounds, pairs = [], []
        for i in range(71):
            end = start + timedelta(seconds=i*30)
            rounds.append(end)
            last = end - timedelta(milliseconds=3000 if i == 10 else 2800 + i)
            # Sequence zero arrives last. Match both timeout notices separately.
            pairs.extend([SimpleNamespace(index=i, notice=i == 40, rtts=(1, i)),
                          SimpleNamespace(index=i, board="waveshare", notice=i == 50,
                                          rtts=(100 if i == 10 else 5, 3),
                                          received={0: last, 1: last - timedelta(milliseconds=400)})])
        losses = [dict(round=i, direction=k) for i, k in ((10, "p"), (20, "m"), (20, "p"))]
        first, second = mesh_windows(losses, pairs, rounds, "soak")
        self.assertEqual(first["window_us"], 3000000)
        self.assertEqual(first["controls"], dict(count=4, min_us=2800000, median_us=2845000,
                         p95_us=2870000, max_us=2870000, at_least_as_large=0, excess_over_median_us=155000))
        self.assertEqual(second["lost"], ["m", "p"])
        self.assertEqual(second["controls"]["at_least_as_large"], 3)
        wired = first["preceding_wired"]
        self.assertEqual(wired["peak"], dict(rtt_ms=100, controls=dict(
            count=4, median_ms=45, p95_ms=70, at_least_as_large=0)))
        self.assertEqual(wired["waveshare_seq0"]["rtt_ms"], 100)
        self.assertEqual(wired["s3_seq1"]["controls"]["at_least_as_large"], 3)
        self.assertEqual(wired["waveshare_seq1"]["controls"]["at_least_as_large"], 4)
        # A short matched control invalidates the comparison even if seq 1 arrived early.
        pairs[1].received[0] = rounds[0] - timedelta(microseconds=2_594_999)
        with self.assertRaisesRegex(ValueError, "round 0 too short"):
            mesh_windows(losses, pairs, rounds, "soak", fixed_waits=True)

    def test_mesh_context(self):
        pairs = [SimpleNamespace(notice=False) for _ in range(102)]
        rtts = [(34, 35)] * 51
        rtts[9:12] = [(47, 37), (36, None), (37, 34)]
        rtts[19] = (47, 36)
        pairs[2*29].notice = True  # Exclude the window centered at 30.
        event = mesh_context(rtts, pairs, "soak")[10]
        self.assertEqual(event["adjacent_peak"], dict(rtt_ms=47, controls=dict(
            count=2, median_ms=41, p95_ms=47, at_least_as_large=1)))
        self.assertEqual(event["current_mp10_to_p4"]["controls"]["at_least_as_large"], 0)
        self.assertNotIn("current_p4_to_mp10", event)
        rtts[9] = (None, 34)
        self.assertEqual(mesh_context(rtts, pairs, "soak"), {})

    def test_mesh_context_overlap(self):
        pairs = [SimpleNamespace(notice=False) for _ in range(18)]
        rtts = [(34, 35)] * 9
        rtts[4] = (None, None)
        event = mesh_context(rtts, pairs, "smoke")[4]
        self.assertIsNone(event["adjacent_peak"]["controls"])
        self.assertFalse(any(key.startswith("current_") for key in event))

    def test_real_parser(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            timeline, _ = run_path(str(Path(__file__).with_name("soak_paths.py")))["smoke"](root)
            lines = timeline.read_text().splitlines()
            entry = json.loads(lines[4])
            entry["results"]["p"] = False
            lines[4] = json.dumps(entry)
            timeline.write_text("\n".join(lines) + "\n")
            log = root / "mesh.txt"
            with self.assertRaises(ValueError):
                analyze(root, root, "smoke")
            timeout = ("ot ping fd33::2 32 1 1 64 1\n1 packets transmitted, 0 packets received. "
                       "Packet loss = 100.0%.\nDone\nopen-br> ")
            log.write_text(log.read_text().replace(mesh("fd33::2", 1), timeout))
            self.assertEqual(analyze(root, root, "smoke", limit=1)["mesh_timeout_windows"], [])
            event, = analyze(root, root, "smoke")["mesh_timeout_windows"]
            self.assertEqual(event["window_us"], 2000000)
            self.assertEqual(event["lost"], ["p"])
            self.assertIsNone(event["nearby_mesh"])
            self.assertIsNone(event["controls"])
            self.assertIsNone(event["preceding_wired"]["peak"]["controls"])
            lines[2] = lines[2].replace("10Z", "10.595Z")
            lines[4] = lines[4].replace("40Z", "40.594999Z")
            timeline.write_text("\n".join(lines) + "\n")
            self.assertEqual(analyze(root, root, "smoke", fixed_waits=True, limit=1)["rounds"], 1)
            with self.assertRaisesRegex(ValueError, "round 1 too short"):
                analyze(root, root, "smoke", fixed_waits=True)
            lines[4] = lines[4].replace("40.594999Z", "40.595Z")
            timeline.write_text("\n".join(lines) + "\n")
            event, = analyze(root, root, "smoke", fixed_waits=True)["mesh_timeout_windows"]
            self.assertEqual(event["window_us"], 2_595_000)
            original = soak_routes.report

            def changed(*args, **kwargs):
                result = original(*args, **kwargs)
                log.write_text(log.read_text().replace("100.0%", "0.0%"))
                return result

            collected = []
            with patch.object(soak_routes, "report", changed), self.assertRaisesRegex(ValueError, "changed"):
                soak_routes.diagnostic_pairs(root, root, "smoke", False, mesh_rtts=collected)
            self.assertEqual(collected, [])

    def test_prefix(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            run_path(str(Path(__file__).with_name("soak_paths.py")))["smoke"](root)
            summary = analyze(root, root, "smoke", limit=1)
            self.assertTrue(summary["diagnostic_only"])
            self.assertEqual(summary["validated_rounds"], 2)
            self.assertEqual(set(summary["wired"]), {"wired_s3_1232", "wired_waveshare_8"})
            self.assertEqual(sum(row["replies"] for row in summary["wired"].values()), 4)
            with self.assertRaisesRegex(ValueError, "round 0 too short"):
                analyze(root, root, "smoke", fixed_waits=True)
            for limit in (0, 3):
                with self.assertRaises(ValueError):
                    analyze(root, root, "smoke", limit=limit)
            # Corruption outside the requested prefix must still fail replay.
            log = root / "wired.txt"
            log.write_text(log.read_text()[:-30])
            with self.assertRaises(ValueError):
                analyze(root, root, "smoke", limit=1)


if __name__ == "__main__":
    unittest.main()
