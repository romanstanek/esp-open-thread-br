"""Score failback by per-probe deadline or receipts available at decision time."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from mesh_restore import capture


# Slot within round 2 and total simulated RTT in microseconds. Zero drops
# the reply. The first three values are observed RTTs, not inferred causes.
SINGLE = {
    "first": (0, 1472874), "second": (1, 1372626), "test": (2, 1077251),
    "missing": (1, 0), "stale": (2, 2100000),
    "before": (1, 499999), "at": (1, 500000), "after": (1, 500001),
    "close-before": (1, 1499999), "close-at": (1, 1500000), "close-after": (1, 1500001),
}


CASES = {name: {slot: us} for name, (slot, us) in SINGLE.items()}
CASES.update({
    "mixed": {1: 1372626, 3: 0},
    "reverse": {0: 1472874, 1: 750000},
    "tie": {0: 2000000, 1: 1500000, 2: 1000000},
    "spill": {0: 2000000, 1: 1500000, 2: 1000001},
})


def trial(build, seed, order, fault, policy):
    label, lines, rows, wait = capture(build, seed, order, fault, policy)
    targets = CASES[fault]
    def masks(slots):
        result = [0, 0]
        for slot in slots:
            result[slot // 2] |= 1 << ((slot % 2) ^ (order == "y-first"))
        return result

    immediate = {slot for slot in range(4) if 0 < targets.get(slot, 1) <= 500000}
    arrived = {slot for slot in range(4) if 0 < targets.get(slot, 1) <= 2000000 - slot * 500000}
    accepted = arrived if policy == "receipts" else immediate
    normal, test = masks(immediate)
    bits = sum(1 << slot for slot in arrived)
    events = [line for line in lines if line.startswith(("decision ", "timed "))]
    expected_events = [f"decision {normal} {test} {bits} 1"]
    expected_events.extend(f"timed {37+slot} {us}" for slot, us in sorted(targets.items()))
    if events != expected_events:
        raise ValueError(f"{label} unmatched timing evidence {events}")
    repeat_loss = fault in ("stale", "spill")
    rollback = len(accepted) < 4
    path = "BBABBBAAA" if repeat_loss else "BBABBAAAA" if rollback else "BBAAAAAAA"
    for i, row in enumerate(rows):
        rnd, primary, normal, test, following, last = map(int, row[1:])
        slots = accepted if i == 2 else {0, 1, 3} if repeat_loss and i == 3 else set(range(4))
        if (row[0] != "restore_round" or rnd != i or primary != (path[i] == "A")
                or [normal, test] != masks(slots) or following != (path[min(8, i+1)] == "A")):
            raise ValueError(f"{label} unexpected decision {row}")
        # Bound the latest receipt even when an ordinary reply arrives
        # out of order or an independent alias loss causes rollback.
        bounds = [(0, 0)]
        for slot in slots & {0, 1}:
            if i == 2 and slot in targets:
                ms = slot * 500 + targets[slot] // 1000
                bounds.append((ms, ms))
            else:
                bounds.append((slot * 500 + 1, slot * 500 + 500))
        if not max(lo for lo, _ in bounds) <= last <= max(hi for _, hi in bounds):
            raise ValueError(f"{label} invalid ordinary receipt {row}")
    setup = [line for line in lines if line.startswith(("cut_probe ", "witness ", "monitor "))]
    return (wait, rows[:2], setup, events), path, int(rollback)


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
