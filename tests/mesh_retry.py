"""Compare fresh peer checks after a cut and a transient X-to-survivor outage."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess

POLICIES = ("miss-first", "heartbeat-only", "retry-first", "prompt-first", "early-first")


def trial(build, seed, order, policy, mirror=False):
    label = f"{seed=} {order=} {policy=} {mirror=}"
    proc = subprocess.run([build / "openbr-stop-path", "--mesh-load", policy, "detect-y" if mirror else "detect", order],
                          env=dict(os.environ, OT_NEXUS_SEED=str(seed)), timeout=30,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines = proc.stdout.splitlines()
    rows = [line.split() for line in lines if line.startswith(
        ("cut_", "monitor", "witness", "peer_fade", "late ", "offline "))]
    if proc.returncode or not rows or rows[-1] != lines[-1].split():
        raise ValueError(f"{label} incomplete trial {proc.stdout[-400:]}")
    end = rows.pop()
    if len(end) != 3 or end[:2] != ["cut_restored", "32"] or not 0 < int(end[2]) <= 210000:
        raise ValueError(f"{label} missing restoration")
    rounds = 4 if policy == "miss-first" else 8
    decision = None
    first = {}
    streak = [0, 0]
    timely, missing = set(), set()
    # Pair the runs through the first decision with the same actual radio fault.
    prefix = rows[:11]
    for slot in range(24):
        probe = rows.pop(0)
        seq, peer, route, retries, rtt = map(int, probe[1:])
        if (probe[0] != "cut_probe" or seq != slot + 5 or peer != ((slot % 2) ^ (order == "y-first"))
                or route not in (0, 1, 2) or retries < 0 or not 0 <= rtt <= 500):
            raise ValueError(f"{label} bad probe {probe}")
        if route == 2:
            missing.add(seq)
        if rtt:
            if route != 1 or decision is None:
                raise ValueError(f"{label} unexpected return {probe}")
            timely.add(seq)
            first.setdefault(peer, slot * 500 + rtt)
        streak[peer] = 0 if rtt else streak[peer] + 1
        if slot == 4:
            fade = rows.pop(0)
            if fade[:3] != ["peer_fade", "1", str(int(mirror))] or int(fade[3]) <= 0:
                raise ValueError(f"{label} missing impairment")
        index = slot // 3
        if index >= rounds or slot % 3 != 2:
            continue
        witness = rows.pop(0)
        mask = int(witness[-1])
        extra = policy not in ("miss-first", "heartbeat-only", "retry-first") and index and decision is None
        if (witness[:-1] != ["witness", str(index), *map(str, streak)] or not 0 <= mask <= 3
                or (index == 1 and mask != (1 if mirror else 2)) or (not index % 2 and not extra and mask)
                or (policy == "heartbeat-only" and index >= 4 and mask)):
            raise ValueError(f"{label} unexpected peer evidence {witness}")
        if decision is None and mask == 3 and min(streak) >= 3:
            decision = (index + 1) * 1500
        if rows.pop(0) != ["monitor", str(index), "0", str(int(decision is not None))]:
            raise ValueError(f"{label} unexpected promotion at round {index}")
    # Later observations cannot retroactively satisfy a 500 ms deadline.
    delayed, offline = set(), set()
    for row in rows:
        seq = int(row[1])
        if not 5 <= seq <= 28 or seq in timely:
            raise ValueError(f"{label} unmatched delayed observation {row}")
        if row[0] == "offline" and seq not in offline and int(row[2]) >= 0:
            offline.add(seq)
        elif row[0] == "late" and seq not in delayed:
            request, reply = map(int, row[2:])
            if ((seq in missing) != (request > 500) or request <= 0 or max(request, reply) <= 500
                    or (reply and (reply <= request or seq in offline))):
                raise ValueError(f"{label} inconsistent timing {row}")
            delayed.add(seq)
        else:
            raise ValueError(f"{label} extra observation {row}")
    if (seed, order, policy, mirror) == (86, "x-first", "phase250", False):
        if 24 not in missing or ["late", "24", "501", "673"] not in rows:
            raise ValueError("lost sub-millisecond deadline regression")
    return prefix, decision, len(timely), max(first.values()) if len(first) == 2 else None


def sweep(build, seeds, policies=POLICIES, mirror=False):
    pairs = [(seed, order) for seed in seeds for order in ("x-first", "y-first")]
    baseline = None
    delivered = {}
    reference = None
    with ThreadPoolExecutor(max_workers=4) as pool:
        for policy in policies:
            jobs = [pool.submit(trial, build, seed, order, policy, mirror) for seed, order in pairs]
            prefix, decisions, timely, both = zip(*(job.result() for job in jobs))
            if baseline is None:
                baseline = prefix
            if prefix != baseline:
                raise ValueError("different probe outcomes before the policies diverge")
            receipts = [t for t in both if t is not None]
            delivered[policy] = len(receipts)
            if policy == "early-first":
                reference = both
            changes = ""
            if reference is not None:
                gains = sum(a is None and b is not None for a, b in zip(reference, both))
                losses = sum(a is not None and b is None for a, b in zip(reference, both))
                changes = f"paired gains {gains} losses {losses}"
            print("Y" if mirror else "X", policy, "no promotion", decisions.count(None),
                  "at deadline", decisions.count(12000),
                  "timely", sum(timely), "both", len(receipts), "range ms",
                  (min(receipts), max(receipts)) if receipts else None, changes, flush=True)
    if policies == POLICIES and (delivered["retry-first"] <= delivered["heartbeat-only"]
                                or delivered["early-first"] <= delivered["miss-first"]):
        raise ValueError("fresh peer checks did not improve two-peer recovery")
    print(f"PASS  {len(pairs)} matched cuts per schedule with restored forwarding")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    parser.add_argument("--spacing", action="store_true", help="compare dispatch and peer order, then fresh seeds")
    args = parser.parse_args()
    if args.spacing:
        compare = ("early-first", "phase250", "opposite", "opposite250")
        sweep(args.build, range(1, 101) if args.sweep else (1, 68, 86),
              compare + ("phase125", "phase375"))
        for mirror in (False, True):
            sweep(args.build, range(101, 201) if args.sweep else (101, 102), compare, mirror)
    else:
        sweep(args.build, range(1, 101) if args.sweep else (1, 4, 21, 62))
