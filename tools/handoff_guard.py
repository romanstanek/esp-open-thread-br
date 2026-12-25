"""Offline evidence guards for the 8-second event and staged withdrawal.

The runner still owns the live identity, route, ping liveness and monotonic
deadline checks. Poll counters cannot identify an individual echo packet.
"""
import re

from echo_endpoints import require_routed_pair
from handoff_preflight import _DAY, _IP, _REPLY, _TIMEOUT, _ip, check_start, scan

BOARDS = ("s", "w", "m", "p")
SECOND = 1_000_000


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _polls(polls, survivor, *, initial=False, dual=False):
    require(survivor in BOARDS and isinstance(polls, list) and len(polls) == (8 if initial else 22), "invalid survivor poll series")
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
            extra = min(4, max(0, i - 13)) if dual else 0
            require(max(requests - polls[0][2], replies - polls[0][3]) <= int(elapsed) + 1 + extra,
                    "more survivor traffic than probes")
        if i >= 18:
            require(switched, "survivor not selected for four polls")
        if i >= 19:
            require(requests == old[2]+1 and replies == old[3]+1, "missing paired survivor traffic")


def _echo(text, target, limit, preflight, observed_us):
    require(isinstance(target, str) and isinstance(text, str) and text.endswith("\n"), "incomplete ping stream")
    lines = text.splitlines()
    header = re.fullmatch(r"PING6\(56=40\+8\+8 bytes\) " + _IP + " --> " + _IP, lines[0])
    peer = _ip(target)
    require(header and _ip(header[2]) == peer, "wrong echo target or size")
    host = _ip(header[1])
    require_routed_pair(host, peer)
    sends, rtts, timeouts = {}, {}, {}
    previous = first_event = first_reply = None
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
        if first_event is None:
            first_event = stamp
        previous = stamp
        seq = int(event[7] if reply else event[5])
        require(seq < limit and seq not in sends, "unexpected or duplicate echo")
        if not reply:
            require(seq not in timeouts, "duplicate timeout")
            timeouts[seq] = stamp
            continue
        require(reply[5] == "16" and _ip(reply[6]) == peer and 1 <= int(reply[8]) <= 255,
                "unexpected reply source, size or hop limit")
        if first_reply is None:
            first_reply = stamp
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
    if observed_us is not None:
        # Launch precedes the first send, and the elapsed clock is sampled
        # after reading the log. Allow 5 ms for timestamp and clock skew.
        require(previous - sends[0] <= observed_us + 5_000, "future ping event")
    if preflight is not None:
        earliest = min([sends[0]] + [stamp - SECOND for stamp in timeouts.values()])
        check_start(preflight, (host, peer), first_event, first_reply, earliest)
    return rtts, sends, max(max(sends), max(timeouts, default=-1))


def initial_guard(replies, target, *, preflight=None, observed_us=None):
    """The eighth-second probe can already be present but cannot fill an earlier gap."""
    rtts, _, _ = _echo(replies, target, 9, preflight, observed_us)
    require(sum(i in rtts for i in range(8)) >= 7, "too few initial replies")


def initial_polls(polls, departing, survivor, live):
    _polls(polls, survivor, initial=True)
    require(polls[0][1] == departing and live[2] == polls[-1][4], "initial gateway or denial count changed")
    require(all(old <= new <= base + 9 for old, new, base in zip(polls[-1][2:4], live[:2], polls[0][2:4])),
            "survivor reset or excess traffic before first event")


def secondary_guard(polls, survivor, text, pair, sends, *, window_us=None):
    """Bind probes 14–17 on the other peer to the primary train and survivor counters."""
    stream = scan(text, 8)
    require(stream.pair == pair and stream.sent == len(stream.rtts_ms) == 4 and not stream.timeouts_us,
            "incomplete or misdirected second peer probes")
    require(0 in sends and 18 in sends, "missing primary timing anchors")
    if window_us is not None:
        # Both processes launch before their first sends. Neither inferred
        # duration can exceed its observed bound, even across midnight.
        launch, finish = window_us
        first = (stream.sends_us[0] - sends[0]) % _DAY
        duration = stream.stamps_us[-1] - stream.sends_us[0]
        require(max(launch, first) + duration <= finish + 5_000,
                "second peer ping outside process window")
    for seq in range(4):
        offset = (stream.sends_us[seq] - sends[0]) % _DAY
        require(abs(offset - (14 + seq) * SECOND) <= SECOND // 2 and
                abs(stream.sends_us[seq] - stream.sends_us[0] - seq * SECOND) <= SECOND // 2 and
                stream.rtts_ms[seq] < 1000 and
                offset + round(stream.rtts_ms[seq] * 1000) < sends[18] - sends[0],
                "stale or late second peer probe")
    _polls(polls, survivor, dual=True)
    # Five primary slots and the complete second train. Aggregate
    # counters alone cannot attribute packets to either destination.
    require(polls[13][1] == survivor and all(polls[18][j] - polls[13][j] == 9 for j in (2, 3)),
            "missing paired traffic during second peer probes")


def guard(polls, replies, target, survivor, *, preflight=None, secondary=None, observed_us=None,
          secondary_window_us=None):
    """Raise ValueError if either independent pre-withdrawal check fails."""
    rtts, sends, last = _echo(replies, target, 25, preflight, observed_us)
    # Route readback can run until second 25. Don't withdraw on the strength
    # of 18–21 if the running train already shows a newer loss or late reply.
    # A probe still in flight need not have produced any event yet.
    require(all(rtts.get(i, SECOND) < SECOND for i in range(18, max(21, last) + 1)),
            "missing or late guard reply")
    if secondary is None:
        _polls(polls, survivor)
    else:
        text, other = secondary
        require(preflight and _ip(other) != _ip(target), "missing second peer identity")
        secondary_guard(polls, survivor, text, (preflight.pair[0], _ip(other)), sends,
                        window_us=secondary_window_us)
