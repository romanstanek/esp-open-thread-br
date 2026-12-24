"""Compare mesh-only and two-address failback after verified promotion of B."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess

# Expected gateway for ordinary replies in each two-second round.
GUARDED = {
    "clear":    "BBAAAAAAA",
    "delayed":  "BBBBBAAAA",
    "partial":  "BBBBBAAAA",
    "shared":   "BBBBBAAAA",
    "relapse":  "BBABBBBAA",
    "ordinary": "BBABBAAAA",
}


def capture(build, seed, order, fault, policy):
    proc = subprocess.run([build / "openbr-stop-path", "--mesh-load", policy, fault, order],
                          env=dict(os.environ, OT_NEXUS_SEED=str(seed)), timeout=30,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    label = f"{seed=} {order=} {fault=} {policy=}"
    lines = proc.stdout.splitlines()
    rows = [line.split() for line in lines if line.startswith("restore_")]
    decisions = [line for line in lines if line.startswith("monitor ")]
    if (proc.returncode or any(line.startswith(("late ", "offline ")) for line in lines)
            or len(rows) != 10 or lines[-1] != "monitor_healthy 68"
            or decisions != [f"monitor {i} 0 {int(i > 0)}" for i in range(4)]):
        raise ValueError(f"{label} incomplete takeover or restoration {proc.stdout[-600:]}")
    probes = [line.split() for line in lines if line.startswith("cut_probe ")]
    if len(probes) != 24:
        raise ValueError(f"{label} incomplete pre-recovery probe sequence")
    for slot, probe in enumerate(probes):
        seq, peer, route, retries, rtt = map(int, probe[1:])
        if (seq != slot + 5 or peer != ((slot % 2) ^ (order == "y-first")) or retries < 0
                or route != int(slot >= 6) or bool(rtt) != (slot >= 6) or not 0 <= rtt <= 500):
            raise ValueError(f"{label} failed to establish B forwarding {probe}")
    end = rows.pop()
    if len(end) != 3 or end[:2] != ["restore_end", "64"] or not 0 <= int(end[2]) <= 30000:
        raise ValueError(f"{label} invalid route setup {end}")
    return label, lines, rows, int(end[2])


def trial(build, seed, order, fault, policy):
    label, _, rows, wait = capture(build, seed, order, fault, policy)
    path = GUARDED[fault] if policy == "verified" else "BAAAAAAAA"
    both = normal_count = test_count = 0
    for i, row in enumerate(rows):
        impaired = (fault in ("delayed", "partial", "shared") and i < 3) or (fault == "relapse" and 2 <= i < 5)
        expected_test = (2 if fault == "partial" else 0) if impaired else 3
        expected_normal = expected_test if path[i] == "A" or fault == "shared" else 3
        if fault == "ordinary" and i < 5 and path[i] == "A":
            expected_normal = 0
        index, primary, normal, test, next_a, last = map(int, row[1:])
        if (row[0] != "restore_round" or i != index or primary != (path[i] == "A")
                or next_a != (path[min(i + 1, 8)] == "A") or normal != expected_normal or test != expected_test):
            raise ValueError(f"{label} unexpected return path {row}")
        if normal:
            offset = 0 if normal == 2 and order == "y-first" else 500
            if not offset < last <= offset + 500:
                raise ValueError(f"{label} invalid LAN receipt {row}")
        elif last:
            raise ValueError(f"{label} unexpected receipt {row}")
        normal_count += normal.bit_count()
        test_count += test.bit_count()
        # Start of the final uninterrupted run through A for both peers.
        if not primary or normal != 3:
            both = 0
        elif not both:
            both = i * 2000 + last
    if not both:
        raise ValueError(f"{label} no sustained restoration")
    return normal_count, test_count, both, wait


def sweep(build, seeds):
    with ThreadPoolExecutor(max_workers=4) as pool:
        for fault in GUARDED:
            for policy in ("eager", "verified"):
                jobs = [pool.submit(trial, build, seed, order, fault, policy)
                        for seed in seeds for order in ("x-first", "y-first")]
                normal, test, both, wait = zip(*(job.result() for job in jobs))
                print(fault, policy, "ordinary / test replies", sum(normal), sum(test), "of", len(jobs) * 18,
                      "both sustained via A ms", (min(both), max(both)), "setup ms", (min(wait), max(wait)), flush=True)
    print(f"PASS  {len(seeds)} seeds, both peer orders, paired failback with verified LAN receipts and route cleanup")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    sweep(args.build, range(1, 101) if args.sweep else (1, 4, 21, 62))
