"""Verify a retained Nexus echo after a missed host queue notification."""
import argparse
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from echo_queue import decode


PASS = "PASS  retained lwIP response and fresh ping after missed queue notification"
# Queue depth and successful wake notifications precede the drain.
# Delivered counts reply callbacks. Received counts CLI-credited replies.
STAGES = (
    ("mleid", "s", 1, "ok", 1, 1, 1, 1),
    ("mleid", "s", 1, "failed", 1, 0, 0, 0),
    ("mleid", "s", 1, "ok", 2, 1, 2, 1),
    ("mleid", "s", 1, "ok", 1, 1, 1, 1),
    ("rloc", "q", 0, "bypass", 0, 0, 1, 1),
)


def check_history(line, first, expected, order, ticks):
    history = decode(line)
    rows = [dict(seq=f"{(first+i) % 65536:04x}", stages=list(stages), submission_ms=delay)
            for i, (stages, delay) in enumerate(expected)]
    if history["truncated"] or history["sequences"] != rows:
        raise ValueError("unexpected queue stages, sequence or submission delay")
    # Grouping by sequence loses FIFO order when multiple submissions
    # share one tick. Check the original interleaving as well.
    entries = line.partition(" entries=")[2]
    if [entries[i:i+4] for i in range(0, len(entries), 13)] != [rows[i]["seq"] for i in order]:
        raise ValueError("wrong queue event order")
    if [int(entries[i+4:i+12], 16) for i in range(0, len(entries), 13)] != [t % 2**32 for t in ticks]:
        raise ValueError("queue events disagree with probe schedule")


def history_controls(stdout, validate, drain):
    lines = stdout.splitlines()
    entries = lines[-2].partition(" entries=")[2]
    events = [entries[i:i+13] for i in range(0, len(entries), 13)]
    # Mutate the missed wake, delay, FIFO order and presence of the bypassed locator.
    missed = next((i for i, event in enumerate(events) if event.endswith("w")), 0)
    changed = events.copy()
    changed[missed] = changed[missed][:-1] + ("e" if changed[missed][-1] == "w" else "w")
    late = events.copy()
    tick = (int(late[missed][4:12], 16) + 1) % 2**32
    late[missed] = f"{late[missed][:4]}{tick:08x}{late[missed][-1]}"
    swapped = events.copy()
    swapped[drain], swapped[drain+1] = swapped[drain+1], swapped[drain]
    locator = (int(events[-1][:4], 16) + 1) % 65536
    extra = events + [f"{locator:04x}{events[-1][4:12]}e"]
    shifted = [f"{e[:4]}{(int(e[4:12], 16) + 30000) % 2**32:08x}{e[-1]}" for e in events]
    for variant in (changed, late, swapped, extra, shifted):
        lines[-2] = f"echo_queue total={len(variant)} entries={''.join(variant)}"
        try:
            validate("\n".join(lines))
        except ValueError:
            continue
        raise ValueError("accepted corrupt echo queue history")


def parse(stdout):
    lines = stdout.splitlines()
    if len(lines) != len(STAGES) + 3 or lines.pop() != PASS:
        raise ValueError("incomplete queue echo trial")
    history = lines.pop()
    late = lines.pop(3)
    opening = re.fullmatch(r"queue_echo target=mleid seq=([0-9]{1,5}) .* start_ms=([0-9]{1,10})", lines[0])
    if not opening:
        raise ValueError("missing initial queue echo")
    first, start = map(int, opening.groups())
    for i, (target, outcome, callback, push, depth, wakes, delivered, received) in enumerate(STAGES):
        seq = (first + i) % 65536
        stamp = (start + 30000 * i) % 2**32
        expected = (f"queue_echo target={target} seq={seq} outcome={outcome} callback={callback} "
                    f"push={push} depth={depth} wakes={wakes} delivered={delivered} "
                    f"received={received} start_ms={stamp}")
        if lines[i] != expected:
            raise ValueError(f"inconsistent queue echo stage {i+1}")
    # The retained reply belongs to the failed command, even though its
    # callback occurs during the new command's 250–1300 ms drain window.
    match = re.fullmatch(rf"queue_late seq={(first+1) % 65536} elapsed_ms=([0-9]{{5}})", late)
    if not match or not 30250 <= int(match[1]) <= 31300:
        raise ValueError("wrong retained sequence or callback time")
    check_history(history, first, [("eq", 0), ("wq", 30000), ("eq", 0), ("eq", 0)],
                  [0, 0, 1, 2, 1, 2, 3, 3],
                  [start + 250 + 30000*i for i in (0, 0, 1, 2, 2, 2, 3, 3)])
    return int(match[1])


def negative_controls(stdout):
    history_controls(stdout, parse, 4)
    lines = stdout.splitlines()
    for i, old, new in ((0, "outcome=s", "outcome=q"), (1, "depth=1", "depth=0"),
                        (1, "wakes=0", "wakes=1"), (1, "received=0", "received=1"),
                        (2, "depth=2", "depth=1"), (2, "delivered=2", "delivered=1"),
                        (2, "received=1", "received=2"), (3, lines[3].split()[1], lines[2].split()[2]),
                        (3, lines[3].split()[2], "elapsed_ms=30249"),
                        (3, lines[3].split()[2], "elapsed_ms=31301"),
                        (4, lines[4].split()[-1], lines[2].split()[-1]), (5, "callback=0", "callback=1")):
        bad = lines.copy()
        bad[i] = bad[i].replace(old, new)
        try:
            parse("\n".join(bad))
        except ValueError:
            continue
        raise ValueError(f"accepted corrupt queue evidence at line {i+1}")


def pressure(stdout, notifications):
    lines = stdout.splitlines()
    if (len(lines) != 5 or lines[-1] != "PASS  queue saturation and fresh ping after drain" or
            lines[0] != (f"queue_pressure notifications={notifications} retained=10 rejected=2 "
                         f"delivered=10 credited=0 forced={int(not notifications)}")):
        raise ValueError("incomplete saturation control")
    match = re.fullmatch(r"queue_echo target=mleid seq=13 outcome=s callback=1 push=ok "
                         r"depth=1 wakes=1 delivered=1 received=1 start_ms=([0-9]+)", lines[1])
    if not match:
        raise ValueError("missing fresh ping after saturation")
    # Match 165 s of topology setup, twelve 1.3 s probe slots and
    # one second after drain. The unwoken arm observes one extra second.
    start = 165000 + 12 * 1300 + 1000 + 1000 * int(not notifications)
    if match[1] != str(start):
        raise ValueError("wrong saturation recovery time")
    if lines[2] != ("queue_echo target=rloc seq=14 outcome=q callback=0 push=bypass depth=0 "
                    f"wakes=0 delivered=1 received=1 start_ms={start+30000}"):
        raise ValueError("missing locator bypass after saturation")
    drain_ms = 12 * 1300 + 1000 * int(not notifications)
    expected = [("wq" if i < 10 - notifications else "eq", drain_ms - (i * 1300 + 250))
                for i in range(10)]
    expected.extend([("f", None), ("f", None), ("eq", 0)])
    ticks = [165000 + i * 1300 + 250 for i in range(12)]
    check_history(lines[3], 1, expected, [*range(12), *range(10), 12, 12],
                  ticks + [165000 + drain_ms] * 10 + [start + 250] * 2)


def check_pressure(stdout, notifications, controls):
    pressure(stdout, notifications)
    if not controls:
        return
    history_controls(stdout, lambda text: pressure(text, notifications), 12)
    for original, changed in (("retained=10", "retained=9"), ("rejected=2", "rejected=1"),
                              ("credited=0", "credited=1"), ("forced=", "forced=1"),
                              ("seq=13", "seq=11"), ("start_ms=", "start_ms=4294967296"),
                              ("push=bypass", "push=ok")):
        try:
            pressure(stdout.replace(original, changed), notifications)
        except ValueError:
            continue
        raise ValueError(f"accepted corrupt saturation evidence for {original}")


def run(build, mode, seed):
    path = build / f"{mode}-{seed}.log"
    with path.open("w") as log:
        subprocess.run([build / "openbr-echo-metrics", "--" + mode],
                       env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                       stdout=log, stderr=subprocess.STDOUT, check=True, timeout=30)
    return path.read_text()


def sweep(build, seeds):
    ages = []
    for seed in range(1, seeds + 1):
        try:
            stdout = run(build, "queue-echo", seed)
            ages.append(parse(stdout))
            if seed == 1:
                negative_controls(stdout)
            for mode, n in (("pending-queue", 1), ("full-queue", 0), ("coalesced-queue", 10)):
                check_pressure(run(build, mode, seed), n, seed == 1)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise ValueError(f"seed={seed} see {build} queue logs: {error}") from error
    print(f"PASS  {seeds} matched saturation trials with zero, one and ten notifications")
    print(f"retained reply age_ms min/median/max={min(ages)}/{median(ages)}/{max(ages)}")
    print(f"PASS  {seeds} Nexus queue trials with missed wake, two callbacks, one fresh credit and locator bypass")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--seeds", type=int, default=100, choices=range(1, 101), metavar="1..100")
    args = parser.parse_args()
    sweep(args.build.resolve(), args.seeds)
