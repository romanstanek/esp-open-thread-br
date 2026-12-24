"""Measure delayed survivor promotion and false alarms from missing mesh echoes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess

# Mesh replies and B's high preference at the end of each 1.5-second round.
EXPECTED = {
    "observe": ("0000", "0000"),
    "detect": ("0000", "0111"),
    "healthy": ("1111", "0000"),
    "isolated": ("0101", "0000"),
    "burst": ("0011", "0100"),
}


def trial(build, seed, order, mode):
    proc = subprocess.run([build / "openbr-stop-path", "--mesh-load", "monitor", mode, order],
                          env=dict(os.environ, OT_NEXUS_SEED=str(seed)), timeout=30,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines = proc.stdout.splitlines()
    rows = [line.split() for line in lines if line.startswith(("cut_", "monitor", "late ", "offline "))]
    label = f"{seed=} {order=} {mode=}"
    if proc.returncode or len(rows) < 29 or rows[-1] != lines[-1].split():
        raise ValueError(f"{label} incomplete run {proc.stdout[-600:]}")
    down = mode in ("observe", "detect")
    end = rows.pop()
    if down:
        if len(end) != 3 or end[:2] != ["cut_restored", "32"] or not 0 < int(end[2]) <= 210000:
            raise ValueError(f"{label} invalid restoration {end}")
    elif end != ["monitor_healthy", "32"]:
        raise ValueError(f"{label} missing healthy baseline")
    mesh, promotion = EXPECTED[mode]
    high = False
    missing, times = set(), []
    for slot in range(24):
        row = rows.pop(0)
        seq, peer, route, retries, rtt = map(int, row[1:])
        if (row[0] != "cut_probe" or seq != slot + 5 or peer != ((slot % 2) ^ (order == "y-first"))
                or route not in (0, 1, 2) or retries < 0 or not 0 <= rtt <= 500):
            raise ValueError(f"{label} invalid probe {row}")
        if (route == 1) != high or bool(rtt) != (high or not down):
            raise ValueError(f"{label} unexpected selection or delivery {row}")
        if route == 2:
            missing.add(seq)
        if rtt:
            times.append(slot * 500 + rtt)
        if slot < 12 and slot % 3 == 2:
            i = slot // 3
            if rows.pop(0) != ["monitor", str(i), mesh[i], promotion[i]]:
                raise ValueError(f"{label} unexpected monitor decision at round {i}")
            high = promotion[i] == "1"
    late, replies, offline = set(), [], set()
    for row in rows:
        if row[0] == "offline":
            seq, elapsed = map(int, row[1:])
            if mode != "observe" or not 5 <= seq <= 28 or seq in offline or elapsed < 0:
                raise ValueError(f"{label} unexpected offline rejection {row}")
            offline.add(seq)
            continue
        seq, request, reply = map(int, row[1:])
        if (mode != "observe" or row[0] != "late" or not 5 <= seq <= 28 or seq in late
                or (seq in missing) != (request > 500) or request <= 0 or max(request, reply) <= 500
                or (reply and reply <= request)):
            raise ValueError(f"{label} invalid late packet {row}")
        late.add(seq)
        if reply:
            if seq in offline:
                raise ValueError(f"{label} duplicate return {seq}")
            replies.append((reply, (seq - 5) * 500 + reply))
    if (mode, seed, order) == ("observe", 62, "x-first"):
        if offline != {27} or 27 not in late or not replies:
            raise ValueError(f"{label} lost reboot rejection or delayed survivor reply")
    return len(times), times[1] if times else 0, len(missing), len(missing & late), replies, len(offline)


def sweep(build, seeds):
    with ThreadPoolExecutor(max_workers=4) as pool:
        for mode in EXPECTED:
            jobs = [pool.submit(trial, build, seed, order, mode)
                    for seed in seeds for order in ("x-first", "y-first")]
            counts, both, missed, delayed, late, offline = zip(*(job.result() for job in jobs))
            replies = [pair for run in late for pair in run]
            print(mode, "timely", sum(counts), "/", 24 * len(jobs),
                  "both replied ms", (min(both), max(both)) if any(both) else "never on time",
                  "requests missing at deadline / later reached", sum(missed), sum(delayed),
                  "late replies / after power return", len(replies), sum(t > 12000 for _, t in replies),
                  "rejected on reboot", sum(offline), "max late RTT ms", max((rtt for rtt, _ in replies), default=0), flush=True)
    print(f"PASS  {len(seeds)} seeds, two peer orders, delayed promotion and healthy false alarm controls")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    sweep(args.build, range(1, 101) if args.sweep else (1, 4, 21, 62))
