#!/usr/bin/env python3
"""Decode a single echo_queue line from stdin as diagnostic JSON.

Stage codes in observation order are e (enqueued and notified), w (enqueued
with missed wake), u (stopped), a (allocation failure), p (append failure),
f (full), q (submitted to OpenThread), d (OpenThread drop), x (other error).

submission_ms estimates enqueue-to-submission time for one ordered pair in
the retained window. It assumes less than half a uint32 clock period between
the events, allowing one rollover. Unobserved full periods and reuse of a
sequence outside the window cannot be excluded. No peer or delivery is inferred.
"""

import argparse
import json
import re
import sys


DEPTH = 32
UINT32_MAX = (1 << 32) - 1
ENTRY = re.compile(r"([0-9a-f]{4})([0-9a-f]{8})([ewuapfqdx])")
REPORT = re.compile(r"echo_queue total=(0|[1-9][0-9]{0,9}) entries=(-|[0-9a-z]+)(?:\r?\n)?")


def decode(line):
    match = REPORT.fullmatch(line)
    if not match:
        raise ValueError("invalid echo_queue line")
    total, entries = match.groups()
    total = int(total)
    retained = min(total, DEPTH)
    if total > UINT32_MAX or (entries != "-" if not total else len(entries) != retained * 13):
        raise ValueError("invalid echo_queue count or length")

    observations = {}
    elapsed = 0
    previous = None
    for index in range(retained):
        event = ENTRY.fullmatch(entries, 13 * index, 13 * (index + 1))
        if not event:
            raise ValueError("invalid echo_queue entry")
        seq, tick, stage = event.groups()
        tick = int(tick, 16)
        # Include intervening events so a clock reversal cannot disappear
        # behind a plausible difference between the two endpoints.
        if previous is not None:
            elapsed += (tick - previous) & UINT32_MAX
        previous = tick
        observations.setdefault(seq, []).append((stage, elapsed))

    sequences = []
    for seq, events in observations.items():
        stages = [stage for stage, _ in events]
        submission = None
        if stages in (["e", "q"], ["w", "q"]):
            delta = events[1][1] - events[0][1]
            if delta < 1 << 31:
                submission = delta
        sequences.append(dict(seq=seq, stages=stages, submission_ms=submission))

    return dict(diagnostic_only=True, total=total, retained=retained,
                truncated=total > DEPTH, saturated=total == UINT32_MAX,
                sequences=sequences)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        # A full ring with saturated count and CRLF fits in 512 bytes.
        report = decode(sys.stdin.buffer.read(512).decode("ascii"))
    except (ValueError, OSError):
        parser.error("expected a single valid echo_queue report on stdin")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
