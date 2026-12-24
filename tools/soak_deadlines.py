"""Compare wired RTTs and matched mesh timeout windows in closed intervals."""
import argparse
from collections import defaultdict
from math import lcm
from statistics import median
import json
from pathlib import Path

from soak_report import MODES, require
from soak_routes import diagnostic_pairs


def windows(values):
    # A receipt exactly at the deadline counts in the Nexus scheduler.
    return dict(replies=len(values), max_ms=max(values),
                later_than_ms={str(ms): sum(t > ms for t in values) for ms in (500, 1000, 1500, 2000)})


def paired_windows(pairs):
    summary = windows([ms for pair in pairs for ms in pair])
    counts = {}
    for key, late in summary["later_than_ms"].items():
        limit = int(key)
        labels = ("neither", "first_only", "second_only", "both")
        bins = dict.fromkeys(labels, 0)
        for first, second in pairs:
            index = int(first > limit) + 2 * int(second > limit)
            bins[labels[index]] += 1
        require(bins["first_only"] + bins["second_only"] + 2 * bins["both"] == late,
                "late pair counts disagree")
        counts[key] = bins
    return dict(summary, pairs_later_than_ms=counts)


def compare_wired(observed, controls):
    """Compare each preceding wired request to the same slot in matched rounds."""
    result = {}
    for slot, value in observed.items():
        values = sorted(row[slot] for row in controls)
        result[slot] = dict(rtt_ms=value, controls=None)
        if values:
            result[slot]["controls"] = dict(
                count=len(values), median_ms=median(values),
                p95_ms=values[(95*len(values)-1)//100],
                at_least_as_large=sum(v >= value for v in values))
    return result


def mesh_windows(losses, pairs, rounds, mode, *, fixed_waits=False):
    """Compare elapsed windows without subtracting RTTs from fixed console waits."""
    missing = defaultdict(list)
    for event in losses:
        missing[event["round"]].append(event["direction"])
    # Match both alternating payload order and position after the health poll.
    cycle = lcm(2, MODES[mode][1] // 30)
    controls = defaultdict(list)
    wired = defaultdict(list)
    events = []
    for i, completed in enumerate(rounds):
        a, b = pairs[2*i:2*i+2]
        require(a.index == b.index == i and b.board == "waveshare", "unexpected wired order")
        elapsed = round((completed - max(b.received.values())).total_seconds() * 1000000)
        if fixed_waits:
            # Two sequential 1.3 s console waits, allowing 5 ms total timestamp skew.
            require(elapsed >= 2_595_000, f"round {i} too short for fixed waits")
            if not losses:
                continue
        group = (i % cycle, bool(a.notice), bool(b.notice))
        rtts = {f"{board}_seq{seq}": ms for board, pair in (("s3", a), ("waveshare", b))
                for seq, ms in enumerate(pair.rtts)}
        rtts["peak"] = max(rtts.values())
        if i in missing:
            events.append((group, dict(round=i, lost=missing[i], window_us=elapsed), rtts))
        else:
            controls[group].append(elapsed)
            wired[group].append(rtts)
    result = []
    for group, event, rtts in events:
        values = sorted(controls[group])
        summary = None
        if values:
            center = median(values)
            summary = dict(count=len(values), min_us=values[0], median_us=center,
                           p95_us=values[(95*len(values)-1)//100], max_us=values[-1],
                           at_least_as_large=sum(v >= event["window_us"] for v in values),
                           excess_over_median_us=event["window_us"] - center)
        result.append(dict(event, phase=group[0], s3_notice=group[1], waveshare_notice=group[2],
                           controls=summary, preceding_wired=compare_wired(rtts, wired[group])))
    return result


def analyze(directory, root, mode, *, btmf=False, limit=None, fixed_waits=False):
    result, pairs, rounds = diagnostic_pairs(directory, root, mode, btmf)
    probes = result["probes"]
    if limit is None:
        limit = len(rounds)
    require(0 < limit <= len(rounds), "invalid round limit")
    selected = defaultdict(list)
    for pair in pairs:
        if pair.index < limit:
            selected[f"wired_{pair.board}_{pair.size}"].append(pair.rtts)
    losses = [e for e in probes.get("mesh_losses", []) if e["round"] < limit]
    events = []
    if losses or fixed_waits:
        events = mesh_windows(losses, pairs, rounds[:limit], mode, fixed_waits=fixed_waits)
    return dict(diagnostic_only=True, mesh_timeout_windows=events, rounds=limit, validated_rounds=len(rounds),
                mesh_losses_in_validated_rounds=len(probes.get("mesh_losses", [])),
                wired={k: paired_windows(v) for k, v in sorted(selected.items())})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--fixed-waits", action="store_true",
                        help="require at least 2595 ms for both console waits in every selected round")
    parser.add_argument("--rounds", type=int, help="summarize only the first N validated rounds")
    args = parser.parse_args()
    try:
        summary = analyze(args.directory, args.build_root, args.mode, btmf=args.btmf, limit=args.rounds,
                          fixed_waits=args.fixed_waits)
    except (OSError, ValueError, OverflowError, RecursionError):
        parser.error("check the round limit, console waits, completed samples and build evidence")
    print(json.dumps(summary, indent=2))
