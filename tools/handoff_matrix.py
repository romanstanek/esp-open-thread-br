"""Roll up explicit .log/.ping trial pairs by directed gateway change.

Labels are s (S3), w (Waveshare), m (MP10) and p (P4). A steer marker
classifies a staged attempt even if steering was late. Lossless means
every probe returned. Timely also requires every RTT below 1000 ms at
1 Hz. Missing directions have no observations in that mode. These are
historical observations only and cannot authorize a shutdown.

With --preflight use one stable-address session. Assume the independent
peer is the first board outside each gateway pair in swmp order unless
--peer-map FILE supplies a private JSON object mapping s, w, m and p to
four distinct Thread addresses on one /64. With the map, observed triples
(e.g. s->w@m) and per-peer totals show coverage of both spare boards.
Address consistency alone cannot prove physical board identity.

Counter ranges and one-way count histograms use trials with both increments.
Positive request_minus_reply_s means replies advanced first. The bounds
span all adjacent-poll estimates and do not account for console latency.
switch_timing uses seconds from steering or immediate withdrawal. Each
range spans trials in the same loss group. The one-second comparison
uses the probe period, not the send time of any particular sequence.
"""
import argparse
from collections import Counter
from hashlib import sha256
from ipaddress import IPv6Address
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


def switch_summary(trials):
    """Keep both ends of the uncertainty interval visible across trials."""
    groups = {}
    for name, lost in (("lossless", False), ("with_loss", True)):
        samples = [t for t in trials if bool(t["missing_ranges"]) == lost]
        if not samples:
            continue
        lower = [t["switch_lower_s"] for t in samples]
        upper = [t["switch_upper_s"] for t in samples]
        groups[name] = dict(
            trials=len(samples),
            lower_s=[min(lower), max(lower)], upper_s=[min(upper), max(upper)],
            by_1s=sum(end <= 1 for end in upper),
            after_1s=sum(start > 1 for start in lower),
            uncertain_at_1s=sum(start <= 1 < end for start, end in zip(lower, upper)))
    return groups


def survivor_summary(trials):
    """Sum observed windows only. Missing follow-up polls leave totals unknown."""
    windows = [t["survivor_windows"]["after_switch_and_withdrawal"] for t in trials]
    observed = [w for w in windows if w is not None]
    return dict(observed_trials=len(observed), missing_trials=len(windows) - len(observed),
                **{key: sum(w[key] for w in observed) if observed else None
                   for key in ("intervals", "paired", "requests", "replies", "denied")})


def totals(trials, *, preflight=False):
    lost = sum(t["sent"] - t["received"] for t in trials)
    lossless = [t for t in trials if t["received"] == t["sent"]]
    summary = dict(trials=len(trials), lossless_trials=len(lossless),
                timely_trials=sum(t["late_1hz"] == 0 for t in lossless),
                trials_with_loss=len(trials) - len(lossless),
                sent=sum(t["sent"] for t in trials), received=sum(t["received"] for t in trials),
                lost=lost, late_1hz=sum(t["late_1hz"] for t in trials),
                warned_missing=sum(len(t["warned_missing"]) for t in trials),
                warned_late=sum(len(t["warned_late"]) for t in trials),
                counter_timing=counter_summary(trials),
                after_switch_and_withdrawal=survivor_summary(trials),
                switch_timing=switch_summary(trials),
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


def _peer_roles(path):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError
        return obj

    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
        if not isinstance(data, dict) or set(data) != set("swmp"):
            raise ValueError
        roles = {}
        for role, value in data.items():
            if not isinstance(value, str):
                raise ValueError
            addr = IPv6Address(value)
            first = addr.packed[0]
            if (addr.scope_id is not None or not any(addr.packed[8:]) or
                    not (first & 0xfe == 0xfc or first & 0xe0 == 0x20)):
                raise ValueError
            roles[addr] = role
        if len(roles) != 4 or len({addr.packed[:8] for addr in roles}) != 1:
            raise ValueError
        return roles
    except (OSError, ValueError, RecursionError):
        raise ValueError("invalid or unreadable peer map") from None


def _coverage(trials):
    observed = {}
    missing = []
    for a, b, peer in permutations("swmp", 3):
        direction = f"{a}->{b}"
        key = f"{direction}@{peer}"
        matching = [t for t in trials if t["direction"] == direction and t["peer"] == peer]
        if matching:
            observed[key] = totals(matching, preflight=True)
        else:
            missing.append(key)
    by_peer = {peer: totals([t for t in trials if t["peer"] == peer], preflight=True)
               for peer in "swmp"}
    return dict(observed=observed, missing=missing, by_peer=by_peer)


def matrix(paths, *, preflight=False, peer_map=None):
    if peer_map is not None and not preflight:
        raise ValueError("--peer-map requires --preflight")
    roles = _peer_roles(peer_map) if peer_map is not None else None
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
                if roles is None:
                    role = next(b for b in "swmp" if b not in trial["direction"])
                else:
                    role = roles.get(peer)
                    if role is None or role in trial["direction"]:
                        raise ValueError("expected a mapped peer outside the gateway pair")
                    trial["peer"] = role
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
        if roles is not None:
            report[mode]["peer_coverage"] = _coverage(trials)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preflight", action="store_true",
                        help="require a matching three-reply 1232-byte .large file per trial")
    parser.add_argument("--peer-map", type=Path, metavar="FILE",
                        help="map all four board labels to Thread IPv6 addresses (requires --preflight)")
    parser.add_argument("logs", nargs="+", type=Path)
    args = parser.parse_args()
    try:
        result = matrix(args.logs, preflight=args.preflight, peer_map=args.peer_map)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
