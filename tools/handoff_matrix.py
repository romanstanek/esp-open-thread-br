"""Roll up explicit .log/.ping trial pairs by directed gateway change.

Labels are s (S3), w (Waveshare), m (MP10) and p (P4). A steer marker
classifies a staged attempt even if steering was late. Lossless means
every probe returned. Timely also requires every RTT below 1000 ms at
1 Hz. Missing directions have no observations in that mode. These are
historical observations only and cannot authorize a shutdown.

With --preflight use one stable-address session. Assume the independent
peer is the first board outside each gateway pair in swmp order. Address
consistency alone cannot prove which physical board owned the address.

Counter ranges and one-way count histograms use trials with both increments.
Positive request_minus_reply_s means replies advanced first. The bounds
span all adjacent-poll estimates and do not account for console latency.
"""
import argparse
from collections import Counter
from hashlib import sha256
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


def loss_by_switch(trials):
    """Group by zero-based poll index. Polls are not packet timestamps."""
    groups = {}
    for trial in trials:
        key = str(trial["first_new_poll_index"])
        group = groups.setdefault(key, dict(trials=0, trials_with_loss=0, missing_sequences=Counter()))
        group["trials"] += 1
        group["trials_with_loss"] += bool(trial["missing_ranges"])
        for start, end in trial["missing_ranges"]:
            group["missing_sequences"].update(str(i) for i in range(start, end + 1))
    return groups


def totals(trials, *, preflight=False):
    lost = sum(t["sent"] - t["received"] for t in trials)
    lossless = [t for t in trials if t["received"] == t["sent"]]
    summary = dict(trials=len(trials), lossless_trials=len(lossless),
                timely_trials=sum(t["late_1hz"] == 0 for t in lossless),
                trials_with_loss=len(trials) - len(lossless),
                sent=sum(t["sent"] for t in trials), received=sum(t["received"] for t in trials),
                lost=lost, late_1hz=sum(t["late_1hz"] for t in trials),
                counter_timing=counter_summary(trials),
                loss_by_first_new_poll=loss_by_switch(trials),
                gateway_vs_withdrawal={phase: sum(t["gateway_vs_withdrawal"] == phase for t in trials)
                                       for phase in ("before", "after", "straddles")},
                max_reply_gap_s=max((t["max_reply_gap_s"] for t in trials
                                     if t["max_reply_gap_s"] is not None), default=None))
    if preflight:
        checks = [t["preflight"] for t in trials]
        summary["preflight_1232"] = dict(
            replies=3 * len(checks),
            late_1hz=sum(c["late_1hz"] for c in checks),
            min_ms=min((c["min_ms"] for c in checks), default=None),
            max_ms=max((c["max_ms"] for c in checks), default=None))
    return summary


def matrix(paths, *, preflight=False):
    seen = set()
    fingerprints = set()
    endpoints_by_role = {}
    attempts = {"staged": [], "immediate": []}
    for i, log in enumerate(paths, 1):
        if log.suffix != ".log":
            raise ValueError(f"trial {i}: expected a .log file")
        ping = log.with_suffix(".ping")
        large = log.with_suffix(".large")
        try:
            for path in ((log, ping, large) if preflight else (log, ping)):
                info = path.stat()
                identity = (info.st_dev, info.st_ino)
                if not stat.S_ISREG(info.st_mode) or identity in seen:
                    raise ValueError("expected distinct regular files")
                seen.add(identity)
            small = ping.read_text()
            trial = analyze(log.read_text().splitlines(), small)
            if preflight:
                from handoff_preflight import endpoints, verify
                full = large.read_text()
                trial["preflight"] = verify(full, small)
                host, peer = endpoints(full)
                role = next(b for b in "swmp" if b not in trial["direction"])
                for name, address in (("host", host), (role, peer)):
                    if endpoints_by_role.setdefault(name, address) != address:
                        raise ValueError("endpoint changed during rotation")
                if len(set(endpoints_by_role.values())) != len(endpoints_by_role):
                    raise ValueError("shared address across rotation roles")
                for capture in (full, small):
                    fingerprint = sha256(" ".join(capture.split()).encode()).digest()
                    if fingerprint in fingerprints:
                        raise ValueError("reused ping capture")
                    fingerprints.add(fingerprint)
        except (OSError, UnicodeError) as error:
            raise ValueError(f"trial {i}: cannot read trial files") from error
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
                pairs[direction] = totals(matching, preflight=preflight)
        report[mode] = dict(totals=totals(trials, preflight=preflight), pairs=pairs,
                            missing=[d for d in DIRECTIONS if d not in pairs])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preflight", action="store_true",
                        help="require a matching three-reply 1232-byte .large file per trial")
    parser.add_argument("logs", nargs="+", type=Path)
    args = parser.parse_args()
    try:
        result = matrix(args.logs, preflight=args.preflight)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
