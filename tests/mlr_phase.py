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


def trial(build, age, offsets, seed):
    phase = (age, *offsets)
    args = [str(n) for n in phase]
    directory = build / "mlr-phase" / "-".join(args)
    directory.mkdir(parents=True, exist_ok=True)
    log = directory / f"{seed}.log"
    with log.open("w") as stream:
        try:
            result = subprocess.run([build / "openbr-mlr", "--periodic-phase", *args],
                                    env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                    stdout=stream, stderr=subprocess.STDOUT, timeout=30)
        except subprocess.TimeoutExpired:
            raise SystemExit(f"Nexus phase timeout, see {log}") from None
    if result.returncode:
        raise SystemExit(f"Nexus phase failure, see {log}")
    row = check(log, "periodic-phase", phase=phase)
    prefix = log.read_text().split("phase age=", 1)[0]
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


def run(build, seeds):
    if seeds < 1:
        raise SystemExit("Specify a positive seed count")
    setup = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for age, offsets in product(AGES, OFFSETS):
            jobs = [pool.submit(trial, build, age, offsets, seed) for seed in range(1, seeds + 1)]
            rows = []
            for seed, job in enumerate(jobs, 1):
                prefix, row = job.result()
                if setup.setdefault(seed, prefix) != prefix:
                    raise SystemExit(f"Unmatched setup for seed {seed}, age {age}, offsets {offsets}")
                rows.append(row)
            if offsets == OFFSETS[0]:
                baseline = rows
            summarize(age, offsets, rows, baseline)
    print(f"PASS  {seeds * len(AGES) * len(OFFSETS)} matched Nexus periodic phase trials")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--seeds", type=int, default=2)
    args = parser.parse_args()
    run(args.build.resolve(), args.seeds)
