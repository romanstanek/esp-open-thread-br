"""Compare full-size overlapping and sequential peer probes across a staged handoff."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
from statistics import median
import subprocess

PHASES = ("baseline", "split", "steered", "stopped", "restored", "reverse")
ROUTES = ("AA", "AA", "BB", "BB", None, "AA")


def trial(build, seed, order, delay, mode):
    command = [build / "openbr-stop-path", f"--paired-{mode}", order, str(delay)]
    result = subprocess.run(command, env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                            capture_output=True, text=True, timeout=30)
    lines = [line for line in result.stdout.splitlines() if line.startswith("mtu ")]
    if (result.returncode or len(lines) != 3 * len(PHASES)
            or "PASS  paired MTU probes through staged handoff" not in result.stdout.splitlines()):
        raise ValueError(f"{mode} seed {seed} {order} {delay}: {result.stderr[-500:]}")
    rows = []
    phases, routes = list(PHASES), list(ROUTES)
    if mode != "stop":
        phases[3] = "held"
    if mode == "equal":
        phases[2] = "equal"
        routes[2:4] = ["AA", "AA"]
    for index, line in enumerate(lines):
        phase, seq = divmod(index, 3)
        match = re.fullmatch(rf"mtu phase={phases[phase]} seq={seq} first_us=(\d+) second_us=(\d+) "
                             r"overlap_us=(\d+) returns=([AB]{2})", line)
        if not match or routes[phase] and match[4] != routes[phase]:
            raise ValueError(line)
        first, second, overlap = map(int, match.groups()[:3])
        if not (0 < first < 1000000 and 0 < second < 1000000
                and overlap == max(0, min(first - delay * 1000, second))):
            raise ValueError(line)
        if (delay < 1000) != (overlap > 0):
            raise ValueError(f"unexpected overlap at {delay} ms: {line}")
        rows.append((first, second, overlap, match[4]))
    return rows


def compare(build, count):
    offsets = (3000, 5, 68)

    def run(job):
        results = {}
        for delay in offsets:
            stop = trial(build, *job, delay, "stop")
            held = trial(build, *job, delay, "rollback")
            equal = trial(build, *job, delay, "equal")
            if stop[:9] != held[:9] or stop[:6] != equal[:6]:
                raise ValueError(f"unmatched pre-stop trials {job} delay {delay}")
            results[delay] = stop
            results[delay, "rollback"] = held
            results[delay, "equal"] = equal
        return results

    jobs = [(seed, order) for seed in range(1, count + 1) for order in ("x-first", "y-first")]
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(pool.map(run, jobs))
    for i, phase in enumerate(PHASES):
        for delay in offsets:
            pairs = [(run[delay][j], run[3000][j]) for run in runs for j in range(i * 3, i * 3 + 3)]
            changes = [a[k] - b[k] for a, b in pairs for k in (0, 1)]
            print(phase, delay, "returns", dict(Counter(a[3] for a, _ in pairs)),
                  "overlap", sum(a[2] > 0 for a, _ in pairs),
                  "later_slower", sum(a[1] > a[0] for a, _ in pairs),
                  "median_change_us", median(changes), "max_us", max(max(a[:2]) for a, _ in pairs))
    restored = PHASES.index("restored") * 3
    for delay in offsets:
        paths = Counter((r[delay][i][3], r[delay, "rollback"][i][3], r[delay, "equal"][i][3])
                        for r in runs for i in range(restored, restored + 3))
        print("restored stop / rollback / equal", delay, dict(paths))
    print(f"PASS  paired MTU handoff and restoration, {count} seeds, both peer orders and three offsets")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    compare(args.build, 100 if args.sweep else 5)
