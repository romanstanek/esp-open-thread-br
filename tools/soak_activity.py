"""Compare IP activity around mesh losses with intact intervals from one capture."""
import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
import json
from pathlib import Path
from statistics import median

from endurance import IP
from soak_report import GATEWAYS, MODES, PROFILES, report, require


def compare(paths, ip, losses, per_sample):
    """Count each failed interval once, regardless of how many probes failed."""
    n = len(paths["mp10"])
    require(per_sample > 0 and all(len(paths[b]) == n for b in GATEWAYS)
            and all(len(ip[b]) == n for b in PROFILES), "incomplete sample coverage")
    require(all(e.get("direction") in ("m", "p") for e in losses), "unknown mesh sender")
    failed = Counter(e["round"] // per_sample for e in losses)
    require(all(0 <= i < n for i in failed), "loss outside sample bounds")

    def group(i):
        # Match starting payload order, including one-round smoke samples.
        return (i * per_sample % 2, *(tuple(paths[b][i]) for b in GATEWAYS))

    controls = defaultdict(list)
    readings = defaultdict(list)
    for i in range(n):
        if i in failed:
            continue
        key = group(i)
        controls[key].append(i)
        for board in PROFILES:
            row = ip[board][i]
            if row is not None:
                for field in IP:
                    readings[key, board, field].append(row[field])
    for values in readings.values():
        values.sort()

    def summary(value, values):
        count = len(values)
        reference = None
        if count:
            reference = dict(count=count, median=median(values), p95=values[(95*count-1)//100],
                             at_least_as_large=count-bisect_left(values, value))
        return dict(value=value, controls=reference)

    def fleet_peaks(index, key):
        # Eight opportunities for a high count per interval. Compare only
        # complete fleets, using the same thresholds for events and controls.
        def complete(i):
            return all(ip[b][i] is not None for b in PROFILES)

        matched = [i for i in controls[key] if complete(i)]
        if not matched or not complete(index):
            return None
        rank = (95*len(matched)-1)//100
        limits = {(b, field): sorted(ip[b][j][field] for j in matched)[rank]
                  for b in PROFILES for field in ("ip_tx_ok", "ip_rx_ok")}

        def above(i):
            return sum(ip[b][i][field] > limit for (b, field), limit in limits.items())

        return summary(above(index), sorted(above(j) for j in matched))

    def reply_counts(index, key, direction):
        # A missing reply can subtract one destination TX and one source RX.
        # Compare simultaneous counters, without reconstructing a missing packet.
        src, dst = ("mp10", "p4") if direction == "m" else ("p4", "mp10")

        def counts(i):
            sender, receiver = ip[dst][i], ip[src][i]
            if sender is None or receiver is None:
                return None
            return sender["ip_tx_ok"], receiver["ip_rx_ok"]

        pair = counts(index)
        if pair is None:
            return None
        matched = Counter(counts(j) for j in controls[key])
        matched.pop(None, None)
        tx, rx = pair
        return dict(sender=dst, receiver=src, tx=tx, rx=rx, controls=sum(matched.values()),
                    same_pair=matched[pair], both_one_higher=matched[tx + 1, rx + 1])

    single = {e["round"] // per_sample: e["direction"] for e in losses
              if failed[e["round"] // per_sample] == 1}
    events = []
    for i in sorted(failed):
        key = group(i)
        boards = {}
        for board in PROFILES:
            row = ip[board][i]
            boards[board] = None if row is None else {
                field: summary(row[field], readings[key, board, field]) for field in IP}
        events.append(dict(sample_bounds=[i, i+1], losses=failed[i], controls=len(controls[key]),
                           boards=boards, fleet_counts_above_p95=fleet_peaks(i, key),
                           reply_counts=reply_counts(i, key, single[i]) if i in single else None))
    return events


def analyze(directory, root, mode, *, btmf=False, limit=None):
    paths, intervals = {}, {}
    result = report(directory, root, mode, progress=True, diagnose_loss=True, btmf=btmf,
                    path_deltas=paths, interval_deltas=intervals)
    require(not result["health_issues"], "invalid health")
    per_sample = MODES[mode][1] // 30
    probes = result["probes"]
    n = result["samples"] - 1
    require(probes["rounds"] == n * per_sample, "partial sample")
    if limit is None:
        limit = n
    require(0 < limit <= n, "invalid interval limit")
    losses = [e for e in probes.get("mesh_losses", []) if e["round"] < limit * per_sample]
    events = compare({b: rows[:limit] for b, rows in paths.items()},
                     {b: rows[:limit] for b, rows in intervals["ip"].items()}, losses, per_sample)
    return dict(diagnostic_only=True, intervals=limit, rounds=limit*per_sample, loss_intervals=events)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--intervals", type=int, help="use the first N closed intervals")
    args = parser.parse_args()
    try:
        result = analyze(args.directory, args.build_root, args.mode, btmf=args.btmf, limit=args.intervals)
    except (OSError, ValueError, OverflowError, RecursionError):
        parser.error("check the interval limit, closed samples and build evidence")
    print(json.dumps(result, indent=2))
