#!/usr/bin/env python3
"""Replay a single reset's monotonic route and survivor counter samples offline.

Gateway labels are s (Espressif), w (Waveshare), p (P4) and m (MP10). A trial covers two
routers, so a third label is rejected. Each first observation only shows that
the event fell after the preceding sample (or the reset marker, if later) and
no later than the sample that showed it. The *_min_s and *_max_s fields carry
those bounds, assuming the handoff follows the marker. A gateway seen only on
the concluding sample is ambiguous when the next sample selects another one or
shows an unready or ineligible survivor. The survivor may be a ready router or
a ready leader, but that role must stay stable from the baseline through the
first reply.
"""
import argparse
from decimal import Decimal
from pathlib import Path
import re

TIME = r"[0-9]{1,10}(?:\.[0-9]{1,6})?"
MAX_LINES = 1_000_000  # 11 days of 1 s polling
MAX_LINE = 4096
ROLES = r"router|leader|child|detached|disabled"
SAMPLE = re.compile(rf"({TIME}) ([swpm-]) ({ROLES}) ([01]) "
                    r"requests=([0-9]{1,10}) replies=([0-9]{1,10}) denied=([0-9]{1,10})")
# Recognize damaged, prefixed or truncated samples without treating "64 packets" as a poll.
SAMPLE_START = re.compile(rf"[0-9.]+\s+(?:[swpm-](?:\s|$)|\S+\s+(?:{ROLES})\b)")
SAMPLE_ROLE = re.compile(rf"(?:^|\s)\S+\s+(?:{ROLES})\s+[01](?:\s|$)")
COUNTER = re.compile(r"(?:^|\s)(?:requests|replies|denied)=")
RESET_NOTE = re.compile(rf"^reset(?:\s|$)|(?:^|\s)reset\s+{TIME}(?:\s|$)")


def analyze(lines, *, asymmetric=False):
    """Measure first observations, never infer ping sequence numbers from time.

    Lines after the first reply may be election notes or probe summaries. A
    later sample must not contradict the conclusion: time and counters stay
    monotonic, replies stay within requests, ineligible roles never report
    ready routes, and a one-sample gateway change must hold on a ready router
    or leader on the next poll. A ready leader is accepted from the baseline
    through the first reply only when that role does not change.
    """
    reset = switched = first_request = first_reply = target = None
    previous = initial = survivor_role = None
    last_time = Decimal(-1)
    last_sample = None
    max_gap = Decimal(0)
    target_samples = 0
    return_replies = 0
    quiet_after_reset = False
    for number, raw in enumerate(lines, 1):
        if number > MAX_LINES or len(raw) > MAX_LINE:
            raise ValueError(f"log too long at line {number}")
        trimmed = raw[:-2] if raw.endswith("\r\n") else raw.removesuffix("\n")
        if "\x00" in trimmed or "\r" in trimmed or "\n" in trimmed:
            raise ValueError(f"ambiguous sample on line {number}" if first_reply is not None
                             else f"invalid sample on line {number}")
        line = trimmed.strip()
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
                    not SAMPLE_ROLE.search(line) and not COUNTER.search(line) and
                    not RESET_NOTE.search(line) and not re.search(r"\b(?:route\b|gateway:|fe80:)", line, re.I)):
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
                raise ValueError("handoff requires a known gateway and a ready survivor router or leader")
            if gateway != initial and gateway != target:
                raise ValueError("ambiguous third gateway")
            eligible_role = role in ("router", "leader")
            if ready == '1' and not eligible_role:
                raise ValueError("ineligible survivor role with ready routes")
            survivor_ready = eligible_role and ready == '1'
            if target_samples < 2 and (gateway != target or not survivor_ready):
                raise ValueError("ambiguous single-sample gateway change")
            if counters[1] - baseline[1] > counters[0] - baseline[0]:
                raise ValueError("unmatched replies")
            if gateway == target and survivor_ready:
                target_samples += 1
            previous, last_time = counters, now
            continue
        if last_sample is not None:
            max_gap = max(max_gap, now - last_sample)
            # An event first seen now happened after the prior sample and the marker.
            after = last_sample if reset is None else max(last_sample, reset)
        last_sample = now
        if role not in ("router", "leader") or ready != '1' or gateway == '-':
            raise ValueError("handoff requires a known gateway and a ready survivor router or leader")
        if initial is None:
            initial, baseline, survivor_role = gateway, counters, role
        elif role != survivor_role:
            raise ValueError("survivor role changed before recovery")
        if reset is None and gateway != initial:
            raise ValueError("gateway changed before reset")
        if gateway != initial and switched is None:
            if return_replies and not quiet_after_reset:
                raise ValueError("asymmetric return traffic needs a quiet post-reset poll before switch")
            target, switched, switch_after = gateway, now, after
        if switched is not None and gateway != target:
            raise ValueError("gateway switched back before recovery" if gateway == initial
                             else "ambiguous third gateway before recovery")
        if switched is None:
            # Only a reply-only path already observed before reset can
            # explain trailing replies on the old gateway. Freeze the
            # baseline at the switch and never credit them as recovery.
            if counters != baseline:
                if (not asymmetric or counters[0] != baseline[0] or counters[2] != baseline[2]
                        or (reset is not None and not return_replies)):
                    raise ValueError("survivor traffic before observed gateway change")
                return_replies += counters[1] - baseline[1]
                baseline = counters
                quiet_after_reset = False
            elif reset is not None:
                quiet_after_reset = True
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
    metrics = dict(direction=f"{initial}->{target}", reset_to_gateway_s=switched-reset,
                gateway_to_request_s=first_request-switched, request_to_reply_s=first_reply-first_request,
                reset_to_reply_s=first_reply-reset, requests_before_reply_sample=prior,
                denied=denied, max_sample_gap_s=max_gap,
                reset_to_gateway_min_s=switch_after-reset,
                gateway_to_request_min_s=max(request_after-switched, zero),
                gateway_to_request_max_s=first_request-switch_after,
                request_to_reply_min_s=max(reply_after-first_request, zero),
                request_to_reply_max_s=first_reply-request_after,
                reset_to_reply_min_s=reply_after-reset)
    if asymmetric:
        metrics["pre_switch_return_replies"] = return_replies
    return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asymmetric", action="store_true",
                        help="allow pre-reset reply-only traffic with a quiet poll before gateway change")
    parser.add_argument("logs", type=Path, nargs="+")
    args = parser.parse_args()
    for i, path in enumerate(args.logs, 1):
        try:
            with path.open(encoding="utf-8", newline="\n") as stream:
                metrics = analyze(iter(lambda: stream.readline(MAX_LINE + 1), ""), asymmetric=args.asymmetric)
        except (OSError, ValueError) as error:
            parser.error(f"trial {i}: {error}")
        print(f"trial={i}", *(f"{k}={v}" for k, v in metrics.items()))


if __name__ == "__main__":
    main()
