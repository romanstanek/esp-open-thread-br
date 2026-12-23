"""Summarize paired .log and macOS --apple-time .ping files offline.

Expect one survivor poll per probe: "seconds gateway requests replies denied".
Events use "seconds steer departing" (optional) then "seconds withdraw departing".
Poll times mark completion, not packet timestamps. The two files cannot establish
probe-to-poll identity, peer route choice, or permission to shut down a router.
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


def deltas(first, last):
    return {name: b - a for name, a, b in zip(("requests", "replies", "denied"), first[2:], last[2:])}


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
    if cut == len(polls):
        raise ValueError("missing post-withdrawal poll")
    if switch < cut:
        phase = "before"
    elif switch > cut:
        phase = "after"
    else:
        phase = "straddles"
    # Only count consecutive intervals fully observed on the survivor.
    paired = 0
    for i in range(cut - 1, switch, -1):
        if deltas(polls[i-1], polls[i]) != {"requests": 1, "replies": 1, "denied": 0}:
            break
        paired += 1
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
    return dict(direction=f"{polls[0][1]}->{polls[-1][1]}",
                steer_s=float(events["steer"][0]) if "steer" in events else None,
                withdraw_s=float(withdraw), gateway_vs_withdrawal=phase,
                last_old_poll_s=float(polls[switch-1][0]), first_new_poll_s=float(polls[switch][0]),
                survivor_total=deltas(polls[0], polls[-1]),
                survivor_to_last_prewithdraw_poll=deltas(polls[0], polls[cut-1]),
                prewithdraw_paired_tail=paired, sent=count, received=len(received),
                missing_ranges=PING["gaps"](received, count), late_1hz=len(PING["slow_replies"](ping, count)),
                max_rtt_ms=max(times.values(), default=None),
                max_reply_gap_s=round(max(gap[0] for gap in intervals), 6) if intervals else None)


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
