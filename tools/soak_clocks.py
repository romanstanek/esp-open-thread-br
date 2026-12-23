"""Inspect completed sample intervals offline. Never qualifies a run.

The collector polls boards serially, then records one UTC completion stamp.
Whole-second uptimes mix oscillator error, polling jitter and quantization.
Do not extrapolate a rate from an isolated one-second step. The slow-clock
budget assumes equal poll latency at both ends and no host clock adjustment.
The final slot is excluded from cadence statistics because it starts late
by design. All measured endpoint margins include it when available.

The endpoint model assumes the final UTC lag equals the first lag plus
the requested delay. It remains a hypothetical projection even when
the final reading is available. The separate seven-day projection uses
an unknown starting phase and no padding. Both extend the fitted rate
and poll skew assumptions. Fit labels describe how many modeled integer
values satisfy just the named timing constraints, never a run outcome.
"""
import argparse
from collections import Counter
from fractions import Fraction
import json
from itertools import combinations
from math import ceil, floor
from pathlib import Path
import re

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


def fit(bounds, lower, upper):
    if bounds[1] < lower or bounds[0] > upper or lower > upper:
        return "none"
    return "all" if lower <= bounds[0] and bounds[1] <= upper else "some"


def endpoint(points, first, skew, low, high, span, interval, delay):
    """Project the current run's integer margin. Times and rate denominators use microseconds."""
    start, initial = points[first]
    lag = start + delay * 1000000
    end = lag + span * 1000000
    require(end - points[-1][0] > skew, "endpoint must follow ordinary samples")
    # Each observed tick x permits a future tick strictly between
    # x - 1 + rate * (elapsed - skew) and x + 1 + rate * (elapsed + skew).
    # All lines increase with rate. The joint feasible region is convex,
    # so projecting its two open boundaries gives every possible integer.
    target = initial + span
    least = max(x - target + floor(low * (end - t - skew)) for t, x in points)
    most = min(x - target + ceil(high * (end - t + skew)) for t, x in points)
    margins = [least, most]
    # Full board duration, and at most ten seconds from elapsed UTC.
    lower, upper = max(0, delay - 10), delay + 10
    gap = None
    if len(points) - first == span // interval:
        base = target - points[-1][1]
        gap = [base + least, base + most]
        lower, upper = max(lower, 1 - base), min(upper, interval + 30 - base)
    slot_open = 0 <= lag < 30000000
    match = fit(margins, lower, upper) if slot_open else "none"
    allowed = None if match == "none" else [max(least, lower), min(most, upper)]
    return dict(assumed_final_lag_s=lag / 1000000, slot_open=slot_open,
                uptime_margin_s=margins, allowed_margin_s=allowed, final_interval_s=gap, timing_fit=match)


def seven_day(skew, low, high):
    """Offset only, for a new seven-day window with arbitrary initial clock phase."""
    span = MODES["endurance"][0]
    elapsed = span * 1000000
    offsets = [floor(low * (elapsed - skew)) - span, ceil(high * (elapsed + skew)) - span]
    return dict(utc_span_s=span, uptime_minus_utc_s=offsets, offset_fit=fit(offsets, -10, 10))


def rate_bounds(times, ticks, skew_ms, span, delay, *, first=0, interval=None):
    """Bound a constant board rate given whole seconds and uncertain UTC poll offsets.

    The delay from the device read to the UTC completion stamp can differ by
    at most skew_ms between any two samples. Intersect the open bounds from
    each pair using integer microseconds, including one second of truncation.
    """
    require(len(times) == len(ticks) >= 2 and 0 <= skew_ms <= 10000, "invalid clock model")
    points = [(round(t * 1000000), tick) for t, tick in zip(times, ticks)]
    skew = skew_ms * 1000
    low, lo_us = 0, 1
    high, hi_us = 1, 0
    for (a, x), (b, y) in combinations(points, 2):
        elapsed, delta = b - a, y - x
        require(elapsed > skew and delta > 0, "overlapping or non-advancing samples")
        if (delta - 1) * lo_us > low * (elapsed + skew):
            low, lo_us = delta - 1, elapsed + skew
        if (delta + 1) * hi_us < high * (elapsed - skew):
            high, hi_us = delta + 1, elapsed - skew
    if low * hi_us >= high * lo_us:
        return dict(compatible=False)
    rates = (low * 1000000 / lo_us, high * 1000000 / hi_us)
    result = dict(compatible=True, rate_ppm=[round((r - 1) * 1e6, 3) for r in rates],
                  modeled_margin_s=[round(r * (span + delay) - span, 3) for r in rates])
    if interval is not None:
        lower, upper = Fraction(low, lo_us), Fraction(high, hi_us)
        result["endpoint"] = endpoint(points, first, skew, lower, upper, span, interval, delay)
        result["seven_day"] = seven_day(skew, lower, upper)
    return result


def observations(directory, mode):
    with (directory / "timeline.jsonl").open() as stream:
        start, _, samples, _ = timeline(stream, mode, progress=True, mesh_losses={})
    uptimes, identities = {}, {}
    for board in PROFILES:
        lines = (directory / (board + ".log")).read_text().splitlines()
        identity, _ = board_trace(lines, board, samples)
        health = list(snapshots(lines))
        uptimes[board] = [sample["t"] for sample in health]
        images = {line for line in lines if line.startswith("app_elf_sha256=")}
        codes = {sample["code"] for sample in health}
        require(len(images) == len(codes) == 1 and re.fullmatch("app_elf_sha256=[a-f0-9]{64}", next(iter(images))),
                "mixed or invalid clock sources")
        ids = [line for line in lines if "uart_boot_id" in line]
        if ids:
            require(len(ids) == 2 * len(samples) and len(set(ids)) == 1 and
                    re.fullmatch("uart_boot_id=[0-9a-f]{16}", ids[0]), "discontinuous UART boot")
        identities[board] = (identity, images, codes, ids[:1])
    return start, samples, uptimes, identities


def inspect(directory, mode, delay=3, *, skew_ms=None, prior=None):
    start, samples, uptimes, identities = observations(directory, mode)
    span, interval = MODES[mode]
    report = cadence(samples, uptimes, span, interval, delay)
    if skew_ms is None:
        require(prior is None, "specify poll skew when using a prior capture")
        return report
    # Calibration only. Never combine health or traffic totals across runs.
    times = samples[:len(samples) - int(report["final_sample_observed"])]
    clocks = {board: ticks[:len(times)] for board, ticks in uptimes.items()}
    count = 0
    if prior is not None:
        earlier, previous, old, devices = observations(prior, mode)
        require(devices == identities and previous[-1] < (start - earlier).total_seconds(),
                "different or overlapping clock sources")
        count = min(len(previous), span // interval)
        offset = (earlier - start).total_seconds()
        times = [t + offset for t in previous[:count]] + times
        for board in clocks:
            require(abs(clocks[board][0] - old[board][-1] - (samples[0] - offset - previous[-1])) <= 10,
                    "discontinuous board clock")
            clocks[board] = old[board][:count] + clocks[board]
    report["rate_model"] = dict(assumed_poll_skew_ms=skew_ms, ordinary_samples=len(times),
                                prior_used=prior is not None,
                                boards={b: rate_bounds(times, t, skew_ms, span, delay, first=count, interval=interval)
                                        for b, t in clocks.items()})
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("--final-delay", type=int, default=3, help="assumed final slot delay in seconds")
    parser.add_argument("--poll-skew-ms", type=int, help="model a bound on poll-to-stamp delay variation")
    parser.add_argument("--prior", type=Path, help="earlier same-mode capture on the same boots for rate modeling only")
    args = parser.parse_args()
    try:
        print(json.dumps(inspect(args.directory, args.mode, args.final_delay,
                                 skew_ms=args.poll_skew_ms, prior=args.prior), indent=2))
    except (OSError, ValueError):
        parser.error("cannot align health logs with complete sample intervals")
