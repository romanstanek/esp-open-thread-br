"""Pair adaptive Nexus withdrawals with and without transmit diagnostics."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess

from withdraw_payload import MIXED_SIZES, check
from withdraw_tx_events import validate


def run(build, order, seed, mode, *, traced=False):
    name = f"{order}-{seed}-{mode}.log"
    stock = build / "withdraw-payload" / name
    if not traced and stock.is_file():
        return stock
    log = build / "withdraw-tx" / (name if traced else "stock-" + name)
    env = dict(os.environ, OT_NEXUS_SEED=str(seed), OPENBR_WEIGHT_PAYLOAD=order)
    env.pop("OPENBR_WITHDRAW_TX", None)
    if traced:
        env["OPENBR_WITHDRAW_TX"] = "1"
    with log.open("w") as out:
        result = subprocess.run([build / "openbr-manager-wire", "--settle-ms", "10",
                                 "--network-id-timeout", "30", "--isolate-s", "45",
                                 "--leader-omr", "shared", "--transit", mode],
                                env=env, stdout=out, stderr=subprocess.STDOUT, timeout=30)
    if result.returncode:
        raise RuntimeError(f"failed withdrawal: {log}")
    return log


def locator(value, child, peer):
    # Zero can be an actual RLOC or an uninitialized field.
    if value == 0:
        return "zero"
    if value == 0xfffe:
        return "unset"
    return "child" if value == child else "peer" if value == peer else "other"


def classify(lines, trace, totals, events):
    child, peer, _, _ = trace[2][4][0]
    replies = trace[2][3]
    sizes, arrivals, parents, cache, hops = {}, {}, {}, {}, {}
    for line in lines:
        kind = line.partition(" ")[0]
        if kind not in ("withdraw_frame", "withdraw_time", "repeat", "resend", "retry_route"):
            continue
        fields = dict(token.split("=") for token in line.split()[1:])
        rid = int(fields["id"])
        if kind == "withdraw_frame":
            sizes[rid] = int(fields["bytes"])
        elif kind == "withdraw_time":
            for key in ("arrival_us", "peer_us"):
                if key in fields:
                    arrivals[rid, key] = int(fields[key])
        elif kind == "repeat":
            parents[rid] = int(fields["parent"])
        elif kind == "retry_route":
            hops[rid] = ("child" if "child" in fields else
                         "none" if int(fields["hop"]) == 0xfffe else "known")
        else:
            value = int(fields["a"])
            cache[rid] = {-1: "absent", -2: "pending"}.get(value, locator(value, child, peer))

    groups = Counter()
    outcomes = Counter()
    for rid, parent in parents.items():
        deadline = parent * 1000000
        original = replies[parent-1]
        if 0 < original.arrival <= parent*1000:
            outcome = "unneeded"
        elif arrivals.get((rid, "arrival_us"), deadline+1) <= deadline:
            outcome = "rescued"
        else:
            outcome = "missed"
        outcomes[outcome] += 1
        reached = (original.peer >= 0, (rid, "peer_us") in arrivals)
        reach = {(False, False): "neither", (True, False): "primary",
                 (False, True): "retry", (True, True): "both"}[reached]

        def tx(number):
            _, error, dest, _ = events[number]
            return error, locator(dest, child, peer)

        # Promotion is detected at a 1 ms poll. Use the same simulated
        # clock and avoid claiming an ordering within the detection tick.
        delta = (parent-1)*1000 - trace[2][0]
        phase = "before" if delta < 0 else "at" if delta == 0 else "after"
        groups[sizes[parent], outcome, reach, phase, hops[rid], cache[rid], *tx(parent), *tx(rid)] += 1
    if (len(parents) != totals["retries"] or outcomes["unneeded"] != totals["retry_unneeded"]
            or outcomes["rescued"] != totals["rescued"]
            or outcomes["missed"] != totals["first_late"] + totals["first_missing"]):
        raise RuntimeError("retry classification disagrees with withdrawal deadlines")
    return groups


def trial(build, order, seed):
    control = run(build, order, seed, "stop-now")
    stock = run(build, order, seed, "stop-adaptive")
    baseline, _, _ = check(control, order, "stop-now")
    reference = check(stock, order, "stop-adaptive", baseline)
    log = run(build, order, seed, "stop-adaptive", traced=True)
    lines = log.read_text().splitlines()
    if [s for s in lines if not s.startswith("withdraw_tx ")] != stock.read_text().splitlines():
        raise RuntimeError(f"transmit tracing changed stock evidence: {log}")
    replay = check(log, order, "stop-adaptive", baseline)
    if replay != reference:
        raise RuntimeError(f"transmit tracing changed adaptive results: {log}")
    trace, totals, _ = replay
    events = validate(lines, trace)
    return totals, classify(lines, trace, totals, events)


def main(build, count):
    (build / "withdraw-tx").mkdir(exist_ok=True)
    groups = Counter()
    with ThreadPoolExecutor(max_workers=4) as pool:
        for order in MIXED_SIZES:
            totals = Counter()
            for summary, counts in pool.map(lambda seed: trial(build, order, seed), range(1, count+1)):
                totals.update(summary)
                groups.update(counts)
            print(f"order={order} seeds={count}",
                  *(f"{key}={totals[key]}" for key in ("attempts", "retries", "first_on_time", "first_late",
                                                       "first_missing", "rescued", "retry_unneeded")), flush=True)
    for key, n in sorted(groups.items()):
        size, outcome, reach, phase, hop, cache, error, dest, again, target = key
        print(f"bytes={size} outcome={outcome} reached_peer={reach} sent_vs_promotion={phase} "
              f"hop_at_retry={hop} cache_a_at_retry={cache} "
              f"primary_error={error} primary_dest={dest} retry_error={again} retry_dest={target} count={n}")
    print(f"PASS  {count*2} paired adaptive withdrawals with unchanged stock evidence")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("count", type=int, nargs="?", default=300)
    args = parser.parse_args()
    if not 1 <= args.count < 2**32:
        parser.error("expected a positive uint32 seed count")
    main(args.build.resolve(), args.count)
