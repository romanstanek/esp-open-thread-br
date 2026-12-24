"""Score failback by per-probe deadline or receipts available at decision time."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from mesh_restore import capture


# Slot within round 2 and total simulated RTT in microseconds. Zero drops
# the reply. The first three values are observed RTTs, not inferred causes.
CASES = {
    "first": (0, 1472874), "second": (1, 1372626), "test": (2, 1077251),
    "missing": (1, 0), "stale": (2, 2100000),
    "before": (1, 499999), "at": (1, 500000), "after": (1, 500001),
    "close-before": (1, 1499999), "close-at": (1, 1500000), "close-after": (1, 1500001),
}


def trial(build, seed, order, fault, policy):
    label, lines, rows, wait = capture(build, seed, order, fault, policy)
    slot, us = CASES[fault]
    peer = (slot % 2) ^ (order == "y-first")
    on_time = 0 < us <= 500000
    by_decision = 0 < us <= 2000000 - slot * 500000
    accepted = by_decision if policy == "receipts" else on_time
    initial = [3, 3]
    if not on_time:
        initial[slot // 2] ^= 1 << peer
    events = [line for line in lines if line.startswith(("decision ", "timed "))]
    if events != [f"decision {initial[0]} {initial[1]} {int(by_decision)} 1", f"timed {37+slot} {us}"]:
        raise ValueError(f"{label} unmatched timing evidence {events}")
    path = "BBAAAAAAA" if accepted else "BBABBBAAA" if fault == "stale" else "BBABBAAAA"
    for i, row in enumerate(rows):
        rnd, primary, normal, test, following, last = map(int, row[1:])
        missed = (i == 2 and not accepted) or (fault == "stale" and i == 3)
        expected = initial if missed else [3, 3]
        if (row[0] != "restore_round" or rnd != i or primary != (path[i] == "A")
                or [normal, test] != expected or following != (path[min(8, i+1)] == "A")):
            raise ValueError(f"{label} unexpected decision {row}")
        if i == 2 and slot < 2 and accepted:
            if last != slot * 500 + us // 1000:
                raise ValueError(f"{label} incorrect last ordinary receipt {row}")
        else:
            offset = 0 if i == 2 and slot == 1 and not accepted else 500
            if not offset < last <= offset + 500:
                raise ValueError(f"{label} invalid ordinary receipt {row}")
    setup = [line for line in lines if line.startswith(("cut_probe ", "witness ", "monitor "))]
    return (wait, rows[:2], setup), path, int(not accepted)


def pair(build, seed, order, fault):
    strict, receipts = [trial(build, seed, order, fault, p) for p in ("verified", "receipts")]
    if strict[0] != receipts[0]:
        raise ValueError(f"unmatched setup {seed=} {order=} {fault=}")
    return strict[2], receipts[2]


def sweep(build, seeds):
    with ThreadPoolExecutor(max_workers=4) as pool:
        for fault in CASES:
            jobs = [pool.submit(pair, build, seed, order, fault)
                    for seed in seeds for order in ("x-first", "y-first")]
            strict, receipts = zip(*(job.result() for job in jobs))
            print(fault, "rollbacks at 500 ms / decision", sum(strict), sum(receipts), "of", len(jobs), flush=True)
    print(f"PASS  {len(seeds)} seeds, exact failback deadlines, late, reordered and dropped LAN replies")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    sweep(args.build, range(1, 101) if args.sweep else (1, 4, 21))
