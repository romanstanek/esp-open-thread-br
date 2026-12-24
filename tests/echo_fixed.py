"""Compare fixed radio delays to a zero-delay run of the same Nexus seed."""
import argparse
from collections import Counter
import os
from pathlib import Path
import subprocess

from echo_promotion import parse


def trial(binary, seed, ms):
    lines = subprocess.check_output(
        [binary, "--promotion-ms", str(ms)], text=True,
        env=dict(os.environ, OT_NEXUS_SEED=str(seed)), timeout=30).splitlines()
    if not lines or lines[0] != f"fixed delay_us={ms * 1000}":
        raise ValueError(f"incorrect delay for seed {seed}")
    counts, event = parse(lines[1:], "deadline", fixed_us=ms * 1000)
    if counts["promotions"] != int(event is not None):
        raise ValueError(f"incomplete transition for seed {seed}, {ms} ms")
    return lines[1:7], counts, event


def boundary(binary):
    # The promotion moves across a 1.5 s sample boundary. At 6 ms the
    # role callback fits but the neighbor callbacks fall outside the window.
    baseline, _, _ = trial(binary, 44, 0)
    for ms in range(5, 11):
        warmup, counts, event = trial(binary, 44, ms)
        if (warmup != baseline or not event or event[0] != (40 if ms <= 6 else 41)
                or (event[5] == -1) != (ms == 6)
                or counts["router_transmissions"] != int(ms in (7, 8))
                or counts["missing"] != int(ms >= 9)):
            raise ValueError(f"unexpected seed 44 boundary at {ms} ms")
    print("PASS  seed 44 distinguishes frames scheduled before and after promotion")


def sweep(binary, seeds):
    totals = {}
    for seed in seeds:
        for ms in (0, 10, 25, 50, 100, 250, 500, 750, 900):
            warmup, counts, event = trial(binary, seed, ms)
            if ms == 0:
                baseline = warmup
                sequence = event[0] if event else None
            if warmup != baseline or (event is None) != (sequence is None) or (
                    event and event[0] != sequence + counts["missing"]):
                raise ValueError(f"unmatched promotion control for seed {seed}, {ms} ms")
            if ms == 10 and counts["missing"] != int(seed == 44):
                raise ValueError(f"unexpected 10 ms result for seed {seed}")
            totals.setdefault(ms, Counter()).update(counts)
    return totals


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    seeds = range(1, 101) if args.full else (1, 44)
    binary = args.build.resolve() / "openbr-echo-metrics"
    boundary(binary)
    for delay, counts in sweep(binary, seeds).items():
        print(f"hold_ms={delay} promotions={counts['promotions']} early={counts['early']} missing={counts['missing']}")
    print("PASS  fixed delays during router promotion")
