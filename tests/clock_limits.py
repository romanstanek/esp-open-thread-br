"""Synthetic unit and CLI tests for tools/clock_limits.py."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from soak_fixtures import record

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from clock_limits import inspect, rate_limits
from fleet_endurance import HOST_LINKS
import soak_clocks
from soak_clocks import MODES, PROFILES, rate_bounds


def write_capture(directory, start, mode, sample_times, uptimes, *,
                  elf="0" * 64, boot_ids=None, completed=False):
    span, interval = MODES[mode]
    per_sample = interval // 30
    directory.mkdir(parents=True, exist_ok=True)

    def event(seconds, **fields):
        return json.dumps(dict(utc=(start + timedelta(seconds=seconds)).isoformat(), **fields)) + "\n"

    lines = [event(0, mode=mode, span=span, interval=interval)]
    for i, stamp in enumerate(sample_times):
        lines.append(event(stamp, sample=i))
        if i + 1 < len(sample_times):
            for step in range(per_sample):
                idx = i * per_sample + step
                probe_t = (stamp + 2) if step == 0 else (idx * 30 + 2)
                results = dict(m=True, p=True,
                               s8=True if idx % 2 else None,
                               s1232=None if idx % 2 else True,
                               w1232=True if idx % 2 else None,
                               w8=None if idx % 2 else True)
                results = {k: v for k, v in results.items() if v is not None}
                lines.append(event(probe_t, probes=idx, results=results))
    if completed:
        lines.append(event(sample_times[-1] + 1, completed=True, probe_anomalies=0))
    (directory / "timeline.jsonl").write_text("".join(lines))

    for i, board in enumerate(PROFILES, 1):
        gateway = board in ("mp10", "p4")
        role = "leader" if board == "s3" else "router"
        routes = "routes ready ethernet=fd11::/64 thread=fd22::/64\n" if gateway else ""
        boot_line = ""
        if boot_ids is not None:
            key = "p4_boot_id" if board == "p4" else "uart_boot_id"
            boot_line = f"{key}={boot_ids[board]}\n"
        status = (f"app_elf_sha256={elf}\n{HOST_LINKS[board]} role={role} channel=20 rcp=private-fixture\n"
                  f"thread_router rloc16={i << 10:04x} partition=123\n{boot_line}{routes}"
                  f"Route update failures=0\n"
                  f"lab enabled={int(gateway)} requests=0 replies=0 denied=0\n")
        chunks = []
        for idx, uptime_s in enumerate(uptimes[board]):
            health = record(board, idx, interval, uptime_s=uptime_s).replace("role=router", "role=" + role)
            chunks.append(status + health + status)
        (directory / (board + ".log")).write_text("".join(chunks))


class ClockLimitsTests(unittest.TestCase):
    def assert_model_parity(self, result, expected):
        for key, value in expected.items():
            self.assertEqual(result[key], value)
        for key in ("rate_ppm", "modeled_margin_s", "endpoint", "seven_day"):
            self.assertEqual(key in result, key in expected)

    def test_single_pair_and_minimal_delta(self):
        expected = rate_bounds([0, 100000], [7, 100005], 0, 100000, 0)
        result = rate_limits([0, 100000], [7, 100005], 0, 100000, 0)
        self.assert_model_parity(result, expected)
        self.assertEqual(result["low"]["rate_ppm"], -30.0)
        self.assertEqual(result["high"]["rate_ppm"], -10.0)
        self.assertEqual(result["low"]["scopes"], ["current"])
        self.assertEqual(result["high"]["scopes"], ["current"])
        self.assertEqual(result["low"]["tied_pairs"], 1)
        self.assertEqual(result["high"]["tied_pairs"], 1)
        pair = result["low"]["pairs"][0]
        self.assertEqual(pair, dict(
            scope="current",
            start=dict(source="current", sample=0, index=0, relative_s=0.0, uptime_s=7),
            end=dict(source="current", sample=1, index=1, relative_s=100000.0, uptime_s=100005),
            elapsed_s=100000.0, uptime_delta_s=99998, offset_delta_s=-2.0,
            low_rate_ppm=-30.0, high_rate_ppm=-10.0))
        self.assertEqual(result["high"]["pairs"], [pair])
        self.assertEqual(result["by_scope"], dict(current=dict(
            pair_count=1, compatible=True, low_rate_ppm=-30.0, high_rate_ppm=-10.0,
            constrains_low=True, constrains_high=True)))

        # Minimal two-sample delta == 1 yields low = 0/1 (-1e6 ppm).
        minimal_expected = rate_bounds([0, 1], [10, 11], 0, 60, 0)
        minimal = rate_limits([0, 1], [10, 11], 0, 60, 0)
        self.assert_model_parity(minimal, minimal_expected)
        self.assertEqual(minimal["low"]["rate_ppm"], -1000000.0)
        self.assertEqual(minimal["high"]["rate_ppm"], 1000000.0)
        self.assertEqual(minimal["low"]["tied_pairs"], 1)
        self.assertEqual(minimal["low"]["pairs"][0]["uptime_delta_s"], 1)

    def test_distinct_interior_constraining_pairs(self):
        # Neither bound comes from the full-span (0, 5) pair:
        # At skew 0, (1, 3) and (1, 5) tie exactly for low (+1666.667 ppm) and (0, 4) uniquely constrains high (+2500.0 ppm).
        times = [0.0, 300.0, 600.0, 900.0, 1200.0, 1500.0]
        ticks = [0, 300, 601, 902, 1202, 1503]
        expected = rate_bounds(times, ticks, 0, 1800, 3, interval=300)
        result = rate_limits(times, ticks, 0, 1800, 3, interval=300)
        self.assert_model_parity(result, expected)
        self.assertTrue(result["compatible"])
        self.assertEqual([(p["start"]["sample"], p["end"]["sample"]) for p in result["low"]["pairs"]],
                         [(1, 3), (1, 5)])
        self.assertEqual([(p["start"]["sample"], p["end"]["sample"]) for p in result["high"]["pairs"]],
                         [(0, 4)])

        # With non-zero poll skew, the longer span (1, 5) breaks the low tie while (0, 4) still constrains high.
        skewed_expected = rate_bounds(times, ticks, 200, 1800, 3, interval=300)
        skewed = rate_limits(times, ticks, 200, 1800, 3, interval=300)
        self.assert_model_parity(skewed, skewed_expected)
        self.assertEqual([(p["start"]["sample"], p["end"]["sample"]) for p in skewed["low"]["pairs"]],
                         [(1, 5)])
        self.assertEqual([(p["start"]["sample"], p["end"]["sample"]) for p in skewed["high"]["pairs"]],
                         [(0, 4)])

    def test_exact_ties_and_rounding_near_tie(self):
        times = [0, 300, 600, 900]
        ticks = [0, 300, 601, 901]
        result = rate_limits(times, ticks, 0, 1800, 3, first=1, interval=300)
        self.assert_model_parity(result, rate_bounds(times, ticks, 0, 1800, 3, first=1, interval=300))
        self.assertEqual(result["low"]["tied_pairs"], 4)
        self.assertEqual([(p["start"]["source"], p["start"]["sample"], p["end"]["source"], p["end"]["sample"])
                          for p in result["low"]["pairs"]],
                         [("prior", 0, "current", 1), ("prior", 0, "current", 2),
                          ("current", 0, "current", 1), ("current", 0, "current", 2)])
        self.assertEqual(result["low"]["scopes"], ["prior_to_current", "current"])
        self.assertEqual(result["high"]["tied_pairs"], 1)
        self.assertEqual(result["high"]["scopes"], ["prior_to_current"])
        self.assertEqual(set(result["by_scope"]), {"prior_to_current", "current"})
        self.assertTrue(result["by_scope"]["prior_to_current"]["constrains_low"])
        self.assertTrue(result["by_scope"]["prior_to_current"]["constrains_high"])
        self.assertTrue(result["by_scope"]["current"]["constrains_low"])
        self.assertFalse(result["by_scope"]["current"]["constrains_high"])

        # Two pairs whose low_rate_ppm both round to 0.000, but only one is strictly tighter.
        # Pair (0, 1): elapsed=10000.000001 s, delta=10001 -> low = 10000 / 10000.000001 -> -0.0001 ppm.
        # Pair (0, 2): elapsed=20000.000000 s, delta=20001 -> low = 20000 / 20000.000000 ->  0.0000 ppm.
        near_times = [0.0, 10000.000001, 20000.0]
        near_ticks = [0, 10001, 20001]
        near = rate_limits(near_times, near_ticks, 0, 30000, 3)
        self.assert_model_parity(near, rate_bounds(near_times, near_ticks, 0, 30000, 3))
        self.assertEqual(near["low"]["rate_ppm"], 0.0)
        self.assertEqual(near["low"]["tied_pairs"], 1)
        self.assertEqual([(p["start"]["index"], p["end"]["index"]) for p in near["low"]["pairs"]], [(0, 2)])

    def test_prior_current_labels_and_scopes(self):
        # Reuse the exact prior fixture from tests/soak_clocks.py (first=1).
        times = [-100000, 0, 100000]
        ticks = [0, 99997, 199995]
        expected = rate_bounds(times, ticks, 250, 200000, 3, first=1, interval=100000)
        result = rate_limits(times, ticks, 250, 200000, 3, first=1, interval=100000)
        self.assert_model_parity(result, expected)
        self.assertEqual(set(result["by_scope"]), {"prior_to_current", "current"})
        self.assertEqual(result["low"]["scopes"], ["prior_to_current"])
        self.assertEqual(result["low"]["pairs"][0]["start"],
                         dict(source="prior", sample=0, index=0, relative_s=-100000.0, uptime_s=0))
        self.assertEqual(result["low"]["pairs"][0]["end"],
                         dict(source="current", sample=1, index=2, relative_s=100000.0, uptime_s=199995))

        # With >=2 prior and >=2 current samples, all three scopes are reported.
        # Prior runs at 0 ppm over 10000 s, current runs at 0 ppm over 10000 s,
        # and the 100000 s cross-capture span narrows both low and high bounds.
        wide_times = [-100000, -90000, 0, 10000]
        wide_ticks = [0, 10000, 100000, 110000]
        wide = rate_limits(wide_times, wide_ticks, 250, 172800, 3, first=2, interval=300)
        self.assert_model_parity(wide, rate_bounds(wide_times, wide_ticks, 250, 172800, 3, first=2, interval=300))
        self.assertEqual(list(wide["by_scope"]), ["prior", "prior_to_current", "current"])
        self.assertEqual(wide["low"]["scopes"], ["prior_to_current"])
        self.assertEqual(wide["high"]["scopes"], ["prior_to_current"])
        self.assertEqual(wide["low"]["pairs"][0]["start"]["source"], "prior")
        self.assertEqual(wide["low"]["pairs"][0]["start"]["sample"], 0)
        self.assertEqual(wide["low"]["pairs"][0]["end"]["source"], "current")
        self.assertEqual(wide["low"]["pairs"][0]["end"]["sample"], 1)
        self.assertTrue(wide["by_scope"]["prior_to_current"]["constrains_low"])
        self.assertTrue(wide["by_scope"]["prior_to_current"]["constrains_high"])
        self.assertFalse(wide["by_scope"]["prior"]["constrains_low"])
        self.assertFalse(wide["by_scope"]["current"]["constrains_high"])
        self.assertEqual(wide["by_scope"]["prior"]["pair_count"], 1)
        self.assertEqual(wide["by_scope"]["prior_to_current"]["pair_count"], 4)
        self.assertEqual(wide["by_scope"]["current"]["pair_count"], 1)
        prior_solo = rate_bounds(wide_times[:2], wide_ticks[:2], 250, 172800, 3)
        current_solo = rate_bounds(wide_times[2:], wide_ticks[2:], 250, 172800, 3)
        self.assertEqual([wide["by_scope"]["prior"]["low_rate_ppm"],
                          wide["by_scope"]["prior"]["high_rate_ppm"]], prior_solo["rate_ppm"])
        self.assertEqual([wide["by_scope"]["current"]["low_rate_ppm"],
                          wide["by_scope"]["current"]["high_rate_ppm"]], current_solo["rate_ppm"])

    def test_incompatible_same_scope_and_cross_scope(self):
        # Boundary incompatibility within current: low == high == 0.0 ppm.
        times = [0, 300, 600]
        ticks = [10, 311, 610]
        result = rate_limits(times, ticks, 0, 900, 3, interval=300)
        self.assert_model_parity(result, rate_bounds(times, ticks, 0, 900, 3, interval=300))
        self.assertFalse(result["compatible"])
        self.assertEqual(result["low"]["rate_ppm"], 0.0)
        self.assertEqual(result["high"]["rate_ppm"], 0.0)
        self.assertEqual([(p["start"]["sample"], p["end"]["sample"]) for p in result["low"]["pairs"]], [(0, 1)])
        self.assertEqual([(p["start"]["sample"], p["end"]["sample"]) for p in result["high"]["pairs"]], [(1, 2)])
        self.assertFalse(result["by_scope"]["current"]["compatible"])

        # Every individual scope (prior, prior_to_current, current) is compatible on its own,
        # yet combined is incompatible because prior's low (+1799.64 ppm) exceeds prior_to_current's high (+10.891 ppm).
        cross_times = [-100500, -100000, 0, 1000]
        cross_ticks = [0, 502, 100502, 101502]
        cross = rate_limits(cross_times, cross_ticks, 100, 172800, 3, first=2)
        self.assert_model_parity(cross, rate_bounds(cross_times, cross_ticks, 100, 172800, 3, first=2))
        self.assertFalse(cross["compatible"])
        self.assertTrue(all(scope["compatible"] for scope in cross["by_scope"].values()))
        self.assertEqual(cross["low"]["scopes"], ["prior"])
        self.assertEqual(cross["high"]["scopes"], ["prior_to_current"])
        self.assertGreater(cross["low"]["rate_ppm"], cross["high"]["rate_ppm"])
        self.assertTrue(cross["by_scope"]["prior"]["constrains_low"])
        self.assertFalse(cross["by_scope"]["prior"]["constrains_high"])
        self.assertFalse(cross["by_scope"]["prior_to_current"]["constrains_low"])
        self.assertTrue(cross["by_scope"]["prior_to_current"]["constrains_high"])
        self.assertFalse(cross["by_scope"]["current"]["constrains_low"])
        self.assertFalse(cross["by_scope"]["current"]["constrains_high"])

    def test_validation_rejections(self):
        for bad_skew in (-1, 10001, True, 1.5, None):
            with self.assertRaises(ValueError):
                rate_limits([0, 300], [10, 310], bad_skew, 600, 3)
        for bad_first in (-1, 2, True):
            with self.assertRaises(ValueError):
                rate_limits([0, 300], [10, 310], 0, 600, 3, first=bad_first)
        with self.assertRaises(ValueError):
            rate_limits([0], [10], 0, 600, 3)
        with self.assertRaises(ValueError):
            rate_limits([0, 1], [10, 11], 1000, 600, 3)
        with self.assertRaises(ValueError):
            rate_limits([0, 300], [10, 10], 0, 600, 3)

    def test_directory_inspect_prior_final_exclusion_and_cli(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            prior_dir = root / "prior"
            current_dir = root / "current"
            prior_start = datetime(2026, 1, 1, tzinfo=timezone.utc)
            current_start = prior_start + timedelta(seconds=1000)
            boot_ids = {b: f"{i:016x}" for i, b in enumerate(PROFILES, 1)}

            # Smoke mode has span=60, interval=30 -> 2 ordinary samples (0, 1) and 1 final sample (2).
            # Give sample 2 an aggressive offset (-5 s) in both captures to verify final-sample exclusion.
            prior_times = [4.0, 34.0, 67.0]
            prior_uptimes = {
                "s3": [100, 130, 158],
                "waveshare": [200, 232, 260],  # +2 s in prior -> drives low from prior
                "mp10": [300, 333, 360],       # +3 s in prior, -3 s in current -> incompatible combined
                "p4": [400, 430, 458],
            }
            current_times = [4.0, 34.0, 67.0]
            current_uptimes = {
                "s3": [1100, 1130, 1158],
                "waveshare": [1202, 1230, 1258],  # -2 s in current -> drives high from current
                "mp10": [1303, 1330, 1358],       # incompatible with prior (+3 s vs -3 s)
                "p4": [1400, 1428, 1456],         # -2 s in current -> drives high from current
            }
            write_capture(prior_dir, prior_start, "smoke", prior_times, prior_uptimes,
                          boot_ids=boot_ids, completed=True)
            write_capture(current_dir, current_start, "smoke", current_times, current_uptimes,
                          boot_ids=boot_ids, completed=True)

            # Current-only parity with soak_clocks.inspect.
            solo_expected = soak_clocks.inspect(current_dir, "smoke", 3, skew_ms=100)
            solo = inspect(current_dir, "smoke", 3, skew_ms=100)
            self.assertTrue(solo["diagnostic_only"])
            self.assertNotIn("passed", solo)
            self.assertTrue(solo["final_sample_observed"])
            self.assertFalse(solo["prior_used"])
            self.assertIsNone(solo["prior_final_sample_observed"])
            self.assertEqual(solo["prior_ordinary_samples"], 0)
            self.assertEqual(solo["current_ordinary_samples"], 2)
            self.assertEqual(solo["ordinary_samples"], 2)
            for board in PROFILES:
                self.assert_model_parity(solo["boards"][board], solo_expected["rate_model"]["boards"][board])
                for bound in ("low", "high"):
                    for pair in solo["boards"][board][bound]["pairs"]:
                        self.assertEqual(pair["scope"], "current")
                        self.assertLess(pair["end"]["sample"], 2)

            # Combined prior + current parity with soak_clocks.inspect.
            combined_expected = soak_clocks.inspect(current_dir, "smoke", 3, skew_ms=100, prior=prior_dir)
            combined = inspect(current_dir, "smoke", 3, skew_ms=100, prior=prior_dir)
            self.assertTrue(combined["prior_used"])
            self.assertTrue(combined["prior_final_sample_observed"])
            self.assertTrue(combined["final_sample_observed"])
            self.assertEqual(combined["prior_ordinary_samples"], 2)
            self.assertEqual(combined["current_ordinary_samples"], 2)
            self.assertEqual(combined["ordinary_samples"], 4)
            for board in PROFILES:
                self.assert_model_parity(combined["boards"][board], combined_expected["rate_model"]["boards"][board])
                for bound in ("low", "high"):
                    for pair in combined["boards"][board][bound]["pairs"]:
                        # Final sample (sample index 2) must never enter either prior or current.
                        self.assertLess(pair["start"]["sample"], 2)
                        self.assertLess(pair["end"]["sample"], 2)

            # Verify board-specific constraining scopes.
            self.assertEqual(combined["boards"]["s3"]["low"]["scopes"], ["prior_to_current"])
            self.assertEqual(combined["boards"]["s3"]["high"]["scopes"], ["prior_to_current"])
            self.assertEqual(combined["boards"]["waveshare"]["low"]["scopes"], ["prior"])
            self.assertEqual(combined["boards"]["waveshare"]["high"]["scopes"], ["current"])
            self.assertFalse(combined["boards"]["mp10"]["compatible"])
            self.assertEqual(combined["boards"]["mp10"]["low"]["scopes"], ["prior"])
            self.assertEqual(combined["boards"]["mp10"]["high"]["scopes"], ["current"])
            self.assertTrue(combined["boards"]["mp10"]["by_scope"]["prior"]["compatible"])
            self.assertTrue(combined["boards"]["mp10"]["by_scope"]["current"]["compatible"])
            self.assertEqual(combined["boards"]["p4"]["high"]["scopes"], ["current"])

            # CLI smoke check and privacy checks.
            cmd = [sys.executable, "-B", str(TOOLS / "clock_limits.py"), str(current_dir), "smoke",
                   "--final-delay", "3", "--poll-skew-ms", "100", "--prior", str(prior_dir)]
            output = subprocess.check_output(cmd, text=True)
            self.assertEqual(json.loads(output), combined)
            for hidden in (str(root), "private-fixture", "0" * 64, "2026-", boot_ids["p4"]):
                self.assertNotIn(hidden, output)

            # Missing required --poll-skew-ms fails with exit 2.
            missing_skew = subprocess.run(
                [sys.executable, "-B", str(TOOLS / "clock_limits.py"), str(current_dir), "smoke"],
                capture_output=True, text=True)
            self.assertEqual(missing_skew.returncode, 2)

            # Overlapping prior (current as its own prior) fails with exit 2 and no path leak.
            overlap = subprocess.run(
                [sys.executable, "-B", str(TOOLS / "clock_limits.py"), str(current_dir), "smoke",
                 "--poll-skew-ms", "100", "--prior", str(current_dir)],
                capture_output=True, text=True)
            self.assertEqual(overlap.returncode, 2)
            self.assertFalse(overlap.stdout)
            self.assertNotIn(str(root), overlap.stderr)

            # Invalid delay / skew CLI options fail with exit 2.
            for bad_args in (["--final-delay", "30", "--poll-skew-ms", "100"],
                             ["--poll-skew-ms", "-1"],
                             ["--poll-skew-ms", "10001"]):
                err = subprocess.run(
                    [sys.executable, "-B", str(TOOLS / "clock_limits.py"), str(current_dir), "smoke"] + bad_args,
                    capture_output=True, text=True)
                self.assertEqual(err.returncode, 2)
                self.assertFalse(err.stdout)
                self.assertNotIn(str(root), err.stderr)

            # Changed boot ID in prior must be rejected.
            bad_boot = root / "bad_boot"
            alt_boots = dict(boot_ids, p4="f" * 16)
            write_capture(bad_boot, prior_start, "smoke", prior_times, prior_uptimes,
                          boot_ids=alt_boots, completed=True)
            with self.assertRaises(ValueError):
                inspect(current_dir, "smoke", 3, skew_ms=100, prior=bad_boot)

            # Changed firmware hash in prior must be rejected.
            bad_elf = root / "bad_elf"
            write_capture(bad_elf, prior_start, "smoke", prior_times, prior_uptimes,
                          elf="1" * 64, boot_ids=boot_ids, completed=True)
            with self.assertRaises(ValueError):
                inspect(current_dir, "smoke", 3, skew_ms=100, prior=bad_elf)

            # Discontinuous board clock (>10 s across gap) must be rejected.
            bad_gap = root / "bad_gap"
            shifted = dict(prior_uptimes, p4=[385, 415, 443])
            write_capture(bad_gap, prior_start, "smoke", prior_times, shifted,
                          boot_ids=boot_ids, completed=True)
            with self.assertRaises(ValueError):
                inspect(current_dir, "smoke", 3, skew_ms=100, prior=bad_gap)

            # Mismatched sample_s vs uptime_s must be rejected.
            p4_log = current_dir / "p4.log"
            p4_log.write_text(p4_log.read_text().replace("sample_s=1428", "sample_s=1427"))
            with self.assertRaises(ValueError):
                inspect(current_dir, "smoke", 3, skew_ms=100)

    def test_in_progress_soak_mode_with_prior(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            prior_dir = root / "soak_prior"
            current_dir = root / "soak_current"
            prior_start = datetime(2026, 2, 1, tzinfo=timezone.utc)
            current_start = prior_start + timedelta(seconds=3600)
            sample_times = [4.2, 304.2, 604.2, 904.2]
            prior_uptimes = {
                "s3": [1000, 1300, 1600, 1900],
                "waveshare": [2000, 2300, 2600, 2900],
                "mp10": [3000, 3300, 3600, 3900],
                "p4": [4000, 4300, 4599, 4899],
            }
            current_uptimes = {
                "s3": [4600, 4900, 5200, 5500],
                "waveshare": [5600, 5900, 6200, 6500],
                "mp10": [6600, 6900, 7200, 7500],
                "p4": [7598, 7898, 8197, 8497],
            }
            write_capture(prior_dir, prior_start, "soak", sample_times, prior_uptimes)
            write_capture(current_dir, current_start, "soak", sample_times, current_uptimes)

            expected = soak_clocks.inspect(current_dir, "soak", 3, skew_ms=250, prior=prior_dir)
            result = inspect(current_dir, "soak", 3, skew_ms=250, prior=prior_dir)
            self.assertTrue(result["diagnostic_only"])
            self.assertFalse(result["final_sample_observed"])
            self.assertFalse(result["prior_final_sample_observed"])
            self.assertEqual(result["prior_ordinary_samples"], 4)
            self.assertEqual(result["current_ordinary_samples"], 4)
            self.assertEqual(result["ordinary_samples"], 8)
            for board in PROFILES:
                self.assert_model_parity(result["boards"][board], expected["rate_model"]["boards"][board])
                self.assertIsNone(result["boards"][board]["endpoint"]["final_interval_s"])
            self.assertEqual(result["boards"]["p4"]["low"]["scopes"], ["prior_to_current"])
            self.assertEqual(result["boards"]["p4"]["high"]["scopes"], ["prior_to_current"])
            self.assertEqual(result["boards"]["p4"]["low"]["pairs"][0]["start"]["source"], "prior")
            self.assertEqual(result["boards"]["p4"]["low"]["pairs"][0]["end"]["source"], "current")


if __name__ == "__main__":
    unittest.main()
