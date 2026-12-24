"""Pair two-sender Nexus MLR standby trials by seed at fixed reservation age."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from statistics import median
import subprocess

from mlr_links import deadline_summary, link_summary
from mlr_recovery import CADENCES, check, reservation_age

LIVE = {"healthy": "sent=22,22 received=22,22",
        "brief": "sent=22,24 received=22,22",
        "sustained": "sent=22,22 received=22,18",
        "both": "sent=22,22 received=18,18"}


def launch(build, option, args, seed):
    directory = build / "mlr-cadence" / "-".join(args)
    directory.mkdir(parents=True, exist_ok=True)
    log = directory / f"{seed}.log"
    with log.open("w") as stream:
        try:
            result = subprocess.run([build / "openbr-mlr", option, *args],
                                    env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                    stdout=stream, stderr=subprocess.STDOUT, timeout=30)
        except subprocess.TimeoutExpired:
            raise SystemExit(f"Nexus cadence timeout, see {log}") from None
    if result.returncode:
        raise SystemExit(f"Nexus cadence failure, see {log}")
    return log


def trial(build, cadence, seed):
    log = launch(build, "--cadence", [str(ms) for ms in cadence], seed)
    row = check(log, "cadence", cadence=cadence)
    setup = log.read_text().split("cadence period=", 1)[0]
    if "alternate registration observed by " not in setup:
        raise SystemExit(f"Missing setup in {log}")
    return setup, row


def powered(build, mode, seed, setup):
    log = launch(build, "--cadence-live", [mode], seed)
    expected = [f"cadence_live mode={mode} {LIVE[mode]}",
                "PASS  live primary retained during probe control"]
    if log.read_text().splitlines() != setup.splitlines() + expected:
        raise SystemExit(f"Unmatched setup or invalid powered control in {log}")


def summarize(cadence, rows, prior):
    def bounds(group, field):
        values = [row[field] for row in group]
        return f"{field}={min(values)}/{median(values)}/{max(values)}"

    label = f"period={cadence[0]} retry={cadence[1]}"
    automatic = sum(row["automatic"] for row in rows)
    print(f"{label} automatic={automatic} rearmed={len(rows)-automatic} "
          f"{deadline_summary(rows, reservation_age('cadence'))}")
    # The final comparison holds retry timing fixed and varies only
    # the probe traffic before the power cut.
    for (period, retry), baseline in prior.items():
        pairs = list(zip(baseline, rows))
        gains = sum(not a["automatic"] and b["automatic"] for a, b in pairs)
        losses = sum(a["automatic"] and not b["automatic"] for a, b in pairs)
        delta = median(b["delivery"] - a["delivery"] for a, b in pairs)
        print(f"{label} vs={period}/{retry} to_auto={gains} to_rearm={losses} "
              f"median_delivery_delta_ms={delta}")
    print(f"{label} median_ms {link_summary(rows)}")
    print(f"{label} min/median/max_ms", bounds(rows, "via_until"), bounds(rows, "after_via"))
    for outcome in (True, False):
        matched = [row for row in rows if row["automatic"] == outcome]
        if not matched:
            continue
        fields = ("primary", "registration", "ready", "delivery", "router_return", "post_return_receipt")
        print(f"{label} automatic={outcome} min/median/max_ms",
              *(bounds(matched, field) for field in fields), flush=True)


def run(build, seeds):
    if seeds < 1:
        raise SystemExit("Specify a positive seed count")
    setup, prior = {}, {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for cadence in CADENCES:
            jobs = [pool.submit(trial, build, cadence, seed) for seed in range(1, seeds + 1)]
            rows = []
            for seed, job in enumerate(jobs, 1):
                prefix, row = job.result()
                if setup.setdefault(seed, prefix) != prefix:
                    raise SystemExit(f"Unmatched setup for seed {seed}, cadence {cadence}")
                rows.append(row)
            summarize(cadence, rows, prior)
            prior[cadence] = rows
        for mode, counts in LIVE.items():
            jobs = [pool.submit(powered, build, mode, seed, prefix) for seed, prefix in setup.items()]
            for job in jobs:
                job.result()
            print(f"cadence_live mode={mode} {counts} retained={seeds}", flush=True)
    print(f"PASS  {seeds * len(CADENCES)} matched Nexus cadence trials and {seeds * len(LIVE)} powered controls")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--seeds", type=int, default=2)
    args = parser.parse_args()
    run(args.build.resolve(), args.seeds)
