"""Inspect completed sample intervals offline. Never qualifies a run.

The collector polls boards serially, then records one UTC completion stamp.
Whole-second uptimes mix oscillator error, polling jitter and quantization.
Do not extrapolate a rate from an isolated one-second step. The slow-clock
budget assumes equal poll latency at both ends and no host clock adjustment.
The final slot is excluded from cadence statistics because it starts late
by design. All measured endpoint margins include it when available.
"""
import argparse
from collections import Counter
import json
from pathlib import Path

from endurance import snapshots
from soak_report import MODES, PROFILES, board_trace, require, timeline


def cadence(samples, uptimes, span, interval, delay):
    require(2 <= len(samples) <= span // interval + 1 and 0 <= delay < 30,
            "invalid sample count or final delay")
    final = len(samples) == span // interval + 1
    ordinary = len(samples) - int(final)
    lags = [round(t - i * interval, 6) for i, t in enumerate(samples[:ordinary])]
    elapsed = samples[-1] - samples[0]
    boards = {}
    for board, ticks in uptimes.items():
        require(len(ticks) == len(samples) and all(b > a for a, b in zip(ticks, ticks[1:])),
                "missing or non-advancing health clock")
        steps = [b - a for a, b in zip(ticks[:ordinary], ticks[1:ordinary])]
        offsets = [round(t - ticks[0] - (sample - samples[0]), 6) for t, sample in zip(ticks, samples)]
        boards[board] = dict(interval_counts_s=dict(sorted(Counter(steps).items())),
                             last_non_nominal_index=next((i for i in reversed(range(1, ordinary))
                                                          if steps[i-1] != interval), None),
                             uptime_minus_utc_s=offsets[-1], min_offset_s=min(offsets), max_offset_s=max(offsets),
                             uptime_margin_s=ticks[-1] - ticks[0] - span)
    return dict(diagnostic_only=True, samples=len(samples), final_sample_observed=final,
                first_lag_s=lags[0], min_lag_s=min(lags), max_lag_s=max(lags),
                utc_margin_s=round(elapsed - span, 6), assumed_final_delay_s=delay,
                slow_clock_budget_ppm=round(1e6 * delay / (span + delay), 3),
                # At this UTC completion time even the lowest allowed
                # board offset meets the span. The <30 s window still applies.
                final_lag_for_full_offset_s=round(lags[0] + 10, 6), boards=boards)


def inspect(directory, mode, delay=3):
    with (directory / "timeline.jsonl").open() as stream:
        _, _, samples, _ = timeline(stream, mode, progress=True, mesh_losses={})
    uptimes = {}
    for board in PROFILES:
        lines = (directory / (board + ".log")).read_text().splitlines()
        board_trace(lines, board, samples)
        uptimes[board] = [sample["t"] for sample in snapshots(lines)]
    return cadence(samples, uptimes, *MODES[mode], delay)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("--final-delay", type=int, default=3, help="assumed final slot delay in seconds")
    args = parser.parse_args()
    try:
        print(json.dumps(inspect(args.directory, args.mode, args.final_delay), indent=2))
    except (OSError, ValueError):
        parser.error("cannot align health logs with complete sample intervals")
