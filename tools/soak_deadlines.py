"""Compare wired RTTs and matched mesh timeout windows in closed intervals."""
import argparse
from collections import defaultdict
from datetime import timedelta
from math import lcm
from statistics import median
import json
from pathlib import Path

from soak_report import MODES, require
from soak_routes import SKEW, diagnostic_pairs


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


def compare_rtts(observed, controls):
    """Compare each measured RTT to the same slot in matched rounds."""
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


def wired_context(pairs, mode):
    """Compare every slow pair to same-phase rounds with four subsecond replies."""
    require(len(pairs) % 2 == 0, "incomplete wired round")
    cycle = lcm(2, MODES[mode][1] // 30)
    controls = defaultdict(list)
    events = []
    for j, pair in enumerate(pairs):
        other = pairs[j ^ 1]
        require(pair.index == other.index and pair.board != other.board, "unmatched wired round")
        group = pair.board, pair.size, pair.index % cycle
        values = dict(seq0=pair.rtts[0], seq1=pair.rtts[1], other0=other.rtts[0],
                      other1=other.rtts[1], peak_other=max(other.rtts))
        slow = [seq for seq, ms in enumerate(pair.rtts) if ms >= 1000]
        if not slow:
            if values["peak_other"] < 1000:
                controls[group].append(values)
            continue
        # ping6 reports receipt times. Subtracting the second RTT estimates
        # the send time, so retain the signed distance and a guard band.
        overlap = pair.received[0] - pair.sent[1]
        guard = timedelta(seconds=SKEW)
        state = "yes" if overlap > guard else "no" if overlap < -guard else "uncertain"
        event = dict(round=pair.index, board=pair.board, payload=pair.size, slow_sequences=slow,
                     notice=pair.notice, outstanding=state, overlap_us=overlap // timedelta(microseconds=1),
                     receipt_gap_us=(pair.received[1] - pair.received[0]) // timedelta(microseconds=1),
                     hop_change=pair.hops[0] != pair.hops[1])
        events.append((event, group, values))
    return [dict(event, matched=compare_rtts(values, controls[group])) for event, group, values in events]


def local_mesh(values, controls, rounds, i):
    """Use validated center completion times, preserving the original matched windows."""
    horizon = timedelta(hours=2)
    center = rounds[i]
    before, after = [], []
    for j, row in controls:
        delta = rounds[j] - center
        if abs(delta) <= horizon:
            (before if j < i else after).append(row)

    def side(span, matched):
        return dict(truncated=span < horizon, slots=compare_rtts(values, matched))

    return dict(window_s=int(horizon.total_seconds()),
                before=side(center - rounds[0], before),
                after=side(rounds[-1] - center, after))


def mesh_context(rtts, pairs, mode, rounds):
    """Compare successful mesh probes surrounding a loss, without imputing timeouts."""
    cycle = lcm(2, MODES[mode][1] // 30)
    require(len(pairs) == 2 * len(rtts) and len(rounds) == len(rtts), "inconsistent mesh context length")
    require(all(a < b for a, b in zip(rounds, rounds[1:])), "unordered mesh completion times")
    controls = defaultdict(list)
    events = {}
    for i in range(1, len(rtts) - 1):
        # Match the entire three-round notice pattern. An adjacent loss
        # makes this window unsuitable as either an event or a control.
        if None in rtts[i-1] or None in rtts[i+1]:
            continue
        group = i % cycle, tuple(bool(p.notice) for p in pairs[2*i-2:2*i+4])
        values = {}
        for label, row in zip(("previous", "current", "next"), rtts[i-1:i+2]):
            for direction, value in zip(("mp10_to_p4", "p4_to_mp10"), row):
                if value is not None:
                    values[f"{label}_{direction}"] = value
        values["adjacent_peak"] = max(*rtts[i-1], *rtts[i+1])
        if None in rtts[i]:
            events[i] = group, values
        # A control two rounds away would reuse an event's neighboring RTT.
        elif not any(None in row for row in rtts[max(0, i-2):i+3]):
            controls[group].append((i, values))
    result = {}
    for i, (group, values) in events.items():
        matched = controls[group]
        result[i] = dict(nearby_mesh=compare_rtts(values, [row for _, row in matched]),
                         local_mesh=local_mesh(values, matched, rounds, i))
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
                           controls=summary, preceding_wired=compare_rtts(rtts, wired[group])))
    return result


def analyze(directory, root, mode, *, btmf=False, limit=None, fixed_waits=False):
    rtts = []
    result, pairs, rounds = diagnostic_pairs(directory, root, mode, btmf, mesh_rtts=rtts)
    require(len(rtts) == len(rounds), "inconsistent mesh observation count")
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
    if events:
        context = mesh_context(rtts[:limit], pairs[:2*limit], mode, rounds[:limit])
        for event in events:
            event.update(context.get(event["round"], dict(nearby_mesh=None, local_mesh=None)))
    return dict(diagnostic_only=True, mesh_timeout_windows=events, rounds=limit, validated_rounds=len(rounds),
                wired_slow_pairs=wired_context(pairs[:2*limit], mode),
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
