"""Explain which ordinary sample pairs constrain soak_clocks.py rate bounds.

Read-only offline diagnostic. Never qualifies a run or changes soak_clocks.py
thresholds, sample validation, or rate-model assumptions. Labels each endpoint
and pair by prior vs current capture and excludes any final delayed sample,
matching tools/soak_clocks.py.
"""
import argparse
import json
from pathlib import Path

from soak_clocks import MODES, cadence, observations, rate_bounds, require

SCOPES = ("prior", "prior_to_current", "current")


def _rate_ppm(num, den):
    return round((num * 1000000 / den - 1) * 1e6, 3)


def _sample_label(index, first, point):
    source = "prior" if index < first else "current"
    sample = index if index < first else index - first
    return dict(source=source, sample=sample, index=index,
                relative_s=round(point[0] / 1000000, 6), uptime_s=point[1])


def _pair_detail(i, j, points, first, skew):
    a, x = points[i]
    b, y = points[j]
    elapsed, delta = b - a, y - x
    scope = "prior" if j < first else ("prior_to_current" if i < first else "current")
    return dict(scope=scope,
                start=_sample_label(i, first, points[i]),
                end=_sample_label(j, first, points[j]),
                elapsed_s=round(elapsed / 1000000, 6),
                uptime_delta_s=delta,
                offset_delta_s=round(delta - elapsed / 1000000, 6),
                low_rate_ppm=_rate_ppm(delta - 1, elapsed + skew),
                high_rate_ppm=_rate_ppm(delta + 1, elapsed - skew))


def _scan_pairs(points, first_range, second_start, second_stop, skew):
    count = 0
    low, lo_us, low_pairs = 0, 1, []
    high, hi_us, high_pairs = 1, 0, []
    for i in first_range:
        a, x = points[i]
        start = i + 1 if second_start is None else second_start
        for j in range(start, second_stop):
            b, y = points[j]
            elapsed, delta = b - a, y - x
            count += 1
            lo_num, lo_den = delta - 1, elapsed + skew
            lhs, rhs = lo_num * lo_us, low * lo_den
            if lhs > rhs:
                low, lo_us, low_pairs = lo_num, lo_den, [(i, j)]
            elif lhs == rhs:
                low_pairs.append((i, j))
            hi_num, hi_den = delta + 1, elapsed - skew
            lhs, rhs = hi_num * hi_us, high * hi_den
            if lhs < rhs:
                high, hi_us, high_pairs = hi_num, hi_den, [(i, j)]
            elif lhs == rhs:
                high_pairs.append((i, j))
    return count, low, lo_us, low_pairs, high, hi_us, high_pairs


def rate_limits(times, ticks, skew_ms, span, delay, *, first=0, interval=None):
    """Identify the exact sample pairs constraining soak_clocks.rate_bounds."""
    require(type(skew_ms) is int and type(first) is int, "invalid clock model")
    require(len(times) == len(ticks) >= 2 and 0 <= first < len(times), "invalid clock model")
    model = rate_bounds(times, ticks, skew_ms, span, delay, first=first, interval=interval)
    points = [(round(t * 1000000), tick) for t, tick in zip(times, ticks)]
    skew = skew_ms * 1000
    n = len(points)
    scoped = {}
    if first >= 2:
        scoped["prior"] = _scan_pairs(points, range(first), None, first, skew)
    if first >= 1:
        scoped["prior_to_current"] = _scan_pairs(points, range(first), first, n, skew)
    if n - first >= 2:
        scoped["current"] = _scan_pairs(points, range(first, n), None, n, skew)

    low, lo_us, low_pairs = 0, 1, []
    high, hi_us, high_pairs = 1, 0, []
    for _, s_low, s_lo_us, s_low_pairs, s_high, s_hi_us, s_high_pairs in scoped.values():
        lhs, rhs = s_low * lo_us, low * s_lo_us
        if lhs > rhs:
            low, lo_us, low_pairs = s_low, s_lo_us, list(s_low_pairs)
        elif lhs == rhs:
            low_pairs.extend(s_low_pairs)
        lhs, rhs = s_high * hi_us, high * s_hi_us
        if lhs < rhs:
            high, hi_us, high_pairs = s_high, s_hi_us, list(s_high_pairs)
        elif lhs == rhs:
            high_pairs.extend(s_high_pairs)

    low_pairs.sort()
    high_pairs.sort()
    # Match soak_clocks.rate_bounds exact first winning fraction for rounding parity.
    i0, j0 = low_pairs[0]
    lo_delta = points[j0][1] - points[i0][1]
    low, lo_us = (0, 1) if lo_delta == 1 else (lo_delta - 1, points[j0][0] - points[i0][0] + skew)
    i1, j1 = high_pairs[0]
    high, hi_us = points[j1][1] - points[i1][1] + 1, points[j1][0] - points[i1][0] - skew

    compatible = low * hi_us < high * lo_us
    require(compatible == model["compatible"], "rate model compatibility mismatch")
    low_ppm, high_ppm = _rate_ppm(low, lo_us), _rate_ppm(high, hi_us)
    if compatible:
        require([low_ppm, high_ppm] == model["rate_ppm"], "rate bound mismatch")

    def bound_summary(ppm, pairs):
        details = [_pair_detail(i, j, points, first, skew) for i, j in pairs]
        present = {item["scope"] for item in details}
        return dict(rate_ppm=ppm,
                    scopes=[scope for scope in SCOPES if scope in present],
                    tied_pairs=len(details),
                    pairs=details)

    by_scope = {}
    for scope in SCOPES:
        if scope not in scoped:
            continue
        count, s_low, s_lo_us, _, s_high, s_hi_us, _ = scoped[scope]
        by_scope[scope] = dict(pair_count=count,
                               compatible=s_low * s_hi_us < s_high * s_lo_us,
                               low_rate_ppm=_rate_ppm(s_low, s_lo_us),
                               high_rate_ppm=_rate_ppm(s_high, s_hi_us),
                               constrains_low=s_low * lo_us == low * s_lo_us,
                               constrains_high=s_high * hi_us == high * s_hi_us)

    return dict(model,
                low=bound_summary(low_ppm, low_pairs),
                high=bound_summary(high_ppm, high_pairs),
                by_scope=by_scope)


def inspect(directory, mode, delay=3, *, skew_ms, prior=None):
    require(mode in MODES, "unknown mode")
    require(type(delay) is int and type(skew_ms) is int, "invalid clock model")
    start, samples, uptimes, identities = observations(Path(directory), mode)
    span, interval = MODES[mode]
    summary = cadence(samples, uptimes, span, interval, delay)
    ordinary = len(samples) - int(summary["final_sample_observed"])
    times = samples[:ordinary]
    clocks = {board: ticks[:ordinary] for board, ticks in uptimes.items()}
    count = 0
    prior_final = None
    if prior is not None:
        earlier, previous, old, devices = observations(Path(prior), mode)
        require(devices == identities and previous[-1] < (start - earlier).total_seconds(),
                "different or overlapping clock sources")
        prior_final = len(previous) == span // interval + 1
        count = min(len(previous), span // interval)
        offset = (earlier - start).total_seconds()
        times = [t + offset for t in previous[:count]] + times
        for board in clocks:
            require(abs(clocks[board][0] - old[board][-1] - (samples[0] - offset - previous[-1])) <= 10,
                    "discontinuous board clock")
            clocks[board] = old[board][:count] + clocks[board]
    boards = {board: rate_limits(times, ticks, skew_ms, span, delay, first=count, interval=interval)
              for board, ticks in clocks.items()}
    return dict(diagnostic_only=True, mode=mode, assumed_final_delay_s=delay,
                assumed_poll_skew_ms=skew_ms, final_sample_observed=summary["final_sample_observed"],
                prior_used=prior is not None, prior_final_sample_observed=prior_final,
                prior_ordinary_samples=count, current_ordinary_samples=ordinary,
                ordinary_samples=len(times), boards=boards)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("directory", type=Path)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("--final-delay", type=int, default=3, help="assumed final slot delay in seconds")
    parser.add_argument("--poll-skew-ms", type=int, required=True,
                        help="model a bound on poll-to-stamp delay variation")
    parser.add_argument("--prior", type=Path,
                        help="earlier same-mode capture on the same boots for rate modeling only")
    args = parser.parse_args()
    try:
        result = inspect(args.directory, args.mode, args.final_delay,
                         skew_ms=args.poll_skew_ms, prior=args.prior)
    except (OSError, UnicodeError, OverflowError, ValueError):
        parser.error("cannot align health logs with complete sample intervals")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
