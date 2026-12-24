"""Check host-observed losses with and without full-size mesh peer probes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess

# Mesh replies from A, high preference with host feedback alone, then
# high preference with separate peer reachability checks.
CASES = {
    "detect":   ("0000", "0111", "0111"),
    "burst":    ("0011", "0000", "0000"),
    "partial":  ("0011", "0000", "0000"),
    "silent":   ("0011", "0100", "0000"),
    "forward":  ("1111", "0000", "0001"),
    "combined": ("0000", "0111", "0111"),
    "ingress":  ("0011", "0000", "0000"),
}


def trial(build, seed, order, mode, checked):
    path = "checked" if checked else "witness"
    label = f"{seed=} {order=} {mode=} {path=}"
    proc = subprocess.run([build / "openbr-stop-path", "--mesh-load", path, mode, order],
                          env=dict(os.environ, OT_NEXUS_SEED=str(seed)), timeout=30,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines = proc.stdout.splitlines()
    rows = [line.split() for line in lines if line.startswith(("cut_", "monitor", "witness", "offline ", "late "))]
    if proc.returncode or len(rows) != 33 or rows[-1] != lines[-1].split():
        raise ValueError(f"{label} incomplete run or late traffic {proc.stdout[-500:]}")
    end = rows.pop()
    if mode == "detect":
        if len(end) != 3 or end[:2] != ["cut_restored", "32"] or not 0 < int(end[2]) <= 210000:
            raise ValueError(f"{label} failed reattachment {end}")
    elif end != ["monitor_healthy", "32"]:
        raise ValueError(f"{label} missing restored paths")
    mesh, basic, verified = CASES[mode]
    plan = verified if checked else basic
    high = False
    losses = [0, 0]
    first = {}
    count = 0
    for slot in range(24):
        row = rows.pop(0)
        seq, peer, route, retries, rtt = map(int, row[1:])
        if (row[0] != "cut_probe" or seq != slot + 5 or peer != ((slot % 2) ^ (order == "y-first"))
                or retries < 0 or not 0 <= rtt <= 500):
            raise ValueError(f"{label} invalid wired probe {row}")
        accepted = mode != "ingress"
        delivered = (mode == "burst" or (mode == "partial" and peer == 1)
                     or (high and mode in ("forward", "combined", "detect")))
        if route != (int(high) if accepted else 2) or bool(rtt) != delivered:
            raise ValueError(f"{label} unexpected forwarding {row}")
        losses[peer] = losses[peer] + 1 if accepted and not rtt else 0
        if delivered:
            first.setdefault(peer, slot * 500 + rtt)
            count += 1
        if slot < 12 and slot % 3 == 2:
            i = slot // 3
            mask = {"partial": 2, "silent": 0}.get(mode, 3) if checked and i % 2 else 0
            if rows.pop(0) != ["witness", str(i), *map(str, losses), str(mask)]:
                raise ValueError(f"{label} peer evidence mismatch in round {i}")
            if rows.pop(0) != ["monitor", str(i), mesh[i], plan[i]]:
                raise ValueError(f"{label} decision mismatch in round {i}")
            high = plan[i] == "1"
    return count, max(first.values()) if len(first) == 2 else 0


def sweep(build, seeds):
    with ThreadPoolExecutor(max_workers=4) as pool:
        for mode in CASES:
            for checked in (False, True):
                jobs = [pool.submit(trial, build, seed, order, mode, checked)
                        for seed in seeds for order in ("x-first", "y-first")]
                counts, both = zip(*(job.result() for job in jobs))
                print(mode, "checked" if checked else "witness",
                      "timely", sum(counts), "/", len(jobs) * 24,
                      "both replied ms", (min(both), max(both)) if any(both) else "never", flush=True)
    print(f"PASS  {len(seeds)} seeds, both orders, seven paired forwarding and peer controls")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    sweep(args.build, range(1, 101) if args.sweep else (1, 4, 21, 62))
