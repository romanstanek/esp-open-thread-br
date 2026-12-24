"""Compare wired RTTs to failback decision windows in validated, closed intervals."""
import argparse
from collections import defaultdict
import json
from pathlib import Path

from soak_report import MODES, require
from soak_routes import diagnostic_pairs


def windows(values):
    # A receipt exactly at the deadline counts in the Nexus scheduler.
    return dict(replies=len(values), max_ms=max(values),
                later_than_ms={str(ms): sum(t > ms for t in values) for ms in (500, 1000, 1500, 2000)})


def analyze(directory, root, mode, *, btmf=False, limit=None):
    result, pairs, rounds = diagnostic_pairs(directory, root, mode, btmf)
    probes = result["probes"]
    if limit is None:
        limit = len(rounds)
    require(0 < limit <= len(rounds), "invalid round limit")
    selected = defaultdict(list)
    for pair in pairs:
        if pair.index < limit:
            selected[f"wired_{pair.board}_{pair.size}"].extend(pair.rtts)
    return dict(diagnostic_only=True, rounds=limit, validated_rounds=len(rounds),
                mesh_losses_in_validated_rounds=len(probes.get("mesh_losses", [])),
                wired={k: windows(v) for k, v in sorted(selected.items())})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--rounds", type=int, help="summarize only the first N validated rounds")
    args = parser.parse_args()
    try:
        summary = analyze(args.directory, args.build_root, args.mode, btmf=args.btmf, limit=args.rounds)
    except (OSError, ValueError, OverflowError, RecursionError):
        parser.error("check the round limit, completed samples and build evidence")
    print(json.dumps(summary, indent=2))
