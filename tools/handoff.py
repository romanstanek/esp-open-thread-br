#!/usr/bin/env python3
"""Replay a single reset's monotonic route and survivor counter samples offline.

Gateway labels are s (Espressif), w (Waveshare) and p (P4). A trial covers two
routers, so a third label is rejected. Each first observation only shows that
the event fell after the preceding sample (or the reset marker, if later) and
no later than the sample that showed it. The *_min_s and *_max_s fields carry
those bounds, assuming the handoff follows the marker. A gateway seen only on
the concluding sample is ambiguous when the next sample selects another one.
"""
import argparse
from decimal import Decimal
from pathlib import Path
import re

TIME = r"[0-9]{1,10}(?:\.[0-9]{1,6})?"
MAX_LINES = 1_000_000  # 11 days of 1 s polling
MAX_LINE = 4096
SAMPLE = re.compile(rf"({TIME}) ([swp-]) (router|leader|child|detached|disabled) ([01]) "
                    r"requests=([0-9]{1,10}) replies=([0-9]{1,10}) denied=([0-9]{1,10})")
# Recognize damaged samples too, without treating "64 packets" as a poll.
SAMPLE_START = re.compile(r"[0-9.]+\s+(?:[swp-](?:\s|$)|\S+\s+(?:router|leader|child|detached|disabled)\b)")
COUNTER = re.compile(r"(?:^|\s)(?:requests|replies|denied)=")


def analyze(lines):
    """Measure first observations, never infer ping sequence numbers from time.

    Lines after the first reply may be election notes or probe summaries. A
    later sample must not contradict the conclusion: time and counters stay
    monotonic, replies stay within requests, and a one-sample gateway change
    cannot be replaced on the next poll.
    """
    reset = switched = first_request = first_reply = target = None
    previous = initial = None
    last_time = Decimal(-1)
    last_sample = None
    max_gap = Decimal(0)
    target_samples = 0
    for number, raw in enumerate(lines, 1):
        if number > MAX_LINES or len(raw) > MAX_LINE:
            raise ValueError(f"log too long at line {number}")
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
        row = SAMPLE.fullmatch(line)
        if row is None:
            # Later election events and ping summaries are a separate experiment.
            if (first_reply is not None and not SAMPLE_START.match(line) and
                    not COUNTER.search(line) and not re.match(r"reset(?:\s|$)", line)):
                continue
            raise ValueError(f"ambiguous sample on line {number}" if first_reply is not None
                             else f"invalid sample on line {number}")
        now = Decimal(row[1])
        gateway, role, ready = row.group(2, 3, 4)
        counters = tuple(map(int, row.group(5, 6, 7)))
        if now <= last_time or max(counters) > 0xffffffff:
            raise ValueError(f"invalid time or counter on line {number}")
        if previous and any(a < b for a, b in zip(counters, previous)):
            raise ValueError("counter reset or wrap during handoff")
        if first_reply is not None:
            # Do not extend timing or the polling gap; only reject contradictions.
            if gateway == '-':
                raise ValueError("handoff requires a known gateway and a ready survivor router")
            if gateway != initial and gateway != target:
                raise ValueError("ambiguous third gateway")
            if gateway != target and target_samples < 2:
                raise ValueError("ambiguous single-sample gateway change")
            if counters[1] - baseline[1] > counters[0] - baseline[0]:
                raise ValueError("unmatched replies")
            if gateway == target:
                target_samples += 1
            previous, last_time = counters, now
            continue
        if last_sample is not None:
            max_gap = max(max_gap, now - last_sample)
            # An event first seen now happened after the prior sample and the marker.
            after = last_sample if reset is None else max(last_sample, reset)
        last_sample = now
        if role != 'router' or ready != '1' or gateway == '-':
            raise ValueError("handoff requires a known gateway and a ready survivor router")
        if initial is None:
            initial, baseline = gateway, counters
        if reset is None and gateway != initial:
            raise ValueError("gateway changed before reset")
        if gateway != initial and switched is None:
            target, switched, switch_after = gateway, now, after
        if switched is not None and gateway != target:
            raise ValueError("gateway switched back before recovery" if gateway == initial
                             else "ambiguous third gateway before recovery")
        if counters != baseline and switched is None:
            raise ValueError("survivor traffic before observed gateway change")
        if counters[0] > baseline[0] and first_request is None:
            first_request, request_after = now, after
        if counters[1] > baseline[1]:
            if first_request is None or counters[1] - baseline[1] > counters[0] - baseline[0]:
                raise ValueError("unmatched replies")
            first_reply, reply_after = now, after
            prior = previous[0] - baseline[0]
            denied = counters[2] - baseline[2]
        if target is not None and gateway == target:
            target_samples += 1
        previous, last_time = counters, now
    if first_reply is None:
        raise ValueError("incomplete handoff: need reset, switch, request and reply")
    zero = Decimal(0)
    # The original fields keep their order; reset_to_*_s are also the upper bounds.
    return dict(direction=f"{initial}->{target}", reset_to_gateway_s=switched-reset,
                gateway_to_request_s=first_request-switched, request_to_reply_s=first_reply-first_request,
                reset_to_reply_s=first_reply-reset, requests_before_reply_sample=prior,
                denied=denied, max_sample_gap_s=max_gap,
                reset_to_gateway_min_s=switch_after-reset,
                gateway_to_request_min_s=max(request_after-switched, zero),
                gateway_to_request_max_s=first_request-switch_after,
                request_to_reply_min_s=max(reply_after-first_request, zero),
                request_to_reply_max_s=first_reply-request_after,
                reset_to_reply_min_s=reply_after-reset)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", type=Path, nargs="+")
    args = parser.parse_args()
    for i, path in enumerate(args.logs, 1):
        try:
            with path.open() as stream:
                metrics = analyze(iter(lambda: stream.readline(MAX_LINE + 1), ""))
        except (OSError, ValueError) as error:
            parser.error(f"trial {i}: {error}")
        print(f"trial={i}", *(f"{k}={v}" for k, v in metrics.items()))


if __name__ == "__main__":
    main()
