"""Offline verification of paired macOS ping6 and OpenThread CLI soak logs.

A round contains two two-probe wired runs and two one-probe mesh runs.
Slot order identifies the streams. The logs alone cannot authenticate
the boards or establish the time elapsed between rounds.
An interim macOS timeout is counted only when both replies arrive and
their timestamps, RTTs and final statistics corroborate recovery.
"""
import argparse
from datetime import datetime, time, timedelta, timezone
from ipaddress import IPv6Address, IPv6Network
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


ULA = IPv6Network("fc00::/7")
IP = r"([0-9a-fA-F:]+)"
STAMP = r"((?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d\.\d{6})"
MS = r"([0-9]{1,6}\.\d{3})"


def require(condition):
    if not condition:
        raise ValueError("inconsistent probe evidence")


def read(stream, pattern):
    line = stream.readline(1024)
    match = re.fullmatch(pattern + r"\n", line)
    require(match)
    return match.groups()


def check_stamp(stamp, completed):
    # ping6 prints local wall time without the date. Either endpoint's
    # date and UTC offset may apply across local midnight or a DST change.
    clock = time.fromisoformat(stamp)
    if completed is None:
        return datetime.combine(datetime.min.date(), clock)
    zone = ZoneInfo("America/Los_Angeles")
    start = completed - timedelta(seconds=30)
    for bound in (start, completed):
        local = bound.astimezone(zone)
        candidate = datetime.combine(local.date(), clock, timezone.utc) - local.utcoffset()
        if start <= candidate <= completed and candidate.astimezone(zone).time() == clock:
            return candidate
    raise ValueError("reply outside probe round")


def wired_pair(stream, size, seen, completed):
    source, target = read(stream, rf"PING6\({size+48}=40\+8\+{size} bytes\) {IP} --> {IP}")
    target = IPv6Address(target)
    times, stamps = [], []
    timeout = None
    # With -c 2, macOS can print a timeout for seq 0 as it sends seq 1.
    # Both replies must still follow. Either may arrive first in this case.
    replies = set()
    elapsed = 0
    for i in range(2):
        stamp, line = read(stream, rf"{STAMP} (.+)")
        if not i and line == "Request timeout for seq 0":
            timeout = check_stamp(stamp, completed)
            stamp, line = read(stream, rf"{STAMP} (.+)")
        match = re.fullmatch(rf"{size+8} bytes from {IP}, icmp_seq=([01]) hlim=([0-9]{{1,3}}) time={MS} ms", line)
        require(match)
        sender, seq, hlim, ms = match.groups()
        seq = int(seq)
        require(seq not in replies and (timeout is not None or seq == i))
        require(IPv6Address(sender) == target and 1 <= int(hlim) <= 255)
        received = check_stamp(stamp, completed)
        if timeout is not None:
            delay = received - timeout
            if completed is None:
                delay %= timedelta(days=1)  # time-of-day only, including midnight
            delay_ms = delay.total_seconds() * 1000
            require(elapsed <= delay_ms < 17000)  # collector's ping6 process timeout
            elapsed = delay_ms
            # Seq 0 was sent one interval before the notice, seq 1 at
            # the notice. Allow timer scheduling and output timestamp skew.
            age = float(ms) - delay_ms
            if seq == 0:
                require(1000 <= float(ms) < 17000 and 999 <= age <= 1100)
            else:
                require(abs(age) <= 5)
        replies.add(seq)
        times.append(float(ms))
        stamps.append(stamp)
    # A time of day can recur on later days. Check both timestamps together.
    key = (target, *stamps, *times)
    require(key not in seen)
    seen.add(key)
    read(stream, "")
    (footer,) = read(stream, rf"--- {IP} ping6 statistics ---")
    require(IPv6Address(footer) == target)
    read(stream, r"2 packets transmitted, 2 packets received, 0\.0% packet loss")
    stats = read(stream, rf"round-trip min/avg/max/std-dev = {MS}/{MS}/{MS}/{MS} ms")
    expected = (min(times), sum(times) / 2, max(times), abs(times[0] - times[1]) / 2)
    # Each printed RTT and its aggregate were independently rounded to 0.001 ms.
    require(all(abs(float(actual) - wanted) <= 0.00101 for actual, wanted in zip(stats, expected)))
    return IPv6Address(source), target, int(timeout is not None)


def mesh_echo(stream, previous):
    (target,) = read(stream, rf"ot ping {IP} 32 1 1 64 1")
    sender, seq, hlim, ms = read(stream, rf"40 bytes from {IP}: icmp_seq=([0-9]{{1,5}}) "
                                          r"hlim=([0-9]{1,3}) time=([0-9]{1,5})ms")
    target = IPv6Address(target)
    require(IPv6Address(sender) == target and 1 <= int(hlim) <= 255)
    seq = int(seq)
    require(seq <= 65535 and (previous is None or seq == (previous + 1) % 65536))
    read(stream, r"1 packets transmitted, 1 packets received\. Packet loss = 0\.0%\. "
                 rf"Round-trip min/avg/max = {ms}/{ms}\.000/{ms} ms\.")
    read(stream, "Done")
    require(stream.read(9) == "open-br> ")
    return target, seq


def verify_probes(directory: Path, rounds: int, *, round_times=None, prefix_only=False, routes=None):
    """Check complete captures, or an explicitly diagnostic prefix of a live run.

    Optional round_times are aware UTC completion datetimes for the requested
    rounds. Callers using prefix_only must label the result diagnostic.
    """
    if type(prefix_only) is not bool:
        raise ValueError("invalid prefix flag")
    if type(rounds) is not int or rounds <= 0:
        raise ValueError("expected a positive number of probe rounds")
    if round_times is not None:
        if (not isinstance(round_times, (list, tuple)) or len(round_times) != rounds
                or any(not isinstance(t, datetime) or t.utcoffset() != timedelta(0) for t in round_times)
                or any(a >= b for a, b in zip(round_times, round_times[1:]))):
            raise ValueError("expected increasing UTC round completion times")
    previous = [None, None]
    endpoints = None
    seen = set()
    timeouts = 0
    try:
        if routes is not None:
            lan, omr = map(IPv6Network, routes)
            require(lan != omr and lan.prefixlen == omr.prefixlen == 64)
        require(all((directory / name).is_file() for name in ("wired.txt", "mesh.txt")))
        with (directory / "wired.txt").open(encoding="ascii", errors="replace") as wired, \
             (directory / "mesh.txt").open(encoding="ascii", errors="replace") as mesh:
            for index in range(rounds):
                sizes = (8, 1232) if index % 2 else (1232, 8)
                completed = None if round_times is None else round_times[index]
                (host, a, first), (other, b, second) = [wired_pair(wired, size, seen, completed) for size in sizes]
                timeouts += first + second
                c, previous[0] = mesh_echo(mesh, previous[0])
                d, previous[1] = mesh_echo(mesh, previous[1])
                current = (host, a, b, c, d)
                require(host == other and len(set(current)) == 5 and all(ip in ULA for ip in current))
                require(int(a) >> 64 == int(b) >> 64 and int(c) >> 64 == int(d) >> 64)
                if routes is not None:
                    require(host in lan and a in omr and b in omr)
                require(endpoints is None or current == endpoints)
                endpoints = current
            if not prefix_only:
                require(not wired.read(1) and not mesh.read(1))
    except (OSError, ValueError, OverflowError, ZoneInfoNotFoundError):
        raise ValueError("missing, incomplete or inconsistent soak probe evidence") from None
    return dict(rounds=rounds, wired_replies=4 * rounds, mesh_replies=2 * rounds,
                wired_8_replies=2 * rounds, wired_1232_replies=2 * rounds,
                wired_interim_timeouts=timeouts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--rounds", type=int, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(verify_probes(args.directory, args.rounds)))
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
