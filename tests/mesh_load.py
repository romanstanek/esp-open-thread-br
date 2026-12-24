"""Pair wired echo traffic with two timed Thread probes per 30-second round."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
from statistics import median
import subprocess


def trial(build, seed, path, mode, order):
    result = subprocess.run([build / "openbr-stop-path", "--mesh-load", path, mode, order],
                            env=dict(os.environ, OT_NEXUS_SEED=str(seed)), timeout=30,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    rows = [line for line in result.stdout.splitlines() if line.startswith("load_")]
    shifts = [row for row in rows if row.startswith("load_shift ")]
    rows = [row for row in rows if not row.startswith("load_shift ")]
    wired = 0 if mode == "idle" else 44 if path == "handoff" else 40
    expected = f"load_result {path} {mode} {order} wired={wired}"
    end = re.fullmatch(expected + r" retries=(\d+) cca=(\d+) expired=(\d+)", rows[-1]) if rows else None
    if result.returncode or len(rows) != 11 or not end or rows[-1] != result.stdout.splitlines()[-1]:
        raise ValueError(f"{seed=} {path=} {mode=} {order=} {result.stdout[-500:]}")
    timings = []
    for index, line in enumerate(rows[:-1]):
        match = re.fullmatch(rf"load_round {index} (\d+) (\d+)", line)
        if not match or max(map(int, match.groups())) > 1000:
            raise ValueError(f"{seed=} invalid mesh timing {line}")
        timings.append(tuple(map(int, match.groups())))
    settled = []
    rounds = [3, 7] if path == "handoff" else []
    if len(shifts) != len(rounds):
        raise ValueError("missing or extra handoff")
    for index, line in zip(rounds, shifts):
        match = re.fullmatch(rf"load_shift {index} (\d+) (\d+) (\d+) (\d+) (\d+)", line)
        if not match or not 100 <= int(match[1]) <= 23000 or int(match[1]) % 100:
            raise ValueError(f"invalid return selection timing {line}")
        if int(match[2]) + int(match[3]) > 100:
            raise ValueError("inconsistent peer selection counts")
        for value in map(int, match.groups()[3:]):
            if not (value == 0 if mode == "idle" else 0 < value <= 1000):
                raise ValueError("unexpected handoff packet latency")
        settled.append(tuple(map(int, match.groups())))
    return timings, tuple(map(int, end.groups())), settled


def compare(build, seeds):
    with ThreadPoolExecutor(max_workers=4) as pool:
        for order in ("b-first", "a-first"):
            for path in ("same", "split", "handoff"):
                for mode in ("idle", "serial", "after", "overlap"):
                    # With no traffic, the choice of ingress has no effect.
                    if path == "split" and mode == "idle":
                        continue
                    rows = list(pool.map(lambda seed: trial(build, seed, path, mode, order), seeds))
                    times = [pair for rounds, _, _ in rows for pair in rounds]
                    first, second = zip(*times)
                    if mode == "idle":
                        idle = first
                    if mode == "serial":
                        serial = first
                    counters = [sum(values) for values in zip(*(counts for _, counts, _ in rows))]
                    print(order, path, mode,
                          "first ms median/max", median(first), max(first),
                          "second", median(second), max(second),
                          "MAC retries/CCA failures/expired", *counters, flush=True)
                    if path == "handoff":
                        for direction, changes in zip(("out", "back"), zip(*(row[2] for row in rows))):
                            delays, split, early, first_rtt, second_rtt = zip(*changes)
                            print(direction, "both selected from promotion ms median/max", median(delays), max(delays),
                                  "by demotion", sum(d <= 10000 for d in delays),
                                  "split samples", sum(split), "both moved samples", sum(early),
                                  "max wired RTT ms", max(first_rtt), max(second_rtt))
                    # Same seed and round, alternating final 8/1232-byte payload.
                    # The after-reply control has a variable first probe offset.
                    if mode in ("serial", "overlap"):
                        control = serial if mode == "overlap" else idle
                        delta = [x - y for x, y in zip(first, control)]
                        print(mode, "minus", "serial" if mode == "overlap" else "idle",
                              "median ms (8/1232)", median(delta[::2]), median(delta[1::2]))
    print(f"PASS  {len(seeds)} seeds, four Thread nodes, same, split and restored paths, both mesh probe orders")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    compare(args.build, range(1, 101) if args.sweep else (1, 4, 16))
