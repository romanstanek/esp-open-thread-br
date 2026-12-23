"""Offline evidence guards for the 8-second event and staged withdrawal.

The runner still owns the live identity, route, ping liveness and monotonic
deadline checks. Poll counters cannot identify an individual echo packet.
"""
import re

from echo_endpoints import require_routed_pair
from handoff_preflight import _DAY, _IP, _REPLY, _TIMEOUT, _ip

BOARDS = ("s", "w", "m", "p")
SECOND = 1_000_000


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _polls(polls, survivor):
    require(survivor in BOARDS and isinstance(polls, list) and len(polls) == 22, "invalid survivor poll series")
    switched = False
    for i, row in enumerate(polls):
        require(isinstance(row, tuple) and len(row) == 5, "invalid poll")
        elapsed, gateway, requests, replies, denied = row
        # Steering at poll 8 may delay that poll into the following second.
        require(type(elapsed) in (int, float) and i <= elapsed < i + (2 if i == 8 else 1)
                and (not i or polls[i-1][0] < elapsed), "invalid poll timing")
        require(gateway in BOARDS and gateway in (polls[0][1], survivor)
                and (i >= 8 or gateway != survivor) and (gateway == survivor or not switched),
                "unexpected gateway change")
        switched = gateway == survivor
        require(all(type(n) is int and 0 <= n <= 0xffffffff for n in row[2:]), "invalid counter")
        if i:
            old = polls[i-1]
            require(requests >= old[2] and replies >= old[3] and denied == old[4],
                    "counter reset or new denial")
            require(requests - polls[0][2] <= int(elapsed)+1 and replies - polls[0][3] <= int(elapsed)+1,
                    "more survivor traffic than probes")
        if i >= 18:
            require(switched, "survivor not selected for four polls")
        if i >= 19:
            require(requests == old[2]+1 and replies == old[3]+1, "missing paired survivor traffic")


def _echo(text, target, limit):
    require(isinstance(target, str) and isinstance(text, str) and text.endswith("\n"), "incomplete ping stream")
    lines = text.splitlines()
    header = re.fullmatch(r"PING6\(56=40\+8\+8 bytes\) " + _IP + " --> " + _IP, lines[0])
    peer = _ip(target)
    require(header and _ip(header[2]) == peer, "wrong echo target or size")
    require_routed_pair(_ip(header[1]), peer)
    sends, rtts, timeouts = {}, {}, {}
    previous = None
    for line in lines[1:]:
        reply = _REPLY.fullmatch(line)
        event = reply or _TIMEOUT.fullmatch(line)
        require(event, "invalid ping event")
        h, m, s, us = map(int, event.groups()[:4])
        stamp = ((h*60 + m)*60 + s)*SECOND + us
        if previous is not None:
            gap = (stamp - previous) % _DAY
            require(0 < gap < limit*SECOND, "invalid ping chronology")
            stamp = previous + gap
        previous = stamp
        seq = int(event[7] if reply else event[5])
        require(seq < limit and seq not in sends, "unexpected or duplicate echo")
        if not reply:
            require(seq not in timeouts, "duplicate timeout")
            timeouts[seq] = stamp
            continue
        require(reply[5] == "16" and _ip(reply[6]) == peer and 1 <= int(reply[8]) <= 255,
                "unexpected reply source, size or hop limit")
        rtts[seq] = round(float(reply[9])*1000)
        sends[seq] = stamp - rtts[seq]
        if seq in timeouts:
            require(sends[seq] + SECOND <= timeouts[seq], "reply contradicts timeout")

    require(0 in sends, "missing initial reply")
    require(all(abs(send - sends[0] - i*SECOND) <= SECOND//2 for i, send in sends.items()),
            "wrong probe cadence")
    ordered = [sends[i] for i in sorted(sends)]
    require(all(a < b for a, b in zip(ordered, ordered[1:])), "unordered probe sends")
    require(all(sends[0] + (i+1)*SECOND - SECOND//2 <= stamp for i, stamp in timeouts.items()),
            "early timeout")
    require(previous - sends[0] < limit*SECOND, "ping stream past event deadline")
    return rtts


def initial_guard(replies, target):
    """The eighth-second probe can already be present but cannot fill an earlier gap."""
    rtts = _echo(replies, target, 9)
    require(sum(i in rtts for i in range(8)) >= 7, "too few initial replies")


def guard(polls, replies, target, survivor):
    """Raise ValueError if either independent pre-withdrawal check fails."""
    _polls(polls, survivor)
    rtts = _echo(replies, target, 25)
    require(all(rtts.get(i, SECOND) < SECOND for i in range(18, 22)), "missing or late guard reply")
