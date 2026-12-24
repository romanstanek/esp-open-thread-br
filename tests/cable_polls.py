"""Measure one NEW-address echo per Nexus process across sleepy poll settings."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import product
import os
from pathlib import Path
import re
import subprocess


def trial(args):
    build, poll, offset, seed, high = args
    mode = "cable-high-wired" if high else "cable-wired"
    directory = build / f"poll-{poll}-{offset}-{mode}"
    directory.mkdir(exist_ok=True)
    log = directory / f"{seed}.log"
    with log.open("w") as out:
        run = subprocess.run([build / "openbr-renumber", "--radio-only", "--" + mode,
                              "--offset-ms", str(offset), "--poll-ms", str(poll)],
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
    if high and seed == 86 and poll == 1000 and offset == 400:
        if reply != winner or before or outcome != "reply-drop":
            raise ValueError(f"Lost same-ms callback ordering regression in {log}")
    if not valid or outcome != expected:
        raise ValueError(f"Timing and forwarding disagree in {log}")
    state, = one("probe_new=(preferred|deprecated)")
    return outcome, winner, state, reply == winner


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    seeds = range(1, 101) if args.full else (1, 4, 16, 86)
    offsets = (-1000, 0, 400, 500) if args.full else (0, 400, 500)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for poll, offset in product((250, 1000, 2500, 5000), offsets):
            jobs = product([args.build.resolve()], [poll], [offset], seeds, (False, True))
            results = list(pool.map(trial, jobs))
            auto, high = results[::2], results[1::2]
            if any(outcome != "delivered" or state != "preferred" for outcome, _, state, _ in auto):
                raise ValueError("Automatic return lost a NEW echo")
            counts = Counter(outcome for outcome, _, _, _ in high)
            times = [winner - 60000 for _, winner, _, _ in high]
            if set(times) != {500} or (offset == 500 and counts["ingress-drop"] != len(high)):
                raise ValueError("Expected OLD on B at the first 500 ms refresh")
            if offset == 0 and poll == 250 and counts["delivered"] != len(high):
                raise ValueError("Fast-poll reconnect echo missed the route change")
            deprecated = Counter(outcome for outcome, _, state, _ in high if state == "deprecated")
            tied = Counter(outcome for outcome, _, _, tie in high if tie)
            print(f"poll={poll} offset={offset} auto={len(auto)} high={dict(counts)} "
                  f"tied={dict(tied)} deprecated={dict(deprecated)} switch_ms={min(times)}..{max(times)}", flush=True)
    print(f"PASS  paired cable polls, {len(seeds)*len(offsets)*8} radio-only simulations")


if __name__ == "__main__":
    main()
