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
    held = mode in ("stall", "defer")
    if not (0 < second <= 1000000 and
            (first == 0 if mode in ("reject", "delay", "discard") else
             1000000 < first < 1000000 + second if held else 0 < first <= 1000000)):
        raise ValueError(f"{seed=} inconsistent reply timing: {rows}")
    queue = [line for line in result.stdout.splitlines() if line.startswith("wired_queue ")]
    if len(queue) != (2 if held else 0):
        raise ValueError(f"{seed=} {mode=} unexpected queue evidence")
    service = []
    for seq, line in enumerate(queue, 1):
        wakes = seq - int(mode == "stall")
        output = 1280 if wakes else 0
        match = re.fullmatch(rf"wired_queue seq={seq} output={output} depth={seq} wakes={wakes} at_us=(\d+)", line)
        if not match or not 0 < int(match[1]) <= 500000:
            raise ValueError(f"{seed=} {mode=} inconsistent queue evidence: {line}")
        service.append(int(match[1]))
    if held and first <= 1000000 + service[1]:
        raise ValueError(f"{seed=} {mode=} reply before queue drain")
    return first, second, *service


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--seeds", type=int, choices=range(1, 101), default=10, metavar="1..100")
    args = parser.parse_args()
    pairs = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for mode in ("clean", "reject", "stall", "defer", "delay", "discard"):
            jobs = ((args.build.resolve(), seed, mode) for seed in range(1, args.seeds + 1))
            pairs[mode] = list(pool.map(trial, jobs))
            for label, values in zip(("first", "second", "first_enqueue", "second_drain"), zip(*pairs[mode])):
                print(f"{mode} {label}_us min/median/max={min(values)}/{median(values)}/{max(values)}")
    # Keep seed order. A similar overall range need not mean identical
    # individual return times on the two paths.
    equal = sum(a == b == c for a, b, c in zip(pairs["delay"], pairs["reject"], pairs["discard"]))
    print(f"matching reply loss and second RTT across delay, rejection and discard: {equal}/{args.seeds}")
    if equal != args.seeds:
        raise ValueError("paired return timing changed under the pinned radio model")
    matched = sum(a == b for a, b in zip(pairs["stall"], pairs["defer"]))
    print(f"matching queue and reply timing across missed wake and deferred service: {matched}/{args.seeds}")
    if matched != args.seeds:
        raise ValueError("paired queue or return timing changed under the pinned radio model")
    print(f"PASS  {args.seeds*len(pairs)} full-size wired pairs through peer lwIP and ESP queue with IP counter checks")
