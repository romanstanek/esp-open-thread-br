"""Roll up explicit .log/.ping trial pairs by directed gateway change.

Labels are s (S3), w (Waveshare), m (MP10) and p (P4). A steer marker
classifies a staged attempt even if steering was late. Lossless means
every probe returned. Timely also requires every RTT below 1000 ms at
1 Hz. Missing directions have no observations in that mode. These are
historical observations only and cannot authorize a shutdown.

Counter ranges and one-way count histograms use trials with both increments.
Positive request_minus_reply_s means replies advanced first. The bounds
span all adjacent-poll estimates and do not account for console latency.
"""
import argparse
from collections import Counter
from itertools import permutations
import json
from pathlib import Path
import stat

from planned_handoff import analyze


DIRECTIONS = tuple(f"{a}->{b}" for a, b in permutations("swmp", 2))


def counter_summary(trials):
    timings = [t["counter_timing"] for t in trials]
    complete = [t for t in timings if t["order"] != "incomplete"]

    def span(low, high):
        if complete:
            return [min(t[low] for t in complete), max(t[high] for t in complete)]
        return None

    def histogram(key):
        return dict(Counter(str(t[key]) for t in complete))

    return dict(order={order: sum(t["order"] == order for t in timings)
                       for order in ("reply_first", "request_first", "same_poll", "incomplete")},
                pre_event_activity=sum(any(t["before_marker"].values()) for t in timings),
                request_minus_reply_s=span("request_minus_reply_s", "request_minus_reply_s"),
                request_minus_reply_bounds_s=span("request_minus_reply_min_s", "request_minus_reply_max_s"),
                request_minus_gateway_s=span("request_minus_gateway_s", "request_minus_gateway_s"),
                requests_before_reply=histogram("requests_before_reply"),
                replies_before_request=histogram("replies_before_request"))


def totals(trials):
    lost = sum(t["sent"] - t["received"] for t in trials)
    lossless = [t for t in trials if t["received"] == t["sent"]]
    return dict(trials=len(trials), lossless_trials=len(lossless),
                timely_trials=sum(t["late_1hz"] == 0 for t in lossless),
                trials_with_loss=len(trials) - len(lossless),
                sent=sum(t["sent"] for t in trials), received=sum(t["received"] for t in trials),
                lost=lost, late_1hz=sum(t["late_1hz"] for t in trials),
                counter_timing=counter_summary(trials),
                gateway_vs_withdrawal={phase: sum(t["gateway_vs_withdrawal"] == phase for t in trials)
                                       for phase in ("before", "after", "straddles")},
                max_reply_gap_s=max((t["max_reply_gap_s"] for t in trials
                                     if t["max_reply_gap_s"] is not None), default=None))


def matrix(paths):
    seen = set()
    attempts = {"staged": [], "immediate": []}
    for i, log in enumerate(paths, 1):
        if log.suffix != ".log":
            raise ValueError(f"trial {i}: expected a .log file")
        ping = log.with_suffix(".ping")
        try:
            for path in (log, ping):
                info = path.stat()
                identity = (info.st_dev, info.st_ino)
                if not stat.S_ISREG(info.st_mode) or identity in seen:
                    raise ValueError("expected distinct regular files")
                seen.add(identity)
            trial = analyze(log.read_text().splitlines(), ping.read_text())
        except OSError as error:
            raise ValueError(f"trial {i}: cannot read capture pair") from error
        except ValueError as error:
            raise ValueError(f"trial {i}: {error}") from error
        mode = "immediate" if trial["steer_s"] is None else "staged"
        attempts[mode].append(trial)

    report = {}
    for mode, trials in attempts.items():
        pairs = {}
        for direction in DIRECTIONS:
            matching = [t for t in trials if t["direction"] == direction]
            if matching:
                pairs[direction] = totals(matching)
        report[mode] = dict(totals=totals(trials), pairs=pairs,
                            missing=[d for d in DIRECTIONS if d not in pairs])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path)
    try:
        result = matrix(parser.parse_args().logs)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
