"""Compare adjacent wired peaks and paired mesh RTTs against clean five-round windows."""
import argparse
from collections import defaultdict
from datetime import timedelta
import json
from math import lcm
from pathlib import Path

from soak_deadlines import compare_rtts
from soak_report import MODES, require
from soak_routes import diagnostic_pairs


# Same board throughout. Payload alternates every round, nominally 30 seconds.
NEIGHBORS = {"previous_same": -2, "previous_other": -1, "next_other": 1, "next_same": 2}
HORIZON = timedelta(hours=2)


def clean_centers(pairs, rounds, mesh_losses):
    require(len(pairs) == 2 * len(rounds), "incomplete rounds")
    clean = []
    for i in range(len(rounds)):
        a, b = pairs[2*i:2*i+2]
        require(a.index == b.index == i and (a.board, b.board) == ("s3", "waveshare")
                and (a.size, b.size) == ((8, 1232) if i % 2 else (1232, 8)), "unexpected wired round")
        clean.append(i not in mesh_losses and all(ms is not None and ms < 1000 for ms in a.rtts + b.rtts))
    return {i for i in range(2, len(rounds)-2) if all(clean[i-2:i+3])}


def neighbors(pairs, rounds, mode, mesh_losses):
    cycle = lcm(2, MODES[mode][1] // 30)
    centers = clean_centers(pairs, rounds, mesh_losses)

    controls = defaultdict(list)
    events = []
    for j, pair in enumerate(pairs):
        i = pair.index
        slow = [seq for seq, ms in enumerate(pair.rtts) if ms is not None and ms >= 1000]
        lost = None in pair.rtts
        control = i in centers
        if not (control or slow or lost):
            continue
        group = pair.board, pair.size, i % cycle
        values, unavailable = {}, {}
        for name, offset in NEIGHBORS.items():
            if not 0 <= i+offset < len(rounds):
                unavailable[name] = "outside_prefix"
                continue
            adjacent = pairs[j + 2*offset]
            if None in adjacent.rtts:
                unavailable[name] = "incomplete_pair"
                continue
            values[name] = max(adjacent.rtts)
        if control:
            controls[group].append((i, values, pair.rtts))
            continue
        # Only compare a companion if the other slot alone was lost or late.
        companion = next((k for k, ms in enumerate(pair.rtts) if ms is not None and ms < 1000), None)
        if companion is not None:
            values["companion"] = pair.rtts[companion]
        else:
            unavailable["companion"] = "both_affected"
        events.append((pair, group, values, dict(round=i, board=pair.board, payload=pair.size,
                       wired_loss=lost, slow_sequences=slow, companion_seq=companion,
                       mesh_loss=i in mesh_losses, unavailable=unavailable)))

    rows = []
    for pair, group, values, event in events:
        center = rounds[pair.index]
        matched = []
        for k, peaks, rtts in controls[group]:
            if abs(rounds[k] - center) <= HORIZON:
                seq = event["companion_seq"]
                matched.append(peaks if seq is None else dict(peaks, companion=rtts[seq]))
        rows.append(dict(event, matched=compare_rtts(values, matched),
                         truncated_before=center - rounds[0] < HORIZON,
                         truncated_after=rounds[-1] - center < HORIZON))
    return rows


def mesh_neighbors(pairs, rounds, mode, rtts):
    """Both RTTs are round trips, in MP10 then P4 initiation order."""
    require(len(rtts) == len(rounds), "incomplete mesh history")
    cycle = lcm(2, MODES[mode][1] // 30)
    losses = {i for i, row in enumerate(rtts) if None in row}
    centers = clean_centers(pairs, rounds, losses)

    def metrics(row):
        return dict(difference=row[0] - row[1], minimum=min(row))

    rows = []
    for i in sorted(losses):
        # Never reuse observations from the event window as controls.
        controls = [k for k in centers if (k-i) % cycle == 0 and abs(k-i) > 4
                    and abs(rounds[k] - rounds[i]) <= HORIZON]
        matched, unavailable = {}, {}
        for name, offset in NEIGHBORS.items():
            j = i + offset
            if not 0 <= j < len(rounds):
                unavailable[name] = "outside_prefix"
            elif None in rtts[j]:
                unavailable[name] = "incomplete_pair"
            else:
                result = compare_rtts(metrics(rtts[j]), [metrics(rtts[k+offset]) for k in controls])
                matched[name] = dict(mp10_ms=rtts[j][0], p4_ms=rtts[j][1],
                                     difference_ms=result["difference"]["rtt_ms"],
                                     minimum_ms=result["minimum"]["rtt_ms"],
                                     difference_controls=result["difference"]["controls"],
                                     minimum_controls=result["minimum"]["controls"])
        rows.append(dict(round=i, mp10_ms=rtts[i][0], p4_ms=rtts[i][1],
                         matched=matched, unavailable=unavailable,
                         truncated_before=rounds[i] - rounds[0] < HORIZON,
                         truncated_after=rounds[-1] - rounds[i] < HORIZON))
    return rows


def mesh_runs(rtts):
    """Group timeouts and late replies by initiator and wired payload order."""
    runs = []
    for slot, board in enumerate(("mp10", "p4")):
        for parity in range(2):
            run = None
            for i in range(parity, len(rtts), 2):
                ms = rtts[i][slot]
                if ms is not None and ms < 1000:
                    run = None
                    continue
                if run is None:
                    run = dict(initiator=board, first_round=i, s3_payload=8 if parity else 1232,
                               rtts_ms=[], opposite_initiator_ms=[], intervening_ms=[])
                    runs.append(run)
                else:
                    run["intervening_ms"].append(rtts[i-1][slot])
                run["rtts_ms"].append(ms)
                run["opposite_initiator_ms"].append(rtts[i][1-slot])
    return sorted(runs, key=lambda row: row["first_round"])


def analyze(directory, root, mode, *, btmf=False, limit=None):
    rtts = []
    result, pairs, rounds = diagnostic_pairs(directory, root, mode, btmf, allow_wired_loss=True, mesh_rtts=rtts)
    if limit is None:
        limit = len(rounds)
    require(0 < limit <= len(rounds), "invalid round limit")
    losses = {e["round"] for e in result["probes"].get("mesh_losses", []) if e["round"] < limit}
    require(len(rtts) == len(rounds) and losses == {i for i, row in enumerate(rtts[:limit]) if None in row},
            "inconsistent mesh history")
    return dict(diagnostic_only=True, passed=False, rounds=limit, validated_rounds=len(rounds),
                health_issues=result["health_issues"], mesh_loss_rounds=sorted(losses),
                window_s=int(HORIZON.total_seconds()), offsets_rounds=NEIGHBORS,
                mesh_runs=mesh_runs(rtts[:limit]),
                mesh_events=mesh_neighbors(pairs[:2*limit], rounds[:limit], mode, rtts[:limit]),
                events=neighbors(pairs[:2*limit], rounds[:limit], mode, losses))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--rounds", type=int)
    args = parser.parse_args()
    try:
        summary = analyze(args.directory, args.build_root, args.mode, btmf=args.btmf, limit=args.rounds)
    except (OSError, ValueError, OverflowError, RecursionError):
        parser.error("check the round limit, completed samples and build evidence")
    print(json.dumps(summary, indent=2))
