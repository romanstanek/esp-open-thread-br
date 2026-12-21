#!/usr/bin/env python3
"""Replay a single reset's monotonic route and survivor counter samples offline."""
import argparse
from decimal import Decimal
from pathlib import Path
import re

TIME = r"[0-9]{1,10}(?:\.[0-9]{1,6})?"
SAMPLE = re.compile(rf"({TIME}) ([sw-]) (router|leader|child|detached|disabled) ([01]) "
                    r"requests=([0-9]{1,10}) replies=([0-9]{1,10}) denied=([0-9]{1,10})")


def analyze(lines):
    """Measure first observations, never infer ping sequence numbers from time."""
    reset = switched = first_request = first_reply = None
    previous = initial = None
    last_time = Decimal(-1)
    last_sample = None
    max_gap = Decimal(0)
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        marker = re.fullmatch(rf"reset ({TIME})", line)
        if marker:
            if reset is not None or initial is None or first_reply is not None:
                raise ValueError("expected one reset after a baseline")
            reset = Decimal(marker[1])
            if reset <= last_time:
                raise ValueError("reset time did not advance")
            last_time = reset
            continue
        # Later election events and ping summaries are a separate experiment.
        if first_reply is not None:
            continue
        row = SAMPLE.fullmatch(line)
        if not row:
            raise ValueError(f"invalid sample on line {number}")
        now = Decimal(row[1])
        gateway, role, ready = row.group(2, 3, 4)
        counters = tuple(map(int, row.group(5, 6, 7)))
        if now <= last_time or max(counters) > 0xffffffff:
            raise ValueError(f"invalid time or counter on line {number}")
        if last_sample is not None:
            max_gap = max(max_gap, now - last_sample)
        last_sample = now
        if role != 'router' or ready != '1' or gateway == '-':
            raise ValueError("handoff requires a known gateway and a ready survivor router")
        if initial is None:
            initial, baseline = gateway, counters
        if previous and any(a < b for a, b in zip(counters, previous)):
            raise ValueError("counter reset or wrap during handoff")
        if reset is None and gateway != initial:
            raise ValueError("gateway changed before reset")
        if gateway != initial and switched is None:
            switched = now
        if switched is not None and gateway == initial:
            raise ValueError("gateway switched back before recovery")
        if counters != baseline and switched is None:
            raise ValueError("survivor traffic before observed gateway change")
        if counters[0] > baseline[0] and first_request is None:
            first_request = now
        if counters[1] > baseline[1]:
            if first_request is None or counters[1] - baseline[1] > counters[0] - baseline[0]:
                raise ValueError("unmatched replies")
            first_reply = now
            prior = previous[0] - baseline[0]
            denied = counters[2] - baseline[2]
        previous, last_time = counters, now
    if first_reply is None:
        raise ValueError("incomplete handoff: need reset, switch, request and reply")
    return dict(direction=f"{initial}->{gateway}", reset_to_gateway_s=switched-reset,
                gateway_to_request_s=first_request-switched, request_to_reply_s=first_reply-first_request,
                reset_to_reply_s=first_reply-reset, requests_before_reply_sample=prior,
                denied=denied, max_sample_gap_s=max_gap)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", type=Path, nargs="+")
    args = parser.parse_args()
    for i, path in enumerate(args.logs, 1):
        try:
            with path.open() as lines:
                metrics = analyze(lines)
        except (OSError, ValueError) as error:
            parser.error(f"trial {i}: {error}")
        print(f"trial={i}", *(f"{k}={v}" for k, v in metrics.items()))


if __name__ == "__main__":
    main()
