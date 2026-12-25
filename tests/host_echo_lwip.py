"""Validate Nexus echo dispatch through lwIP, output rejection and recovery."""
import argparse
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from echo_intervals import relative_delay

STAGES = (
    ("mleid", "s", 1, "accepted", 1, 250, 1000),
    ("mleid", "s", 1, "rejected", 0, -1, -1),
    ("mleid", "s", 1, "accepted", 1, 250, 1000),
    ("mleid", "s", 1, "accepted", 0, 1200, 1300),
    ("mleid", "s", 1, "accepted", 1, 250, 1000),
    ("rloc", "q", 0, "bypass", 1, 0, 1000),
)
PASS = "PASS  locator-only OpenThread echo and lwIP output recovery"


def parse(stdout):
    lines = stdout.splitlines()
    if len(lines) != len(STAGES) + 1 or lines[-1] != PASS:
        raise ValueError("incomplete lwIP echo trial")
    first = re.match(r"lwip_echo target=mleid seq=([0-9]{1,5}) ", lines[0])
    if not first or int(first[1]) > 65535:
        raise ValueError("invalid opening sequence")
    times, requests, replies = [], [], []
    previous = None
    for i, (target, outcome, callback, output, received, low, high) in enumerate(STAGES):
        seq = (int(first[1]) + i) % 65536
        expected = (f"lwip_echo target={target} seq={seq} outcome={outcome} callback={callback} "
                    f"output={output} received={received}")
        row, _, timing = lines[i].rpartition(" reply_ms=")
        fields = re.fullmatch(r"(-1|[0-9]{1,4}) start_ms=([0-9]{1,10}) request_ms=([0-9]{1,3})", timing)
        if row != expected or not fields:
            raise ValueError(f"inconsistent lwIP echo stage {i+1}")
        elapsed, start, request = map(int, fields.groups())
        if (not low <= elapsed <= high or request > 250 or start >= 2**32 or
                (elapsed >= 0 and elapsed < request) or
                (previous is not None and (start - previous) % 2**32 != 30000)):
            raise ValueError(f"inconsistent lwIP echo timing at stage {i+1}")
        previous = start
        times.append(elapsed)
        requests.append((seq, (start + request) % 2**32))
        if elapsed >= 0:
            replies.append((seq, (start + elapsed) % 2**32))
    # Use the same bracketing as the physical timeout report. The injected
    # hold adds 950 ms relative to the successful replies on either side.
    if relative_delay(requests, replies, requests[1][0], 330) is not None:
        raise ValueError("estimated delay for a missing reply")
    late = relative_delay(requests, replies, requests[3][0], 330)
    if late is None or not 940 <= late["return_excess_ms"] <= 960:
        raise ValueError("could not recover the injected host delay")
    times.append(late["return_excess_ms"])
    return times


def negative_controls(stdout):
    lines = stdout.splitlines()
    for i, before, after in ((0, "outcome=s", "outcome=q"), (1, "received=0", "received=1"),
                             (1, "reply_ms=-1", "reply_ms=1200"), (2, lines[2], lines[0]),
                             (3, "received=0", "received=1"), (3, "reply_ms=", "reply_ms=-"),
                             (3, lines[3].split()[-1], "request_ms=200"),
                             (4, lines[4], lines[2]), (5, "callback=0", "callback=1")):
        bad = lines.copy()
        bad[i] = bad[i].replace(before, after)
        try:
            parse("\n".join(bad))
        except ValueError:
            continue
        raise ValueError(f"accepted corrupt lwIP echo stage {i+1}")


def sweep(build, seeds):
    trials = []
    for seed in range(1, seeds + 1):
        path = build / f"lwip-echo-{seed}.log"
        try:
            with path.open("w") as log:
                subprocess.run([build / "openbr-echo-metrics", "--lwip-echo"],
                               env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                               stdout=log, stderr=subprocess.STDOUT, check=True, timeout=30)
            stdout = path.read_text()
            trials.append(parse(stdout))
            if seed == 1:
                negative_controls(stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise ValueError(f"seed={seed} see {path}: {error}") from error
    for name, values in zip(("baseline", "rejected", "recovered", "late", "restored", "locator",
                             "return_excess"), zip(*trials)):
        if name != "rejected":
            print(f"{name} reply_ms min/median/max={min(values)}/{median(values)}/{max(values)}")
    print(f"PASS  {seeds} Nexus lwIP echo trials with rejection, late reply, recovery and locator bypass")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--seeds", type=int, default=100, choices=range(1, 101), metavar="1..100")
    args = parser.parse_args()
    sweep(args.build.resolve(), args.seeds)
