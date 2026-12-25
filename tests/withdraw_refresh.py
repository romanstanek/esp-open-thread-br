"""Pair mixed Nexus adaptive retries with a local child-cache refresh."""
import argparse
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from withdraw_payload import EARLY_MODES, END, MIXED_SIZES, check
from withdraw_tx import locator, run
from withdraw_wait import ADAPTIVE, Arm


REFRESH = "stop-refresh"


def interventions(adaptive, candidate):
    """Compare both decision histories until the cache is actually changed."""
    def first(arm):
        return min((ms for ms, _ in arm.sent.values()), default=END*1000)

    cutoff = first(adaptive)
    if first(candidate) != cutoff or adaptive.before(cutoff) != candidate.before(cutoff):
        raise RuntimeError("unmatched history before first retry")

    # check() validated one refresh row per retry in send order. Compare
    # the pre-removal locator to what the adaptive arm actually retained.
    selected = {}
    for line in candidate.lines:
        if not line.startswith("withdraw_refresh "):
            continue
        fields = {k: int(v) for k, v in (token.split("=") for token in line.split()[1:])}
        parent, ms = fields["id"], fields["ms"]
        if not selected:
            rid = candidate.retries[parent]
            if (adaptive.retries.get(parent) != rid or adaptive.sent[rid][0] != ms
                    or adaptive.before(ms) != candidate.before(ms)
                    or int(adaptive.sent[rid][1].split(" a=")[1].split()[0]) != fields["prior"]):
                raise RuntimeError("different evidence before first cache removal")
        if fields["prior"] != fields["after"]:
            selected[parent] = fields["prior"]

    if not selected:
        # Without any removals the extra observation must be passive.
        normalized = [re.sub(r"^prepare mode=stop-refresh(-early)? ",
                             lambda m: "prepare mode=stop-early " if m[1] else "prepare mode=stop-adaptive ", line)
                      for line in candidate.lines if not line.startswith("withdraw_refresh ")]
        if normalized != adaptive.lines:
            raise RuntimeError("refresh without removal changed the adaptive trace")
    return selected


def transmission(arm, parent):
    rid = arm.retries.get(parent)
    if rid is None:
        return "no_retry"
    child, router = arm.trace[2][4][0][:2]
    _, error, dest, _ = arm.tx[rid]
    return f"{error}/{locator(dest, child, router)}"


def outcome(arm, parent):
    if arm.success[parent]:
        return "timely"
    return ("late" if any((rid, "arrival_us") in arm.stamps for rid in (parent, arm.retries.get(parent)))
            else "missing")


def compare(adaptive, candidate):
    selected = interventions(adaptive, candidate)
    changes = Counter(removals=len(selected), changed_trials=int(bool(selected)))
    for parent in selected:
        rid = candidate.retries[parent]
        if candidate.sent[rid][0] < candidate.trace[2][0]:
            changes["before_promotion"] += 1
            changes["matching_child"] += f"child={selected[parent]} " in candidate.routes[rid]
            changes["timely_original"] += 0 < candidate.trace[2][3][parent-1].arrival <= parent*1000
    cases = Counter()
    for parent in adaptive.parents:
        before, after = adaptive.success[parent], candidate.success[parent]
        if before != after:
            changes["gained" if after else "lost"] += 1
        if parent not in adaptive.retries and parent not in candidate.retries:
            continue
        old = transmission(adaptive, parent)
        if not before:
            cause = "child_OK" if old == "OK/child" else old.partition("/")[0]
            changes[f"{cause}_prior_misses"] += 1
            changes[f"{cause}_recovered"] += after
        if not after and before:
            changes["new_misses"] += 1
        cases[adaptive.sizes[parent], parent in selected, old, transmission(candidate, parent),
              outcome(adaptive, parent), outcome(candidate, parent)] += 1
    net = changes["gained"] - changes["lost"]
    changes["better" if net > 0 else "worse" if net < 0 else "equal"] += 1
    if net != candidate.totals["first_on_time"] - adaptive.totals["first_on_time"]:
        raise RuntimeError("deadline comparison disagrees with trial totals")
    return changes, cases


def trial(build, order, seed, policy, refresh):
    control = run(build, order, seed, "stop-now")
    baseline, base_counts, _ = check(control, order, "stop-now")
    stock = run(build, order, seed, policy)
    log = build / "withdraw-tx" / f"{order}-{seed}-{policy}.log"
    if not log.is_file():
        log = run(build, order, seed, policy, traced=True)
    adaptive = Arm(log, order, policy, baseline)
    if [line for line in adaptive.lines if not line.startswith("withdraw_tx ")] != stock.read_text().splitlines():
        raise RuntimeError(f"adaptive trace differs from stock: {log}")
    path = run(build, order, seed, refresh, traced=True)
    try:
        candidate = Arm(path, order, refresh, baseline)
        changes, cases = compare(adaptive, candidate)
    except RuntimeError as error:
        raise RuntimeError(f"{error}: {path}") from error
    return {"stop-now": base_counts, policy: adaptive.totals, refresh: candidate.totals}, changes, cases


def main(build, count, early=False):
    policy, refresh = EARLY_MODES if early else (ADAPTIVE, REFRESH)
    (build / "withdraw-tx").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for order in MIXED_SIZES:
            totals = {mode: Counter() for mode in ("stop-now", policy, refresh)}
            changes, cases = Counter(), Counter()
            for result, delta, pairs in pool.map(lambda seed: trial(build, order, seed, policy, refresh), range(1, count+1)):
                for mode, row in result.items():
                    totals[mode].update(row)
                changes.update(delta)
                cases.update(pairs)
            for mode, row in totals.items():
                print(f"order={order} mode={mode} seeds={count}",
                      *(f"{k}={row[k]}" for k in ("attempts", "retries", "first_on_time", "first_late",
                                                  "first_missing", "rescued", "retry_unneeded", "both_at_peer",
                                                  "both_by_deadline", "both_replied")))
            print(f"order={order} vs={policy}",
                  *(f"{k}={changes[k]}" for k in ("removals", "before_promotion", "matching_child", "timely_original", "changed_trials", "better", "equal", "worse",
                                                  "gained", "lost", "NoRoute_prior_misses", "NoRoute_recovered",
                                                  "child_OK_prior_misses", "child_OK_recovered")), flush=True)
            for (size, selected, old, new, before, after), n in sorted(cases.items()):
                print(f"order={order} bytes={size} removed={int(selected)} adaptive_tx={old} refresh_tx={new} "
                      f"adaptive_deadline={before} refresh_deadline={after} count={n}")
    print(f"PASS  {count*2} paired adaptive and local cache refresh withdrawals")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("count", type=int, nargs="?", default=300)
    parser.add_argument("--early", action="store_true", help="check child mappings at 250 ms instead of 500 ms")
    args = parser.parse_args()
    if not 1 <= args.count < 2**32:
        parser.error("expected a positive uint32 seed count")
    main(args.build.resolve(), args.count, args.early)
