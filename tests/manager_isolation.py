"""Matched temporary radio outages with the original leader powered throughout."""
from concurrent.futures import ThreadPoolExecutor
import os
import re
from pathlib import Path
from statistics import median
import subprocess
import sys

GAPS = (0, 15, 45, 75)
TIMEOUTS = (120, 60, 30)


# Known negative controls for the pinned SDK. Never count these as merges.
STALL_SEEDS = {50, 63, 79, 84, 91}
# Manually selecting A's own prefix also triggers a burst 3650 ms
# after restoration on seed 67. Automatic selection completes that run.
CUSTOM_STALLS = {"own": STALL_SEEDS | {67}, "shared": set()}


def check_burst(lines, tick, log):
    samples = [{k: int(v) for k, v in (token.split("=") for token in line.split()[1:])}
               for line in lines if line.startswith(f"burst tick_ms={tick} ")]
    if len(samples) != 8:
        raise RuntimeError(f"incomplete notification burst: {log}")
    first = samples[0]
    for i, sample in enumerate(samples):
        local = first["local_favored"] ^ (i % 2)
        if (sample["count"] != 16 + i or sample["version"] != (first["version"] + i) % 256
                or sample["role"] != 4 or sample["partition"] != first["partition"]
                or local not in (0, 1) or sample["local_favored"] != local or sample["local_published"] != local):
            raise RuntimeError(f"unexpected OMR publication sequence: {log}")


def matched(build, seed):
    rows = {}
    control = None
    promotion = None
    scenarios = [(gap, timeout, None) for gap in GAPS for timeout in TIMEOUTS]
    for gap, timeout, mode in scenarios + [(45, 30, "own"), (45, 30, "shared")]:
        key = mode or (gap, timeout)
        suffix = f"-{mode}" if mode else ""
        extra = ["--leader-omr", mode] if mode else []
        log = build / "manager-isolation" / f"{seed}-{gap}-{timeout}{suffix}.log"
        with log.open("w") as stream:
            proc = subprocess.run([build / "openbr-manager-wire", "--settle-ms", "10",
                                   "--network-id-timeout", str(timeout), "--isolate-s", str(gap), *extra],
                                  env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                  stdout=stream, stderr=subprocess.STDOUT, timeout=30)
        lines = log.read_text().splitlines()
        initial = [line for line in lines if line.startswith("manager initial ")]
        result = [line for line in lines if line.startswith("isolation ")]
        start = [line for line in lines if line.startswith("start ")]
        if len(start) != 1 or len(initial) != 1:
            raise RuntimeError(f"missing pre-cut state: {log}")
        timing = dict(token.split("=") for token in start[0].split()[1:])
        before = initial[0], timing["age_s"], timing["tick_ms"]
        if control is None:
            control = before
        if before != control or (int(timing["gap_s"]), int(timing["timeout_s"])) != (gap, timeout):
            raise RuntimeError(f"unmatched isolation trial: {log}")
        if (gap, timeout) == (45, 30):
            observed = [line for line in lines if line.startswith("promotion ")]
            if mode is None:
                promotion = observed
            if (len(observed) != 1 or observed != promotion
                    or (mode and lines.count(f"leader_omr={mode}") != 1)):
                raise RuntimeError(f"unmatched pre-restoration promotion: {log}")
        if proc.returncode == 3:
            stall = re.fullmatch(r"stall node=B tick_ms=(\d+) netdata=1024", lines[-1])
            promotions = [int(m[1]) for line in lines
                          if (m := re.fullmatch(r"promotion ms=(\d+) original=1", line))]
            if (not stall or result or int(stall[1]) <= int(timing["tick_ms"]) + gap * 1000
                    or len(promotions) != 1 or not 0 < promotions[0] <= gap * 1000):
                raise RuntimeError(f"unexpected notification storm: {log}")
            check_burst(lines, stall[1], log)
            rows[key] = None
            continue
        if proc.returncode or len(result) != 1:
            raise RuntimeError(f"incomplete isolation trial: {log}")
        row = {k: int(v) for k, v in (token.split("=") for token in result[0].split()[1:])}
        if row["age_s"] != int(timing["age_s"]) or row["gap_s"] != gap or row["timeout_s"] != timeout:
            raise RuntimeError(f"unmatched isolation trial: {log}")
        rows[key] = row
    return rows


def main(build):
    (build / "manager-isolation").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        trials = list(pool.map(lambda seed: matched(build, seed), range(1, 101)))
    failed = []
    for gap in GAPS:
        for timeout in TIMEOUTS:
            group = {seed: trial[gap, timeout] for seed, trial in enumerate(trials, 1)}
            stalls = {seed for seed, row in group.items() if row is None}
            expected = STALL_SEEDS if (gap, timeout) == (45, 30) else set()
            if stalls != expected:
                failed.append((sorted(stalls), gap, timeout))
            rows = [row for row in group.values() if row is not None]
            if not rows:
                raise RuntimeError(f"all trials stalled for {gap=} {timeout=}")
            overlap = [r["overlap_ms"] for r in rows if r["overlap_ms"]]
            stable = [240000 - r["stable_ms"] for r in rows]
            print(f"gap_s={gap} timeout_s={timeout} completed={len(rows)} stalled={sorted(stalls)} "
                  f"attach={sum(bool(r['attach_ms']) for r in rows)} "
                  f"promoted={sum(bool(r['promoted_ms']) for r in rows)} "
                  f"dual={len(overlap)} overlap_ms_median={median(overlap) if overlap else 0} "
                  f"overlap_ms_max={max(overlap, default=0)} stable_after_ms_max={max(stable)} "
                  f"original={sum(r['original'] for r in rows)}")
            for seed, row in group.items():
                if row is None:
                    continue
                if row["stable_ms"] < 30000 or (gap == 0 and (
                        row["stable_ms"] != 240000 or row["attach_ms"] or row["promoted_ms"]
                        or row["overlap_ms"] or not row["original"])):
                    failed.append((seed, gap, timeout))
    for mode in ("own", "shared"):
        rows = [trial[mode] for trial in trials]
        stalls = {seed for seed, row in enumerate(rows, 1) if row is None}
        stable = [240000 - row["stable_ms"] for row in rows if row is not None]
        print(f"leader_omr={mode} completed={len(stable)} stalled={sorted(stalls)} "
              f"stable_after_ms_max={max(stable, default=None)}")
        if stalls != CUSTOM_STALLS[mode] or max(stable) > 210000:
            failed.append((sorted(stalls), mode))
    if failed:
        raise RuntimeError(f"unexpected stall set, unstable partition or failed control (seed,gap,timeout): {failed}")
    print("PASS  reproduced failed recoveries (automatic 5, own 6, shared 0)")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
