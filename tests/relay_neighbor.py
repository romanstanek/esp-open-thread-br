"""Pair the same relay handoff with and without outbound traffic and isolation."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys

import relay_restore
from relay_steer import check_delivery, require


def discovery_time(stock, samples, stops, medium, delay):
    observations = re.findall(r"^discovery ms=(\d+) finished=([01]) link=(\w+) omr=(\w+)$", stock, re.M)
    require([int(row[0]) for row in observations] == [row[0] for row in samples], "discovery cadence")
    # On stopped managers the previous discovery flag can still be set.
    restart = stops[-1] + 500 if stops else None
    completed = None
    for stamp, finished, link, omr in observations:
        ms = int(stamp)
        if ms in stops:
            require(link == "empty", "on-link prefix retained on stop")
            continue
        if restart is not None and ms >= restart and finished == "1" and completed is None:
            completed = ms
        pending = restart is not None and restart <= ms and completed is None
        require(omr == "same", "favored OMR changed")
        require(finished == ("0" if pending else "1"), "unexpected discovery timing")
        require(link == ("empty" if pending else "same"), "on-link prefix and discovery disagree")
    rows = re.findall(r"^medium delay=(\d+) local=([01]) adjacent=([01])$", stock, re.M)
    require(rows == [(str(t), "1", "1") for t in range(medium, delay + 30001, 500)],
            "interrupted medium views, local route or adjacency")
    if restart is None:
        return 0
    require(completed == 10000 + delay, "discovery and recovery differ")
    require(9000 <= completed - restart <= 10000, "unexpected initial router discovery interval")
    return completed - restart


def advertisements(stock, stops, delay):
    rs = [int(t) for t in re.findall(r"^solicit us=(\d+)$", stock, re.M)]
    routes = [(int(t), int(life), done, link) for t, life, done, link in re.findall(
        r"^rio us=(\d+) lifetime=(\d+) discovery=([01]) link=(\w+)$", stock, re.M)]
    require(routes and routes == sorted(routes), "missing or unordered RIO trace")
    require(all((life, done, link) == (1800, "1", "same") for _, life, done, link in routes if life),
            "positive RIO without the favored link")
    withdrawn = [t for t, life, _, _ in routes if not life]
    if not stops:
        require(not rs and not withdrawn, "unexpected restart traffic")
        return None
    stop, start = stops[0] * 1000, (stops[-1] + 500) * 1000
    require(withdrawn == [stop], "missing or delayed OMR withdrawal")
    require(len(rs) == 3 and 0 <= rs[0] - start < 1000000 and
            rs == [rs[0], rs[0] + 4000000, rs[0] + 8000000], "router solicitation schedule")
    positive = [t for t, life, _, _ in routes if life and t >= stop]
    require(positive and positive[0] == rs[-1] + 1000000, "first positive RIO after withdrawal")
    until_poll = (10000 + delay) * 1000 - positive[0]
    require(0 <= until_poll < 500000, "first RIO outside the discovery poll interval")
    return positive[0] - start, until_poll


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
    in_range = arm in ("healthy", "restart")
    outbound = [line for line in lines if line.startswith("outbound ")]
    require(outbound == [f"outbound probe={i} reply={100+i if in_range and i <= 4 else 0}"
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
        expected = not 4500 <= ms < 9000 if arm == "restart" else running
        require(ready == expected, "scheduled restart or neighbor qualification")
        if not ready:
            stops.append(ms)
        if ms >= 10000 + delay:
            require(adjacent and ready, "unstable recovery")
    require(bool(losses) == (arm == "active"), "unexpected adjacency history")
    require(bool(stops) == (medium < delay), "early medium and manager restart disagree")
    if arm != "quiet":
        require(not retry, "unexpected registration retry")
    discovery = discovery_time(stock, samples, stops, medium, delay)
    timing = advertisements(stock, stops, delay)
    if seed == 1 and arm == "restart":
        for changed in (stock.replace("lifetime=0 ", "lifetime=1800 ", 1),
                        stock.replace("solicit us=", "missing us=", 1),
                        stock.replace("discovery=1 link=same", "discovery=0 link=same")):
            try:
                advertisements(changed, stops, delay)
            except ValueError:
                continue
            raise ValueError("accepted altered RIO or solicitation")

        # Keep route and echo evidence intact while corrupting one observation.
        for old, new in (("finished=0 link=empty", "finished=1 link=empty"),
                         ("link=empty omr=same", "link=changed omr=same"),
                         ("link=empty omr=same", "link=empty omr=empty"),
                         ("local=1 adjacent=1", "local=0 adjacent=1")):
            require(old in stock, "missing restart control")
            try:
                discovery_time(stock.replace(old, new, 1), samples, stops, medium, delay)
            except ValueError:
                continue
            raise ValueError("accepted altered restart observation")
    if in_range:
        require(samples[19][3] == 0, "unexpected direct expiry in range")
    return (routers, source, cut), (delay, retry, bool(stops), samples[19][3], delay - medium, discovery, timing)


def paired(build, seed):
    try:
        runs = {arm: trial(build, seed, arm) for arm in ("quiet", "active", "healthy", "restart")}
        require(len({identity for identity, _ in runs.values()}) == 1, "unpaired handoffs")
        return {arm: result for arm, (_, result) in runs.items()}
    except Exception as error:
        raise ValueError(f"relay neighbor seed {seed}: {error}") from error


if __name__ == "__main__":
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(pool.map(lambda seed: paired(Path(sys.argv[1]), seed), range(1, 101)))
    for arm in runs[0]:
        delays, retries, stops, expires, gaps, discovery, timings = zip(*(run[arm] for run in runs))
        histogram = dict(sorted(Counter(t for t in discovery if t).items()))
        print(f"{arm} recovery_ms={min(delays)}..{max(delays)} retries={sum(retries)} "
              f"stops={sum(stops)} direct_expiries={sum(expires)} "
              f"early_medium={sum(bool(g) for g in gaps)} max_gap_ms={max(gaps)} discovery_ms={histogram}")
        if any(timings):
            first, lead = zip(*(pair for pair in timings if pair))
            print(f"{arm} first_rio_us={min(first)}..{max(first)} until_poll_us={min(lead)}..{max(lead)}")
    require(0 < sum(run["active"][2] for run in runs) < len(runs), "both debounce outcomes required")
    require(any(run["quiet"][1] for run in runs), "no retry control")
    print("PASS  relay recovery with paired outbound traffic and neighbor qualification across 100 Nexus seeds")
