"""Compare post-ping intervals around slow replies in validated soak progress."""
import argparse
from collections import defaultdict
from datetime import timedelta
import json
from math import lcm
from pathlib import Path
from statistics import median

from soak_report import MODES, require
from soak_routes import diagnostic_pairs


def intervals(pairs, rounds, mode, mesh_losses):
    cycle = lcm(2, MODES[mode][1] // 30)
    horizon = timedelta(hours=2)
    controls = defaultdict(list)
    events = []
    unavailable = []
    require(len(pairs) == 2 * len(rounds), "incomplete rounds")
    for i, completed in enumerate(rounds):
        a, b = pairs[2*i:2*i+2]
        require(a.index == b.index == i and (a.board, b.board) == ("s3", "waveshare"), "unexpected order")
        # Preserve signed gaps. Inferred send times have timestamp skew.
        gaps = (b.sent[0] - max(a.received.values()) if b.sent else None,
                completed - max(b.received.values()))
        clean = i not in mesh_losses and all(ms is not None and ms < 1000 for ms in a.rtts + b.rtts)
        for pair, gap in zip((a, b), gaps):
            group = pair.board, pair.size, i % cycle
            if gap is None:
                unavailable.append(dict(round=i, board=pair.board))
                continue
            us = gap // timedelta(microseconds=1)
            if clean:
                controls[group].append((completed, us))
            elif None in pair.rtts or max(pair.rtts) >= 1000:
                events.append((pair, group, us))
    rows = []
    for pair, group, gap in events:
        center = rounds[pair.index]
        values = sorted(us for stamp, us in controls[group] if abs(stamp - center) <= horizon)
        summary = None
        if values:
            summary = dict(count=len(values), median_us=median(values), p95_us=values[(95*len(values)-1)//100],
                           at_least_as_large=sum(us >= gap for us in values))
        rows.append(dict(round=pair.index, board=pair.board, payload=pair.size, gap_us=gap,
                         wired_loss=None in pair.rtts, mesh_loss=pair.index in mesh_losses, controls=summary,
                         truncated_before=center - rounds[0] < horizon, truncated_after=rounds[-1] - center < horizon))
    return dict(unavailable_gaps=unavailable, events=rows)


def analyze(directory, root, mode, *, btmf=False, limit=None):
    result, pairs, rounds = diagnostic_pairs(directory, root, mode, btmf, allow_wired_loss=True)
    if limit is None:
        limit = len(rounds)
    require(0 < limit <= len(rounds), "invalid round limit")
    losses = {e["round"] for e in result["probes"].get("mesh_losses", []) if e["round"] < limit}
    return dict(diagnostic_only=True, passed=False, rounds=limit, validated_rounds=len(rounds),
                health_issues=result["health_issues"], mesh_loss_rounds=sorted(losses),
                **intervals(pairs[:2*limit], rounds[:limit], mode, losses))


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
