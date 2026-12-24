"""Synthetic whole-second board clocks and internal heap observations."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from runpy import run_path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import soak_memory
from soak_memory import inspect, trend


def polls(count=25):
    return [dict(t=86400 + i * 300, heap=dict(free=90000, alloc=110000, free_blocks=10,
                                              alloc_blocks=20, min_free=80000, largest=45000))
            for i in range(count)]


class MemoryTrend(unittest.TestCase):
    def test_allocation_recovery(self):
        rows = polls(49)
        for row in rows[25:37]:
            row["heap"]["alloc_blocks"] += 1
            row["heap"]["free"] -= 160
        result = trend(rows)
        series = result["hourly_medians"]
        self.assertEqual([h["last_sample"] for h in series], [24, 36, 48])
        self.assertEqual([h["free"] for h in series], [90000, 89840, 90000])
        self.assertEqual([h["alloc_blocks"] for h in series], [20, 21, 20])
        self.assertFalse(result["median_windows_overlap"])
        self.assertTrue(trend(rows[:25])["median_windows_overlap"])

    def test_full_replay_and_changed_log(self):
        fixture = run_path(str(Path(__file__).with_name("soak_shortfall.py")))["fixture"]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            logs = root / "logs"
            logs.mkdir()
            fixture(logs, root)
            report = inspect(logs, root, "soak")
            self.assertTrue(report["diagnostic_only"])
            self.assertNotIn("passed", report)
            self.assertEqual(report["mesh_losses"], 0)
            self.assertEqual(report["samples"], 577)
            self.assertEqual(report["boards"]["s3"]["hours"], 47)
            self.assertEqual(len(report["boards"]["mp10"]["hourly_medians"]), 47)
            original = soak_memory.report

            def changing(*args, **kwargs):
                result = original(*args, **kwargs)
                with (logs / "mp10.log").open("a") as stream:
                    stream.write("\n")
                return result

            with patch.object(soak_memory, "report", changing), self.assertRaisesRegex(ValueError, "changed"):
                inspect(logs, root, "soak")

    def test_loss_requires_progress_and_matching_timeout(self):
        fixture = run_path(str(Path(__file__).with_name("soak_shortfall.py")))["fixture"]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            logs = root / "logs"
            logs.mkdir()
            fixture(logs, root)
            timeline = logs / "timeline.jsonl"
            lines = timeline.read_text().splitlines()
            row = json.loads(lines[2])
            row["results"]["m"] = False
            lines[2] = json.dumps(row)
            lines[-1] = json.dumps(dict(json.loads(lines[-1]), probe_anomalies=1))
            timeline.write_text("\n".join(lines) + "\n")
            with self.assertRaises(ValueError):
                inspect(logs, root, "soak", progress=True, diagnose_loss=True)

            radio = logs / "mesh.txt"
            prompt = "open-br> "
            first, rest = radio.read_text().split(prompt, 1)
            radio.write_text(first.splitlines()[0] + "\n1 packets transmitted, 0 packets received. "
                             "Packet loss = 100.0%.\nDone\n" + prompt + rest)
            for options in ({}, dict(progress=True), dict(diagnose_loss=True)):
                with self.subTest(options=options), self.assertRaises(ValueError):
                    inspect(logs, root, "soak", **options)
            cli = [sys.executable, "-B", soak_memory.__file__, "soak", str(logs),
                   "--build-root", str(root), "--progress", "--diagnose-loss"]
            result = json.loads(subprocess.check_output(cli, text=True))
            self.assertTrue(result["diagnostic_only"])
            self.assertNotIn("passed", result)
            self.assertEqual(result["mesh_losses"], 1)
            event, = result["loss_intervals"]
            self.assertEqual((event["round"], event["direction"], event["sample_bounds"]), (0, "mp10_to_p4", [0, 1]))
            self.assertEqual(set(event["boards"]), set(soak_memory.PROFILES))
            for board, values in event["boards"].items():
                samples = list(soak_memory.snapshots((logs / (board + ".log")).read_text().splitlines()))
                self.assertEqual(values, {k: [s["heap"][k] for s in samples[:2]]
                                          for k in ("free", "min_free", "largest")})
            self.assertEqual(result["samples"], 577)
            self.assertEqual(set(result["boards"]), set(soak_memory.PROFILES))
            self.assertEqual(result["boards"]["p4"]["hours"], 47)

    def test_warmup_and_minimum_duration(self):
        rows = polls()
        for row in rows[:12]:
            row["heap"].update(free=120000, alloc=80000, largest=99000)
        result = trend(rows)
        self.assertEqual(result["samples"], 13)
        self.assertAlmostEqual(result["hours"], 1)
        self.assertEqual(set(result["metrics"]), set(rows[-1]["heap"]))
        for name, value in rows[-1]["heap"].items():
            self.assertEqual(result["metrics"][name], dict(slope_per_hour=0, change=0,
                             minimum=value, maximum=value, median_change=0))

    def test_linear_leak_with_poll_jitter(self):
        rows = polls(37)
        for i, row in enumerate(rows[12:]):
            row["t"] += i % 3 * 10
            elapsed = row["t"] - rows[12]["t"]
            row["heap"]["free"] -= elapsed
            row["heap"]["alloc"] += elapsed
        result = trend(rows)
        self.assertEqual(result["samples"], 25)
        self.assertAlmostEqual(result["hours"], 2)
        for name, sign in (("free", -1), ("alloc", 1)):
            metric = result["metrics"][name]
            self.assertAlmostEqual(metric["slope_per_hour"], sign * 3600)
            self.assertEqual(metric["change"], sign * 7200)
            # The middle pair of each 12-poll window is 5/6 and 18/19.
            self.assertEqual(metric["median_change"], sign * 3895)

    def test_temporary_dip_uses_interior_samples(self):
        rows = polls()
        rows[22]["heap"].update(free=89909, alloc=110091)
        result = trend(rows)["metrics"]["free"]
        self.assertEqual(result["minimum"], 89909)
        self.assertEqual(result["maximum"], 90000)
        self.assertEqual(result["change"], 0)
        self.assertEqual(result["median_change"], 0)
        # At index 10 of 0..12 the deviation from the mean is four
        # intervals. The sum of squared index deviations is 182.
        self.assertAlmostEqual(result["slope_per_hour"], -91 * 4 * 12 / 182)

    def test_fragmentation_with_constant_free_bytes(self):
        rows = polls(36)
        for i, row in enumerate(rows[12:]):
            row["heap"]["largest"] -= 100 * i
            row["heap"]["free_blocks"] += i
            row["heap"]["alloc_blocks"] += 2 * i
            row["heap"]["min_free"] -= 1 if i >= 18 else 0
        metrics = trend(rows)["metrics"]
        self.assertAlmostEqual(metrics["free"]["slope_per_hour"], 0)
        self.assertAlmostEqual(metrics["largest"]["slope_per_hour"], -1200)
        self.assertEqual(metrics["largest"]["minimum"], 42700)
        self.assertEqual(metrics["largest"]["median_change"], -1200)
        self.assertEqual(metrics["free_blocks"]["change"], 23)
        self.assertAlmostEqual(metrics["free_blocks"]["slope_per_hour"], 12)
        self.assertEqual(metrics["alloc_blocks"]["maximum"], 66)
        self.assertEqual(metrics["min_free"]["median_change"], -0.5)

    def test_clock_and_coverage(self):
        for count in (0, 1, 12, 24):
            with self.subTest(count=count), self.assertRaises(ValueError):
                trend(polls(count))
        for index in (1, 12, 24):
            for step in (-1, 0, 331):
                rows = polls()
                for row in rows[index:]:
                    row["t"] += step - 300
                with self.subTest(index=index, step=step), self.assertRaises(ValueError):
                    trend(rows)
        rows = polls()
        rows[-1]["t"] += 30
        self.assertAlmostEqual(trend(rows)["hours"], 3630 / 3600, places=3)


if __name__ == "__main__":
    unittest.main()
