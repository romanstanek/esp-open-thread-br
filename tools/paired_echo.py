"""Replay the short two-peer baseline. Ping clocks cannot establish dates or router identity."""
import argparse
import json
from pathlib import Path
from statistics import median

from handoff_preflight import scan

DAY = 86400 * 1_000_000
SIZES = (8, 1232, 1232, 8, 8, 1232, 1232, 8)


def require(ok):
    if not ok:
        raise ValueError("inconsistent paired baseline")


def review(read):
    """Compare each matched send with the sequential run in the same half."""
    endpoints = {}
    serial = {}
    paired = {}
    origin = None
    previous = -1
    for step, size in enumerate(SIZES):
        order = ("s3", "waveshare") if step < 4 else ("waveshare", "s3")
        trains = {}
        for peer in order:
            log = scan(read(step, peer), size, preflight=size == 1232)
            require(log.pair == endpoints.setdefault(peer, log.pair))
            require(log.sent == len(log.rtts_ms) == 3 and not log.timeouts_us)
            if origin is None:
                origin = log.sends_us[0]
            train = []
            for seq in range(3):
                send = (log.sends_us[seq] - origin) % DAY
                duration = round(log.rtts_ms[seq] * 1000)
                require(0 < duration < 1_000_000 and previous < send < 120_000_000)
                if seq:
                    require(train[-1][1] < send and abs(send - train[-1][0] - 1_000_000) <= 100_000)
                train.append((send, send + duration, duration))
            trains[peer] = train
        a, b = trains.values()
        key = step // 4, size
        if 2 <= step <= 5:
            require(a[0][0] < b[0][0])
            for x, y in zip(a, b):
                require(max(x[0], y[0]) < min(x[1], y[1]))
            paired[key] = trains
        else:
            require(a[-1][1] < b[0][0])
            serial[key] = trains
        previous = max(a[-1][1], b[-1][1])
    (host, first), (other, second) = endpoints.values()
    require(host == other and first != second and first.packed[:8] == second.packed[:8])

    result = {}
    for size in (8, 1232):
        baseline, concurrent, gaps, skews = [], [], [], []
        margins = []
        reversals = 0
        for half in (0, 1):
            key = half, size
            for left, right in zip(*paired[key].values()):
                early, late = sorted((left, right))
                reversals += right[0] < left[0]
                require(early[0] != late[0])
                skews.append(late[0] - early[0])
                margins.append(min(left[1], right[1]) - late[0])
                gaps.append(late[2] - early[2])
            for peer in endpoints:
                baseline.extend(row[2] for row in serial[key][peer])
                concurrent.extend(row[2] for row in paired[key][peer])
        changes = [after - before for after, before in zip(concurrent, baseline)]
        result[size] = dict(sequential_median_us=median(baseline), concurrent_median_us=median(concurrent),
                            sequential_max_us=max(baseline), concurrent_max_us=max(concurrent),
                            matched_increases=sum(delta > 0 for delta in changes),
                            matched_median_change_us=median(changes),
                            paired_sends=len(gaps), inferred_order_reversals=reversals,
                            min_inferred_skew_us=min(skews),
                            max_inferred_skew_us=max(skews),
                            min_inferred_overlap_us=min(margins),
                            inferred_later_slower=sum(gap > 0 for gap in gaps),
                            inferred_later_minus_earlier_us=median(gaps))
    return dict(diagnostic_only=True, payloads=result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(review(lambda step, peer: (args.directory / f"{step}-{peer}.txt").read_text()), indent=2))
    except (ValueError, OSError, OverflowError):
        parser.error("check the 16 baseline logs and their timing")
