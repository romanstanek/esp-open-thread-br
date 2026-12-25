"""Pair Nexus standby recoveries by seed while varying probe timing and reservation age."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from itertools import product
import os
from pathlib import Path
from statistics import median
import subprocess

from mlr_recovery import check
from mlr_links import deadline_summary, link_summary

AGES = (30000, 60000, 90000)
OFFSETS = ((1000, 1000), (500, 3000), (3000, 500), (4500, 4500))


def trial(build, age, offsets, seed, adaptive=False):
    mode = "adaptive-phase" if adaptive else "periodic-phase"
    phase = (age, *offsets)
    args = [str(n) for n in phase]
    directory = build / ("mlr-adaptive" if adaptive else "mlr-phase") / "-".join(args)
    directory.mkdir(parents=True, exist_ok=True)
    log = directory / f"{seed}.log"
    with log.open("w") as stream:
        try:
            result = subprocess.run([build / "openbr-mlr", "--" + mode, *args],
                                    env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                    stdout=stream, stderr=subprocess.STDOUT, timeout=30)
        except subprocess.TimeoutExpired:
            raise SystemExit(f"Nexus phase timeout, see {log}") from None
    if result.returncode:
        raise SystemExit(f"Nexus phase failure, see {log}")
    row = check(log, mode, phase=phase)
    prefix = log.read_text().split("adaptive age=" if adaptive else "phase age=", 1)[0]
    if "alternate registration observed by " not in prefix:
        raise SystemExit(f"Missing setup in {log}")
    return prefix, row


def summarize(age, offsets, rows, baseline):
    label = f"age={age} offsets={offsets[0]},{offsets[1]}"
    gains = sum(row["automatic"] and not base["automatic"] for row, base in zip(rows, baseline))
    losses = sum(base["automatic"] and not row["automatic"] for row, base in zip(rows, baseline))
    automatic = sum(row["automatic"] for row in rows)
    print(f"{label} automatic={automatic} rearmed={len(rows)-automatic} "
          f"to_auto={gains} to_rearm={losses} {deadline_summary(rows, age)}", flush=True)
    print(f"{label} median_ms {link_summary(rows)}")
    for outcome in (True, False):
        matched = [row for row in rows if row["automatic"] == outcome]
        if not matched:
            continue
        fields = []
        for field in ("primary", "registration", "ready", "delivery", "router_return", "post_return_receipt"):
            values = [row[field] for row in matched]
            fields.append(f"{field}={min(values)}/{median(values)}/{max(values)}")
        print(f"{label} automatic={outcome} min/median/max_ms", *fields, flush=True)


def paired_summary(age, fixed, adaptive):
    """Compare actual child receipt separately from permission at enqueue."""
    pairs = list(zip(fixed, adaptive, strict=True))
    change = [b["delivery"] - a["delivery"] for a, b in pairs]
    deadline = 300000 - age
    return dict(fixed=sum(a["automatic"] for a in fixed),
                adaptive=sum(b["automatic"] for b in adaptive),
                to_auto=sum(not a["automatic"] and b["automatic"] for a, b in pairs),
                to_rearm=sum(a["automatic"] and not b["automatic"] for a, b in pairs),
                fixed_before_expiry=sum(a["delivery"] < deadline for a in fixed),
                adaptive_before_expiry=sum(b["delivery"] < deadline for b in adaptive),
                faster=sum(d < 0 for d in change), slower=sum(d > 0 for d in change),
                delivery_delta_ms=f"{min(change)}/{median(change)}/{max(change)}")


def compare_retries(age, offsets, fixed, adaptive):
    summary = paired_summary(age, fixed, adaptive)
    print(f"retry age={age} offsets={offsets[0]},{offsets[1]}",
          *(f"{key}={value}" for key, value in summary.items()),
          deadline_summary(adaptive, age), flush=True)


def run(build, seeds):
    if seeds < 1:
        raise SystemExit("Specify a positive seed count")
    setup = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for age, offsets in product(AGES, OFFSETS):
            rows, adaptive = [], []
            for fast, results in ((False, rows), (True, adaptive)):
                jobs = [pool.submit(trial, build, age, offsets, seed, fast) for seed in range(1, seeds + 1)]
                for seed, job in enumerate(jobs, 1):
                    prefix, row = job.result()
                    if setup.setdefault(seed, prefix) != prefix:
                        raise SystemExit(f"Unmatched setup for seed {seed}, age {age}, offsets {offsets}")
                    results.append(row)
            compare_retries(age, offsets, rows, adaptive)
            if offsets == OFFSETS[0]:
                baseline = rows
            summarize(age, offsets, rows, baseline)
    print(f"PASS  {seeds * len(AGES) * len(OFFSETS)} matched Nexus fixed and adaptive phase pairs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--seeds", type=int, default=2)
    args = parser.parse_args()
    run(args.build.resolve(), args.seeds)
