"""Summarize forwarding counter distributions in one validated soak capture.

Usage: python3 tools/soak_paths.py soak DIR [--progress] [--btmf] [--build-root DIR]
A run spanning sample_bounds [a,b] covers the b-a adjacent intervals from
sample a through sample b. Counts within a run are per interval. Changes count
adjacent intervals with different distributions, including shifts between two
mixed distributions. Split pairs use different gateways for request and reply.
Bounds assume an isolated workload with one count per direction per probe
within the same interval. Without losses, counts advance in steps of two
from the minimum. For incomplete intervals count only answered requests.
Counters alone cannot identify packet paths or prove delivery.
Exit zero means the diagnostic was produced, never a handoff qualification.
"""
import argparse
import json
from pathlib import Path

from soak_report import GATEWAYS, MODES, report, require


def summarize(counters, samples, *, missing=0):
    """Consume the validated in-memory counter rows from soak_report.report."""
    require(samples >= 2 and all(len(counters[b]) == samples - 1 for b in GATEWAYS),
            "incomplete interval evidence")
    runs = []
    total = dict(min=0, max=0)
    changes = dict(requests=0, replies=0)
    counts = dict(same_gateway_intervals=0, split_intervals=0, mixed_intervals=0)
    for i in range(samples - 1):
        delta = {field: {board: rows[i][j] for board, rows in counters.items()}
                 for j, field in enumerate(changes)}
        a, b = GATEWAYS
        requests, replies = delta["requests"], delta["replies"]
        lost = sum(requests.values()) - sum(replies.values())
        require(0 <= lost <= missing, "inconsistent wired reply deficit")
        missing -= lost
        # Each reply lacking a local request forces a split. At most
        # one opposite-gateway request can be matched to each reply.
        bounds = dict(min=sum(max(0, replies[k] - requests[k]) for k in GATEWAYS),
                      max=min(requests[a], replies[b]) + min(requests[b], replies[a]))
        for key in total:
            total[key] += bounds[key]
        if lost:
            counts["incomplete_intervals"] = counts.get("incomplete_intervals", 0) + 1
        elif any(all(row.values()) for row in delta.values()):
            counts["mixed_intervals"] += 1
        elif delta["requests"] == delta["replies"]:
            counts["same_gateway_intervals"] += 1
        else:
            counts["split_intervals"] += 1
        if runs:
            changed = [field for field in changes if runs[-1][field] != delta[field]]
            if not changed:
                runs[-1]["sample_bounds"][1] = i + 1
                continue
            for field in changed:
                changes[field] += 1
        runs.append(dict(sample_bounds=[i, i + 1], split_pairs_per_interval=bounds, **delta))
    require(missing == 0, "missing wired reply deficit")
    return dict(intervals=samples - 1, **counts, changes=changes, split_pairs_total=total,
                split_pairs_assumption="Only isolated probes contribute one request and at most one reply per interval.",
                runs=runs)


def mesh_by_target(counters, probes, rounds_per_interval):
    """Group mesh probes by the wired traffic handled by their destination."""
    rounds = probes["rounds"]
    require(all(len(counters[b]) * rounds_per_interval == rounds for b in GATEWAYS),
            "incomplete mesh interval coverage")
    missed = set()
    for event in probes.get("mesh_losses", []):
        key = event["round"], event["direction"]
        require(0 <= key[0] < rounds and key[1] in ("m", "p") and key not in missed,
                "invalid mesh loss")
        missed.add(key)
    require(probes["mesh_replies"] + len(missed) == 2 * rounds, "mesh accounting mismatch")
    result = {}
    for direction, target in (("m", "p4"), ("p", "mp10")):
        roles = result[target] = {}
        total = 4 * rounds_per_interval
        for index, (requests, replies, _) in enumerate(counters[target]):
            if requests not in (0, total) or replies not in (0, total):
                role = "mixed"
            elif requests and replies:
                role = "both"
            elif requests:
                role = "requests_only"
            else:
                role = "replies_only" if replies else "neither"
            row = roles.setdefault(role, dict(attempts=0, losses=0))
            row["attempts"] += rounds_per_interval
            start = index * rounds_per_interval
            row["losses"] += sum((i, direction) in missed for i in range(start, start + rounds_per_interval))
    return result


def analyze(directory, root, mode, *, progress=False, btmf=False, diagnose_loss=False,
            closed_loss=False, diagnose_wired=False):
    require(not diagnose_wired or closed_loss, "wired replay needs a completed loss capture")
    deltas = {}
    result = report(directory, root, mode, progress=progress, btmf=btmf, diagnose_loss=diagnose_loss,
                    closed_loss=closed_loss, diagnose_wired=diagnose_wired, path_deltas=deltas)
    extra = {}
    missing = len(result["probes"].get("wired_losses", []))
    if closed_loss:
        require(result["diagnostic_only"] and not result["passed"], "expected failed soak")
        extra = dict(passed=False, health_issues=result["health_issues"], wired_losses=missing)
    else:
        require(not result["health_issues"] and (mode == "smoke" or progress or result["passed"]),
                "invalid run health")
    return dict(diagnostic_only=True, mode=mode, progress=progress, scheduled_interval_s=MODES[mode][1],
                mesh_by_wired_target=mesh_by_target(deltas, result["probes"], MODES[mode][1] // 30),
                mesh_losses=len(result["probes"].get("mesh_losses", [])), **extra,
                **summarize(deltas, result["samples"], missing=missing))


class Parser(argparse.ArgumentParser):
    def error(self, message):
        super().error("check mode, options, build inputs and soak evidence")


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--progress", action="store_true", help="use only completed sample intervals")
    parser.add_argument("--diagnose-loss", action="store_true", help="include corroborated mesh timeouts in progress mode")
    parser.add_argument("--closed-loss", action="store_true", help="diagnose a completed failed soak")
    parser.add_argument("--diagnose-wired", action="store_true", help="include verified wired losses with --closed-loss")
    args = parser.parse_args()
    try:
        result = analyze(args.directory, args.build_root, args.mode, progress=args.progress, btmf=args.btmf,
                         diagnose_loss=args.diagnose_loss, closed_loss=args.closed_loss,
                         diagnose_wired=args.diagnose_wired)
    except (OSError, ValueError, OverflowError, RecursionError):
        parser.error("invalid evidence")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
