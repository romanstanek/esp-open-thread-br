"""Match retry decisions with a fourth Thread router joining at withdrawal."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from withdraw_payload import MIXED_SIZES, check
from withdraw_tx import run
from withdraw_wait import ADAPTIVE, Arm, compare


def unrelated(arm, parent):
    """The fourth node alone released an otherwise eligible wait before the cap."""
    last = arm.growth[parent][-1]
    ms, prior = int(last["ms"]), int(last["prior"])
    if parent not in arm.retries or ms % 1000 >= 750:
        return False
    if prior < 0 or not (prior & 0x1ff) or last["cache"] != "-1":
        return False
    reachable, loc = arm.trace[1]["four"][-1]
    added = int(last["now"], 16) & ~int(last["before"], 16)
    return ms >= reachable and added == 1 << (loc >> 10)


def trial(build, order, seed):
    def capture(mode):
        return run(build, order, seed, "four-" + mode, traced=mode != "stop-now")

    baseline, _, _ = check(capture("stop-now"), order, "stop-now", four=True)

    def arm(mode):
        return Arm(capture(mode), order, mode, baseline, four=True)

    adaptive = arm(ADAPTIVE)
    oracle = arm("stop-wait")
    witness = arm("stop-witness")
    rolling = arm("stop-rolling")
    totals = Counter(attempts=len(adaptive.parents))
    for name, candidate in (("adaptive", adaptive), ("oracle", oracle), ("witness", witness), ("rolling", rolling)):
        if candidate is not adaptive:
            changes, _ = compare(adaptive, candidate)
            totals[name+"_gained"] += changes["gained"]
            totals[name+"_lost"] += changes["lost"]
        for key in ("first_on_time", "first_late", "first_missing", "both_at_peer", "retries"):
            totals[name+"_"+key] += candidate.totals[key]

    for parent, on_time in witness.success.items():
        totals["rolling_oracle_only"] += oracle.success[parent] and not rolling.success[parent]
        totals["rolling_only"] += rolling.success[parent] and not oracle.success[parent]
        if parent in rolling.growth:
            totals["rolling_unrelated"] += unrelated(rolling, parent)
        totals["oracle_only"] += oracle.success[parent] and not on_time
        totals["witness_only"] += on_time and not oracle.success[parent]
        if parent not in witness.growth:
            continue
        totals["polled"] += 1
        if unrelated(witness, parent):
            totals["unrelated"] += 1
            totals["unrelated_rolling_timely"] += rolling.success[parent]
            totals["unrelated_timely"] += on_time
            totals["unrelated_oracle_only"] += oracle.success[parent] and not on_time
            totals["unrelated_no_peer_hop"] += " hop=65534" in witness.routes[witness.retries[parent]]
    return totals


def main(build, count, first_seed=1):
    (build / "withdraw-tx").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for order in MIXED_SIZES:
            totals = Counter()
            for row in pool.map(lambda seed: trial(build, order, seed), range(first_seed, first_seed+count)):
                totals.update(row)
            print(f"order={order} seeds={count}", *(f"{k}={v}" for k, v in sorted(totals.items())), flush=True)
    print(f"PASS  {2*count} matched fourth-router withdrawals (seeds {first_seed}–{first_seed+count-1})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("count", type=int, nargs="?", default=100)
    parser.add_argument("--first-seed", type=int, default=1)
    args = parser.parse_args()
    if args.count < 1 or not 1 <= args.first_seed <= 2**32 - args.count:
        parser.error("expected a nonempty range of positive uint32 seeds")
    main(args.build.resolve(), args.count, args.first_seed)
