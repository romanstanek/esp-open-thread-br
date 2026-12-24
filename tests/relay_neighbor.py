"""Pair the same relay handoff with and without outbound traffic and isolation."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys

import relay_restore
from relay_steer import check_delivery, require


def trial(build, seed, arm):
    def simulate(binary):
        return subprocess.check_output([build / binary, "--relay-neighbor", arm],
                                       env=dict(os.environ, OT_NEXUS_SEED=str(seed)), text=True, timeout=30)

    stock = simulate("openbr-return-path")
    traced = simulate("openbr-relay-trace")
    lines = stock.splitlines()
    header, = [line for line in lines if line.startswith("relay interval")]
    original, alternate = relay_restore.HEADER.fullmatch(header).groups()
    cut, = [line for line in lines if line.startswith("steering stage=cut ")]
    fields = dict(item.split("=") for item in cut.split()[1:])
    require(fields["low"] in ("1", "15") and fields["local"] == "-1", "leader demotion")
    routers, *_ = check_delivery(stock, traced, original, alternate, fields, equal=False, managed=True)
    source, = [line for line in lines if line.startswith("source ")]
    outbound = [line for line in lines if line.startswith("outbound ")]
    require(outbound == [f"outbound probe={i} reply={100+i if arm == 'healthy' and i <= 4 else 0}"
                         for i in range(1, 11)], "outbound echo receipt")

    recovery, = re.findall(r"^recovered delay=(\d+) retried=([01]) medium=(\d+)$", stock, re.M)
    delay, retry, medium = map(int, recovery)
    require(0 < medium <= delay, "invalid medium observation")
    samples = [tuple(map(int, row)) for row in re.findall(
        r"^neighbor ms=(\d+) adjacent=([01]) ready=([01]) expires=(\d+)$", stock, re.M)]
    require([row[0] for row in samples] == list(range(500, 10000 + delay + 30001, 500)), "poll cadence")
    running = True
    transition = None
    losses, stops = [], []
    for ms, adjacent, ready, expires in samples:
        if not adjacent:
            losses.append(ms)
        if adjacent == running:
            transition = None
        elif transition is None:
            transition = ms
        elif ms - transition >= (1500 if running else 3000):
            running = not running
            transition = None
        require(ready == running, "neighbor debounce or requalification")
        if not ready:
            stops.append(ms)
        if ms >= 10000 + delay:
            require(adjacent and ready, "unstable recovery")
    require(bool(losses) == (arm == "active"), "unexpected adjacency history")
    require(bool(stops) == (medium < delay), "early medium and manager restart disagree")
    if arm != "quiet":
        require(not retry, "unexpected registration retry")
    return (routers, source, cut), (delay, retry, bool(stops), samples[19][3], delay - medium)


def paired(build, seed):
    try:
        runs = {arm: trial(build, seed, arm) for arm in ("quiet", "active", "healthy")}
        require(len({identity for identity, _ in runs.values()}) == 1, "unpaired handoffs")
        return {arm: result for arm, (_, result) in runs.items()}
    except Exception as error:
        raise ValueError(f"relay neighbor seed {seed}: {error}") from error


if __name__ == "__main__":
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(pool.map(lambda seed: paired(Path(sys.argv[1]), seed), range(1, 101)))
    for arm in runs[0]:
        delays, retries, stops, expires, gaps = zip(*(run[arm] for run in runs))
        print(f"{arm} recovery_ms={min(delays)}..{max(delays)} retries={sum(retries)} "
              f"stops={sum(stops)} direct_expiries={sum(expires)} "
              f"early_medium={sum(bool(g) for g in gaps)} max_gap_ms={max(gaps)}")
    require(0 < sum(run["active"][2] for run in runs) < len(runs), "both debounce outcomes required")
    require(any(run["quiet"][1] for run in runs), "no retry control")
    print("PASS  relay recovery with paired outbound traffic and neighbor qualification across 100 Nexus seeds")
