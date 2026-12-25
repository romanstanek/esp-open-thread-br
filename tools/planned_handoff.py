"""Summarize paired .log and macOS --apple-time .ping files offline.

Expect one survivor poll per probe: "seconds gateway requests replies denied".
Events use "seconds steer departing" (optional) then "seconds withdraw departing".
Poll times mark completion, not packet timestamps. The two files cannot establish
probe-to-poll identity, peer route choice, or permission to shut down a router.

switch_lower_s and switch_upper_s bracket the observed gateway transition
relative to steering (immediate: withdrawal). The old lookup precedes its
poll completion, so start at the record before that poll, or launch time.
Negative lower bounds leave a pre-event transition possible.

counter_timing uses the last poll before steer (immediate: withdrawal) as
baseline. The first interval straddles the marker. A positive request_minus_reply_s
means replies advanced first. Bounds use adjacent poll completions as sample
times, so they exclude console latency uncertainty. Only count one-way growth
through the poll before the opposite counter advances. Missing observations
leave the separation and one-way counts unknown.

survivor_windows splits the total at the first poll showing the new gateway.
The withdrawal interval is counted separately and can cover multiple probes.
after_switch_and_withdrawal starts at the later of the first new gateway
poll and the first poll after withdrawal. With no later poll it is null.
Paired intervals reflect counter deltas, not individual packet identities.
First traffic is the first request or reply increase over the same baseline
as counter_timing, ignoring denials. Poll indices start at zero.

For staged trials, counter_streak records the fourth survivor poll in
the first run of three +1 request, +1 reply, zero denial intervals
before withdrawal. Each such run that ends before withdrawal counts
as one break. Times are null if no run qualified. Additional traffic
(including a second peer) can interrupt this single-probe pattern.
"""
import argparse
from decimal import Decimal
import json
from pathlib import Path
import re
import runpy

PING = runpy.run_path(str(Path(__file__).with_name("watch-failover.py")))
TIME = r"([0-9]{1,10}(?:\.[0-9]{1,6})?)"
POLL = re.compile(TIME + r" ([swpm]) ([0-9]{1,10}) ([0-9]{1,10}) ([0-9]{1,10})")
EVENT = re.compile(TIME + r" (steer|withdraw) ([swpm])")
CLOCK = re.compile(r"\b([01][0-9]|2[0-3]):([0-5][0-9]):([0-5][0-9]\.[0-9]{1,6})\s+")
TIMEOUT = re.compile(r"Request timeout for seq ([0-9]{1,5})$")


def check_timeouts(ping, count, times):
    """The 1 Hz timeout is interim. A later reply must account for the wait."""
    if "Request timeout" not in ping:
        return set()
    pending, received = {}, set()
    last = None
    for line in ping.splitlines():
        reply = PING["REPLY"].search(line)
        timeout = TIMEOUT.search(line)
        if "Request timeout" in line and (not timeout or reply):
            raise ValueError("invalid timeout record")
        event = timeout or reply
        if not event:
            continue
        # Older --apple-time captures use fractional seconds of varying width.
        clock = CLOCK.search(line, 0, event.start())
        if not clock:
            raise ValueError("missing timeout or reply timestamp")
        stamp = int(clock[1])*3600 + int(clock[2])*60 + Decimal(clock[3])
        if last is not None:
            elapsed = stamp - last % 86400
            if elapsed < -43200:
                elapsed += 86400
            if not 0 <= elapsed < 43200:
                raise ValueError("unordered timeout or reply")
            stamp = last + elapsed
        last = stamp
        seq = int(event[1])
        if timeout:
            if seq >= count or seq in pending or seq in received:
                raise ValueError("unexpected timeout")
            pending[seq] = stamp
        else:
            received.add(seq)
            if seq in pending and Decimal(str(times[seq])) < 1000 * (1 + stamp - pending[seq]):
                raise ValueError("reply contradicts timeout")
    return set(pending)


def deltas(first, last):
    return {name: b - a for name, a, b in zip(("requests", "replies", "denied"), first[2:], last[2:])}


def survivor_windows(polls, start, switch, cut, withdraw):
    base = polls[start - 1]
    active = next((i for i in range(start, len(polls)) if polls[i][2:4] != base[2:4]), None)
    first = max(cut, switch)
    tail = None
    if first + 1 < len(polls):
        paired = sum(deltas(polls[i-1], polls[i]) == dict(requests=1, replies=1, denied=0)
                     for i in range(first+1, len(polls)))
        tail = dict(intervals=len(polls)-1-first, paired=paired, **deltas(polls[first], polls[-1]))
    return dict(after_switch_and_withdrawal=tail,
                through_first_new_poll=deltas(polls[0], polls[switch]),
                after_first_new_poll=deltas(polls[switch], polls[-1]),
                across_withdrawal=deltas(polls[cut-1], polls[cut]),
                withdrawal_poll_span_s=float(polls[cut][0] - polls[cut-1][0]),
                first_traffic_poll_index=active,
                first_traffic_minus_withdrawal_s=None if active is None else float(polls[active][0] - withdraw))


def counter_timing(polls, start, switch):
    base = polls[start - 1]
    result = dict(baseline_s=float(base[0]), before_marker=deltas(polls[0], base),
                  order="incomplete", request_minus_reply_s=None,
                  request_minus_reply_min_s=None, request_minus_reply_max_s=None,
                  requests_before_reply=None, replies_before_request=None)
    indices = []
    for column, name in ((2, "request"), (3, "reply")):
        index = next((i for i in range(start, len(polls)) if polls[i][column] > base[column]), None)
        indices.append(index)
        result[name + "_poll_s"] = None if index is None else float(polls[index][0])
        result[name + "_previous_poll_s"] = None if index is None else float(polls[index-1][0])
    req, rep = indices
    result["request_minus_gateway_s"] = None if req is None else float(polls[req][0] - polls[switch][0])
    if req is not None and rep is not None:
        result.update(order="same_poll" if req == rep else "request_first" if req < rep else "reply_first",
                      request_minus_reply_s=float(polls[req][0] - polls[rep][0]),
                      request_minus_reply_min_s=float(polls[req-1][0] - polls[rep][0]),
                      request_minus_reply_max_s=float(polls[req][0] - polls[rep-1][0]),
                      requests_before_reply=polls[rep-1][2] - base[2],
                      replies_before_request=polls[req-1][3] - base[3])
    return result


def analyze(lines, ping):
    polls, events = [], {}
    previous = Decimal(-1)
    switch = None
    for number, line in enumerate(lines, 1):
        event = EVENT.fullmatch(line.strip())
        row = event or POLL.fullmatch(line.strip())
        if not row or Decimal(row[1]) <= previous:
            raise ValueError(f"invalid or unordered record at line {number}")
        previous = Decimal(row[1])
        if event:
            if (not polls or row[3] != polls[0][1] or row[2] in events or "withdraw" in events
                    or (row[2] == "steer" and switch is not None)):
                raise ValueError("invalid event order or departing board")
            events[row[2]] = (previous, len(polls))
            continue
        counters = tuple(map(int, row.group(3, 4, 5)))
        if max(counters) > 0xffffffff or (polls and any(a > b for a, b in zip(polls[-1][2:], counters))):
            raise ValueError("invalid survivor counters or reset")
        if polls and row[2] != polls[-1][1]:
            if switch is not None or not events:
                raise ValueError("gateway reversal, third gateway or early switch")
            switch = len(polls)
        polls.append((previous, row[2], *counters))
    if "withdraw" not in events or switch is None or switch + 1 >= len(polls):
        raise ValueError("need a withdrawal and a sustained gateway change")
    withdraw, cut = events["withdraw"]
    origin, start = events.get("steer", events["withdraw"])
    # Polls run serially. A marker recorded just before the last old
    # lookup also bounds that lookup, but one before the new lookup cannot.
    lower = polls[switch - 2][0] if switch >= 2 else Decimal(0)
    for stamp, index in events.values():
        if index == switch - 1:
            lower = stamp
    if cut == len(polls):
        raise ValueError("missing post-withdrawal poll")
    if switch < cut:
        phase = "before"
    elif switch > cut:
        phase = "after"
    else:
        phase = "straddles"
    # Only count consecutive intervals fully observed on the survivor.
    paired = breaks = 0
    first = None
    for i in range(switch + 1, cut):
        if deltas(polls[i-1], polls[i]) == {"requests": 1, "replies": 1, "denied": 0}:
            paired += 1
            if paired == 3 and first is None:
                first = i
        else:
            if paired >= 3:
                breaks += 1
            paired = 0
    extra = {}
    if "steer" in events:
        stamp = polls[first][0] if first is not None else None
        extra["counter_streak"] = dict(
            first_poll_index=first, breaks=breaks,
            after_steer_s=None if stamp is None else float(stamp - events["steer"][0]),
            before_withdrawal_s=None if stamp is None else float(withdraw - stamp))
    count = len(polls)
    try:
        received = PING["replies"](ping, count)
    except SystemExit as error:
        raise ValueError(str(error)) from error
    if not re.search(r"(?m)^\d+ packets? transmitted,\s*\d+ packets? received\b", ping):
        raise ValueError("missing ping receive summary")
    if (len(re.findall(r"\bicmp_seq=\d+\s+hlim=\d+\b", ping)) != len(received)
            or "(DUP!)" in ping or re.search(r"\b[1-9]\d* duplicates?\b", ping)):
        raise ValueError("duplicate or out-of-range echo reply")
    times = PING["first_rtts"](ping, count)
    intervals = PING["arrival_gaps"](ping, count)
    if intervals is None or None in times.values():
        raise ValueError("incomplete echo timing")
    warned = check_timeouts(ping, count, times)
    return dict(direction=f"{polls[0][1]}->{polls[-1][1]}",
                steer_s=float(events["steer"][0]) if "steer" in events else None,
                withdraw_s=float(withdraw), gateway_vs_withdrawal=phase,
                first_new_poll_index=switch,
                switch_lower_s=float(round(lower - origin, 6)),
                switch_upper_s=float(round(polls[switch][0] - origin, 6)),
                last_old_poll_s=float(polls[switch-1][0]), first_new_poll_s=float(polls[switch][0]),
                counter_timing=counter_timing(polls, start, switch),
                survivor_windows=survivor_windows(polls, start, switch, cut, withdraw),
                survivor_total=deltas(polls[0], polls[-1]),
                survivor_to_last_prewithdraw_poll=deltas(polls[0], polls[cut-1]),
                warned_missing=sorted(warned - set(received)), warned_late=sorted(warned & set(received)),
                prewithdraw_paired_tail=paired, sent=count, received=len(received),
                missing_ranges=PING["gaps"](received, count), late_1hz=len(PING["slow_replies"](ping, count)),
                max_rtt_ms=max(times.values(), default=None),
                max_reply_gap_s=round(max(gap[0] for gap in intervals), 6) if intervals else None,
                **extra)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path)
    for i, path in enumerate(parser.parse_args().logs, 1):
        try:
            summary = analyze(path.read_text().splitlines(), path.with_suffix(".ping").read_text())
        except (OSError, ValueError) as error:
            parser.error(f"trial {i}: {error}")
        print(json.dumps({"trial": i, **summary}))


if __name__ == "__main__":
    main()
