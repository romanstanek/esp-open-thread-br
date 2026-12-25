"""Bind a macOS ping6 --apple-time MTU preflight to the next handoff trial.

Both logs use numeric IPv6 addresses. Time-of-day stamps permit a midnight
crossing and constrain proximity but cannot distinguish different dates.
The small trial's expected transmission count is checked by planned_handoff.
"""
from dataclasses import dataclass
from ipaddress import IPv6Address
import re
from statistics import mean, pstdev

from echo_endpoints import require_routed_pair


_CLOCK = r"([01][0-9]|2[0-3]):([0-5][0-9]):([0-5][0-9])\.([0-9]{6}) "
_IP = r"([0-9a-fA-F:]+)"
_RTT = r"([0-9]{1,9}\.[0-9]{3})"
_REPLY = re.compile(_CLOCK + r"([0-9]+) bytes from " + _IP +
                    r", icmp_seq=([0-9]{1,5}) hlim=([0-9]{1,3}) time=" + _RTT + r" ms")
_TIMEOUT = re.compile(_CLOCK + r"Request timeout for seq ([0-9]{1,5})")
_DAY = 86400 * 1_000_000


def _require(condition):
    if not condition:
        raise ValueError("invalid handoff preflight or trial")


def _ip(value):
    try:
        address = IPv6Address(value)
    except ValueError:
        raise ValueError("invalid handoff address") from None
    return address


@dataclass
class EchoLog:
    pair: tuple[IPv6Address, IPv6Address]
    sent: int
    rtts_ms: dict[int, float]
    sends_us: dict[int, int]
    timeouts_us: dict[int, int]
    stamps_us: list[int]
    first_reply_us: int
    earliest_us: int
    hop_limits: dict[int, int]


def scan(text, size, *, preflight=False):
    """Read one host stream. Times are microseconds since local midnight."""
    _require(size in (8, 1232))
    _require(isinstance(text, str))
    lines = text.splitlines()
    _require(len(lines) >= 6 and lines[-4] == "")
    header = re.fullmatch(rf"PING6\({size+48}=40\+8\+{size} bytes\) " + _IP + " --> " + _IP, lines[0])
    footer = re.fullmatch("--- " + _IP + " ping6 statistics ---", lines[-3])
    _require(header and footer)
    host, peer = map(_ip, header.groups())
    require_routed_pair(host, peer)
    _require(_ip(footer[1]) == peer)
    summary = re.fullmatch(r"([0-9]{1,5}) packets? transmitted, ([0-9]{1,5}) packets? received, "
                           r"([0-9]{1,3}\.[0-9])% packet loss", lines[-2])
    stats = re.fullmatch("round-trip min/avg/max/std-dev = " + "/".join([_RTT] * 3)
                         + r"/([0-9]{1,9}\.[0-9]{3}|nan) ms", lines[-1])
    _require(summary and stats)
    sent, received = int(summary[1]), int(summary[2])
    _require(0 < received <= sent <= 65536 and abs(float(summary[3]) - 100 * (sent - received) / sent) <= 0.050001)
    if preflight:
        _require(size == 1232)
        _require(lines[-2] == "3 packets transmitted, 3 packets received, 0.0% packet loss")

    replies = {}
    hop_limits = {}
    timeouts = {}
    stamps = []
    sends = {}
    first_reply = None
    for line in lines[1:-4]:
        reply = _REPLY.fullmatch(line)
        event = reply or _TIMEOUT.fullmatch(line)
        _require(event)
        h, m, s, us = map(int, event.groups()[:4])
        stamp = ((h * 60 + m) * 60 + s) * 1_000_000 + us
        if stamps:
            elapsed = (stamp - stamps[-1]) % _DAY
            _require(0 < elapsed < _DAY // 2)
            stamp = stamps[-1] + elapsed
        stamps.append(stamp)
        if not reply:
            seq = int(event[5])
            _require(seq < sent and seq not in replies and seq not in timeouts)
            timeouts[seq] = stamp
            continue
        seq = int(reply[7])
        _require(reply[5] == str(size + 8) and _ip(reply[6]) == peer and 1 <= int(reply[8]) <= 255)
        _require(seq < sent and seq not in replies)
        hop_limits[seq] = int(reply[8])
        replies[seq] = float(reply[9])
        sends[seq] = stamp - round(replies[seq] * 1000)
        if seq in timeouts:
            # At 1 Hz, the interim timeout occurs at least a second after
            # sending. Include the delay from that warning to this arrival.
            _require(round(replies[seq] * 1000) >= 1_000_000 + stamp - timeouts[seq])
        if first_reply is None:
            first_reply = stamp
    _require(len(replies) == received)
    times = list(replies.values())
    low, avg, high = map(float, stats.groups()[:3])
    if stats[4] == "nan":
        # macOS can print nan for the sole RTT of a diagnostic MTU pair.
        # Require the actual first timeout and the exact remaining RTT.
        _require(size == 1232 and sent == 2 and timeouts.keys() == {0} and replies.keys() == {1}
                 and timeouts[0] < first_reply and abs(timeouts[0] - sends[1]) <= 5000
                 and low == avg == high == replies[1])
        deviation = 0.0
    else:
        deviation = float(stats[4])
    _require(low == min(times) and high == max(times) and abs(avg - mean(times)) <= 0.001
             and abs(deviation - pstdev(times)) <= 0.001)
    # A reordered reply still belongs to its original send. For a lost
    # echo an interim timeout gives only an upper bound on its send time.
    ordered = [sends[i] for i in sorted(sends)]
    _require(all(a < b for a, b in zip(ordered, ordered[1:])))
    if preflight:
        # The three full-size probes must form a single 1 Hz train even
        # when only the last reply is close to the handoff.
        _require(all(abs(send - ordered[0] - seq * 1_000_000) <= 500_000
                     for seq, send in enumerate(ordered)))
    earliest = min([ordered[0]] + [stamp - 1_000_000 for stamp in timeouts.values()])
    return EchoLog((host, peer), sent, replies, sends, timeouts, stamps, first_reply, earliest, hop_limits)


def endpoints(text: str) -> tuple[IPv6Address, IPv6Address]:
    """Return validated preflight endpoints for private matrix comparisons."""
    return scan(text, 1232, preflight=True).pair


def check_start(full, pair, first_event, first_reply, earliest):
    """Apply the same endpoint and timing checks before a live cut and in replay."""
    gap = (first_event - full.stamps_us[-1]) % _DAY
    _require(full.pair == pair and gap > 0 and gap + first_reply - first_event <= 5_000_000)
    _require(gap + earliest - first_event > 0)


def verify(large: str, ping: str) -> dict:
    """Return the three large replies' RTT range and count at or above 1 s."""
    full = scan(large, 1232, preflight=True)
    small = scan(ping, 8)
    check_start(full, small.pair, small.stamps_us[0], small.first_reply_us, small.earliest_us)
    times = full.rtts_ms.values()
    return dict(min_ms=min(times), max_ms=max(times), late_1hz=sum(ms >= 1000 for ms in times))
