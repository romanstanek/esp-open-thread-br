"""Exercise the peer's full-sized lwIP replies over timed Nexus and the ESP transmit queue."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
from statistics import median
import subprocess


def trial(job):
    build, seed, mode = job
    result = subprocess.run([build / "openbr-wired-echo", "--mesh-load", "same", "serial", "b-first"],
                            env=dict(os.environ, OT_NEXUS_SEED=str(seed), WIRED_ECHO=mode),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30)
    rows = [line for line in result.stdout.splitlines() if line.startswith(("wired_echo ", "echo_queue "))]
    expected = "peer_mask=2 rx_errors=1" if mode in ("delay", "discard") else "peer_mask=3 rx_errors=0"
    match = re.fullmatch(rf"wired_echo mode={mode} {expected} first_us=(\d+) second_us=(\d+)", rows[0]) if rows else None
    if result.returncode or not match or rows[1:] != ["echo_queue total=0 entries=-"]:
        raise ValueError(f"{seed=} {mode=} missing wired echo evidence: {result.stdout[-500:]}")
    first, second = map(int, match.groups())
    if not (0 < second <= 1000000 and
            (first == 0 if mode in ("reject", "delay", "discard") else
             1000000 < first < 1000000 + second if mode == "stall" else 0 < first <= 1000000)):
        raise ValueError(f"{seed=} inconsistent reply timing: {rows}")
    return first, second


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--seeds", type=int, choices=range(1, 101), default=10, metavar="1..100")
    args = parser.parse_args()
    pairs = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for mode in ("clean", "reject", "stall", "delay", "discard"):
            jobs = ((args.build.resolve(), seed, mode) for seed in range(1, args.seeds + 1))
            pairs[mode] = list(pool.map(trial, jobs))
            for label, values in zip(("first", "second"), zip(*pairs[mode])):
                print(f"{mode} {label}_us min/median/max={min(values)}/{median(values)}/{max(values)}")
    # Keep seed order. A similar overall range need not mean identical
    # individual return times on the two paths.
    equal = sum(a == b == c for a, b, c in zip(pairs["delay"], pairs["reject"], pairs["discard"]))
    print(f"matching reply loss and second RTT across delay, rejection and discard: {equal}/{args.seeds}")
    if equal != args.seeds:
        raise ValueError("paired return timing changed under the pinned radio model")
    print(f"PASS  {args.seeds*5} full-size wired pairs through peer lwIP and ESP queue with IP counter checks")
