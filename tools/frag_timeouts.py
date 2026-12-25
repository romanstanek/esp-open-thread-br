#!/usr/bin/env python3
"""Summarize a single frag_timeouts report from stdin as diagnostic JSON.

With --before FILE, count only new events. Independently verify both samples
come from the same board and boot. The wrapping uptime clock and retained
history alone cannot prove continuity, packet identity or cause of loss.
"""

import argparse
from collections import Counter
import json
import re
import sys
from typing import NamedTuple


DEPTH = 8
UINT32_MAX = (1 << 32) - 1
REPORT = re.compile(r"frag_timeouts total=(0|[1-9][0-9]{0,9}) entries=(-|[0-9a-z]{1,200})(?:\r?\n)?")
ENTRY = re.compile(r"([rp])([0-9a-f]{8})([0-9a-f]{4})([0-9a-f]{4})([0-9a-f]{4})([0-9a-f]{4})")


def capable(image):
    return b"\0fragtimeouts\0" in image and b"\0frag_timeouts total=%lu entries=%s\n\0" in image


class Event(NamedTuple):
    kind: str
    boot_ms: int
    identifier: int
    seq: int
    tag: int
    offset: int


class Snapshot(NamedTuple):
    total: int
    entries: tuple[Event, ...]


def decode(line):
    match = REPORT.fullmatch(line)
    if not match:
        raise ValueError("invalid frag_timeouts line")
    total, entries = match.groups()
    total = int(total)
    retained = min(total, DEPTH)
    if total > UINT32_MAX or (entries != "-" if not total else len(entries) != retained * 25):
        raise ValueError("invalid frag_timeouts count or length")
    events = []
    for index in range(retained):
        entry = ENTRY.fullmatch(entries, index * 25, (index + 1) * 25)
        if not entry:
            raise ValueError("invalid fragment timeout entry")
        event = Event(entry[1], *(int(field, 16) for field in entry.groups()[1:]))
        if not 48 <= event.offset < 1280 or event.offset % 8:
            raise ValueError("invalid fragment timeout offset")
        events.append(event)
    return Snapshot(total, tuple(events))


def delta(before, after):
    """Return new events in observation order, assuming a single boot."""
    count = after.total - before.total
    if UINT32_MAX in (before.total, after.total) or not 0 <= count <= DEPTH:
        raise ValueError("incomplete fragment timeout interval")
    overlap = len(after.entries) - count
    if overlap and before.entries[-overlap:] != after.entries[:overlap]:
        raise ValueError("fragment timeout history changed")
    return after.entries[overlap:]


def summarize(after, before=None):
    events = after.entries if before is None else delta(before, after)
    result = dict(diagnostic_only=True, scope="retained" if before is None else "delta",
                  total=after.total, saturated=after.total == UINT32_MAX,
                  retained=len(after.entries), truncated=after.total > DEPTH)
    for kind, name in (("r", "request"), ("p", "reply")):
        offsets = Counter(event.offset for event in events if event.kind == kind)
        result[name] = dict(count=sum(offsets.values()), offsets=dict(sorted(offsets.items())))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", help="earlier single report from the same board and boot")
    args = parser.parse_args()
    try:
        before = None
        # Even a full ring with saturated count and CRLF fits in 256 bytes.
        if args.before is not None:
            with open(args.before, "rb") as stream:
                before = decode(stream.read(256).decode("ascii"))
        after = decode(sys.stdin.buffer.read(256).decode("ascii"))
        result = summarize(after, before)
    except (OSError, ValueError):
        parser.error("expected a valid fragment timeout report or complete interval")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
