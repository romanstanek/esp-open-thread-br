"""Compare early steering, confirmed steering and rollback in the four-router relay."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys

import relay_frames
import relay_restore


def require(ok, message):
    if not ok:
        raise ValueError(message)


def check_delivery(stock, traced, original, alternate, cut, equal, managed):
    lines = stock.splitlines()
    rows = list(zip([line for line in lines if line.startswith("relay probe=")],
                    [line for line in lines if line.startswith("hop ")]))
    require(len(rows) == 10, "incomplete relay observations")
    relay = relay_restore.PROBE.fullmatch(rows[0][0]).group(3)
    routers = original, alternate, relay
    timed = equal and managed and cut["ms"] == "25000"
    if equal:
        _, _, counts, *_ = relay_restore.parse(stock, 5, managed=managed, timed_control=timed)
        misses = counts["lost"]
    else:
        misses = 0
        # Peer adoption can occur between request injection and reply generation.
        # Keep the pre-send lookup in the stock comparison. Validate the actual
        # mesh destination independently with the relay trace below.
        for i, (line, hop) in enumerate(rows, 1):
            probe, before, mac, after, reply, other, delta = relay_restore.PROBE.fullmatch(line).groups()
            require((int(probe), before, mac, after, int(reply), other) ==
                    (i, cut["selected"] if i == 1 else alternate, relay, alternate, i, "0"), "gateway receipt")
            require(hop == f"hop probe={i} relay_next=direct", "relay path")
    _, outcomes = relay_frames.check(stock, traced, 5, routers, rows, steering_trial=True, steered=not equal, managed=managed)
    if outcomes["alternate_absent"]:
        require(timed, "alternate route unexpectedly absent after loop")
        # A drop at the alternate and one at the relay can produce
        # identical gateway counters. Both traces must be present.
        for probe in (6, 7):
            line, = [line for line in traced.splitlines()
                     if line.startswith(f"forward id={probe} ") and "result=NoRoute" in line]
            altered = traced.replace(line + "\n", "")
            try:
                relay_frames.check(stock, altered, 5, routers, rows, steering_trial=True, managed=True)
            except ValueError:
                continue
            raise ValueError("accepted missing no-route trace")
    expiry = int(rows[-1][0].split("relay_delta=")[1])
    if not equal:
        require(outcomes["OK"] == 10 and expiry <= 1, "steered transmission")
    return routers, misses, outcomes, expiry


def run(build, seed, arm, managed):
    def simulate(binary):
        return subprocess.check_output([build / binary, "--relay-manager" if managed else "--relay-steer", str(arm)],
                                       env=dict(os.environ, OT_NEXUS_SEED=str(seed)), text=True, timeout=30)

    stock = simulate("openbr-return-path")
    traced = simulate("openbr-relay-trace")
    lines = stock.splitlines()
    header, = [line for line in lines if line.startswith("relay interval")]
    original, alternate = relay_restore.HEADER.fullmatch(header).groups()
    samples = [dict(item.split("=") for item in line.split()[1:])
               for line in lines if line.startswith("steering ")]
    start, cut, *probes, end = [s for s in samples if s["stage"] in ("start", "cut", "probe", "rollback")]
    delay = int(cut["ms"])
    base = int(start["versions"].split(",")[0])
    equal = isinstance(arm, int)
    require(start["low"] == start["local"] == "0" and start["selected"] == original, "initial preference")
    require(len(probes) == 10 and cut["local"] == ("0" if equal else "-1"), "missing probes or wrong local route")
    if equal:
        require(delay == arm and cut["low"] == "0", "unmatched control")
    elif arm in ("leader", "retry", "worker"):
        require(cut["low"] in ("1", "15"), "leader did not accept demotion")
    else:
        require(cut["low"] == "15", "incomplete steering")
    for sample in [start, cut, *probes]:
        mask = int(sample["low"])
        versions = [int(v) for v in sample["versions"].split(",")]
        require(versions == [(base + ((mask >> i) & 1)) % 256 for i in range(4)], "network data version")
    require(cut["selected"] == (alternate if int(cut["low"]) & 8 else original), "peer choice at cut")
    for i, sample in enumerate(probes, 1):
        require(int(sample["ms"]) == delay + 1000 * i and sample["local"] == cut["local"], "probe timing")
        if not equal:
            require(sample["low"] in ("13", "15") and sample["selected"] == alternate, "peer did not steer")

    routers, misses, outcomes, expiry = check_delivery(stock, traced, original, alternate, cut, equal, managed)
    if arm == "settled":
        require(expiry == 0, "retry expiry after settling")
    rollback = int(end["ms"]) - delay - 10000
    stale = end["low"] != "0"
    if managed:
        require(not stale, "manager failed to converge within six minutes")
    require(end["local"] == "0", "local rollback missing")
    if stale:
        require(arm == "leader" and rollback == 180000 and end["low"] == "15", "unexpected stale rollback")
        require(probes[-1]["low"] == "13", "departing router already saw low before rollback")
    else:
        recheck = samples[-1]
        require(recheck["stage"] == "recheck" and recheck["local"] == recheck["low"] == "0" and
                int(recheck["ms"]) == int(end["ms"]) + 30000, "rollback did not persist")
    retries = [s for s in samples if s["stage"] == "retry"]
    if retries:
        require(arm in ("retry", "worker") and len(retries) == 1 and retries[0]["local"] == "0" and
                int(retries[0]["low"]) & 2 and int(retries[0]["ms"]) >= delay + 11000, "unguarded retry")
        if arm == "worker":
            elapsed = int(retries[0]["ms"]) - delay - 10000
            require(elapsed % 500 == 0 and elapsed < 30000, "retry outside the worker window")
    return dict(delay=delay, stale=stale, retry=bool(retries), expiry=expiry, misses=misses, rollback=rollback,
                cleared=outcomes["alternate_absent"], changed=outcomes["route_appeared"],
                switched=outcomes["in_flight_switch"],
                partial=cut["low"] == "1", identity=(routers, start), prefix=traced.split("hop probe=10")[0])


def paired(args):
    build, seed, managed = args
    try:
        trials = {arm: run(build, seed, arm, managed) for arm in ("leader", "retry", "all", "settled")}
        if managed:
            trials["worker"] = run(build, seed, "worker", True)
        trials["equal"] = run(build, seed, trials["settled"]["delay"], managed)
        early, retry = trials["leader"], trials["retry"]
        require(all(t["identity"] == early["identity"] for t in trials.values()), "topology mismatch")
        delayed = early["rollback"] > 180000 if managed else early["stale"]
        require(early["prefix"] == retry["prefix"] and delayed == retry["retry"], "retry pairing")
        if delayed:
            require(retry["rollback"] < early["rollback"], "registration retry did not improve convergence")
        if managed:
            worker = trials["worker"]
            require(worker["prefix"] == early["prefix"] and worker["retry"] == delayed, "worker pairing")
            require(worker["rollback"] < 30000, "worker rollback exceeded observation window")
        require(trials["settled"]["delay"] == trials["all"]["delay"] + 1000, "settling interval")
        return trials
    except Exception as error:
        raise ValueError(f"relay steering seed {seed}: {error}") from error


def sweep(build, managed):
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(pool.map(paired, ((build, seed, managed) for seed in range(1, 101))))
    for arm in runs[0]:
        group = [r[arm] for r in runs]
        totals = {key: sum(t[key] for t in group) for key in ("partial", "misses", "expiry", "stale", "retry", "changed", "switched")}
        late = [t["rollback"] for t in group if t["rollback"] > 180000]
        print(arm, totals, "max_rollback_ms", max(t["rollback"] for t in group),
              "over_180s", len(late), "first_late_ms", min(late, default=None))
    require(any(r["retry"]["retry"] for r in runs), "stale control not exercised")
    if managed:
        print("PASS  routing manager clears and host interface receipts across 100 relay seeds")
        return
    print("PASS  paired relay steering and guarded registration retry across 100 seeds")


if __name__ == "__main__":
    sweep(Path(sys.argv[1]), False)
    sweep(Path(sys.argv[1]), True)
