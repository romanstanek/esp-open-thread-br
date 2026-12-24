"""Measure one NEW-address echo per Nexus process across sleepy poll settings."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import product
import os
from pathlib import Path
import re
import subprocess
from typing import NamedTuple


class Observation(NamedTuple):
    outcome: str
    installed: int
    state: str
    favored: int
    reply: int


def trial(args):
    build, poll, offset, seed, high, phase = args
    mode = "cable-high-wired" if high else "cable-wired"
    directory = build / f"poll-{poll}-{offset}-{mode}"
    options = []
    if phase is not None:
        directory = directory.with_name(f"{directory.name}-phase-{phase}")
        options = ["--phase-ms", str(phase)]
    directory.mkdir(exist_ok=True)
    log = directory / f"{seed}.log"
    with log.open("w") as out:
        run = subprocess.run([build / "openbr-renumber", "--radio-only", "--" + mode,
                              "--offset-ms", str(offset), "--poll-ms", str(poll), *options],
                             env=dict(os.environ, OT_NEXUS_SEED=str(seed)), stdout=out,
                             stderr=subprocess.STDOUT, timeout=30)
    lines = log.read_text().splitlines()

    def one(pattern):
        matches = [m for line in lines if (m := re.fullmatch(pattern, line))]
        if len(matches) != 1:
            raise ValueError(f"Missing or repeated {pattern} in {log}")
        return matches[0].groups()

    if run.returncode:
        raise ValueError(f"Nexus failed, see {log}")
    one("PASS  cable")
    one(f"external_poll_ms={poll}")
    winner, reply = map(int, one(r"crossing ms winner_on_b=(\d+) reply_at=(\d+)"))
    sample = phase or 0
    favored = int(one(rf"phase_ms={sample} favored_on_b=(\d+)")[0])
    if winner != favored + (sample - favored) % 500:
        raise ValueError(f"B did not install the prefix at the first refresh in {log}")
    outcome, = one(f"offset_ms={offset} outcome=(.*)")
    # The timestamp alone cannot order a reply and refresh in the same ms.
    before = one("replied_before_switch=([01])")[0] == "1"
    sent = 60000 + offset
    if high and sent >= winner:
        expected, wire = "ingress-drop", "accepted=0 return=- emitted=0 delay=0"
        valid = reply == 0
    elif high and not before:
        expected, wire = "reply-drop", "accepted=1 return=B emitted=0 delay=0"
        valid = reply >= winner
    else:
        expected, wire = "delivered", f"accepted=1 return=B emitted=1 delay={reply-sent}"
        valid = reply >= sent and (not high or reply <= winner)
    one("wired id=4 via=B attempted=1 " + wire)
    if high and sample == 0 and seed == 86 and poll == 1000 and offset == 400:
        if reply != winner or before or outcome != "reply-drop":
            raise ValueError(f"Lost same-ms callback ordering regression in {log}")
    if not valid or outcome != expected:
        raise ValueError(f"Timing and forwarding disagree in {log}")
    state, = one("probe_new=(preferred|deprecated)")
    return Observation(outcome, winner, state, favored, reply)


def phases(pool, build, seeds):
    # Group by seed so each clock shift has its own phase-zero control.
    for poll, offset in product((250, 1000), (0, 400)):
        counts = {phase: Counter() for phase in range(0, 500, 100)}
        jobs = product([build], [poll], [offset], seeds, (False, True), counts)
        results = iter(pool.map(trial, jobs))
        for seed, high in product(seeds, (False, True)):
            group = {phase: next(results) for phase in counts}
            baseline = group[0]
            for phase, row in group.items():
                if ((row.state, row.favored) != (baseline.state, baseline.favored) or
                        (row.reply and row.reply != baseline.reply)):
                    raise ValueError(f"Unmatched phase control for seed {seed} at {poll}/{offset}")
                if not high:
                    if row.outcome != "delivered" or row.state != "preferred" or row.favored != 60000:
                        raise ValueError("Automatic preference lost NEW")
                else:
                    counts[phase][row.outcome] += 1
            if high:
                # Once a matched reply beats the refresh, delaying that
                # refresh further must not cause a loss for the same seed.
                ordered = sorted(group.values(), key=lambda r: r.installed)
                delivered = [r.outcome == "delivered" for r in ordered]
                if delivered != sorted(delivered):
                    raise ValueError(f"Nonmonotone delivery for seed {seed} at {poll}/{offset}")
        for phase, outcomes in counts.items():
            print(f"poll={poll} offset={offset} phase={phase} auto={len(seeds)} high={dict(outcomes)}", flush=True)
    print(f"PASS  matched survivor phases, {40*len(seeds)} radio-only simulations")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--phases", action="store_true")
    args = parser.parse_args()
    seeds = range(1, 101) if args.full else (1, 4, 16, 86)
    offsets = (-1000, 0, 400, 500) if args.full else (0, 400, 500)
    with ThreadPoolExecutor(max_workers=4) as pool:
        if args.phases:
            return phases(pool, args.build.resolve(), seeds)
        for poll, offset in product((250, 1000, 2500, 5000), offsets):
            jobs = product([args.build.resolve()], [poll], [offset], seeds, (False, True), [None])
            results = list(pool.map(trial, jobs))
            auto, high = results[::2], results[1::2]
            if any(r.outcome != "delivered" or r.state != "preferred" for r in auto):
                raise ValueError("Automatic return lost a NEW echo")
            counts = Counter(r.outcome for r in high)
            times = [r.installed - 60000 for r in high]
            if set(times) != {500} or (offset == 500 and counts["ingress-drop"] != len(high)):
                raise ValueError("Expected OLD on B at the first 500 ms refresh")
            if offset == 0 and poll == 250 and counts["delivered"] != len(high):
                raise ValueError("Fast-poll reconnect echo missed the route change")
            deprecated = Counter(r.outcome for r in high if r.state == "deprecated")
            tied = Counter(r.outcome for r in high if r.reply == r.installed)
            print(f"poll={poll} offset={offset} auto={len(auto)} high={dict(counts)} "
                  f"tied={dict(tied)} deprecated={dict(deprecated)} switch_ms={min(times)}..{max(times)}", flush=True)
    print(f"PASS  paired cable polls, {len(seeds)*len(offsets)*8} radio-only simulations")


if __name__ == "__main__":
    main()
