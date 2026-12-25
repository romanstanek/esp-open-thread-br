"""Offline verification of paired macOS ping6 and OpenThread CLI soak logs.

A round contains two two-probe wired runs and two one-probe mesh runs.
Slot order identifies the streams. The logs alone cannot authenticate
the boards or establish the time elapsed between rounds.
An interim macOS timeout is counted only when both replies arrive and
their timestamps, RTTs and final statistics corroborate recovery.
"""
import argparse
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from ipaddress import IPv6Address, IPv6Network
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from echo_endpoints import require_routed_pair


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


def elapsed_ms(start, end, completed):
    delta = end - start
    if completed is None:
        delta %= timedelta(days=1)  # wall time only, including midnight
    return delta.total_seconds() * 1000


def wired_pair(stream, size, seen, completed, earliest, *, nan_events=None, index=None, lost_first=False):
    source, target = read(stream, rf"PING6\({size+48}=40\+8\+{size} bytes\) {IP} --> {IP}")
    source, target = IPv6Address(source), IPv6Address(target)
    require_routed_pair(source, target)
    times, stamps = [], []
    timeout = None
    # With -c 2, macOS can print a timeout for seq 0 as it sends seq 1.
    # Both replies must still follow. Either may arrive first in this case.
    replies = {}
    arrivals = []
    elapsed = 0
    for i in range(1 if lost_first else 2):
        stamp, line = read(stream, rf"{STAMP} (.+)")
        if not i and line == "Request timeout for seq 0":
            timeout = check_stamp(stamp, completed)
            require(earliest is None or timeout >= earliest)
            stamp, line = read(stream, rf"{STAMP} (.+)")
        match = re.fullmatch(rf"{size+8} bytes from {IP}, icmp_seq=([01]) hlim=([0-9]{{1,3}}) time={MS} ms", line)
        require(match)
        sender, seq, hlim, ms = match.groups()
        seq = int(seq)
        require(seq not in replies and (timeout is not None or seq == i))
        require(IPv6Address(sender) == target and 1 <= int(hlim) <= 255)
        received = check_stamp(stamp, completed)
        require(earliest is None or received >= earliest)
        # Seq 1 starts one second into the 17 s process budget.
        require(float(ms) < 17000 - 1000 * seq)
        if earliest is not None:
            # A late reply must not conceal a send in an earlier command.
            require((received - earliest).total_seconds() * 1000 + 5 >= float(ms))
        arrivals.append(received)
        if seq == 0:
            seq0_arrival = received
        if timeout is not None:
            delay_ms = elapsed_ms(timeout, received, completed)
            require(elapsed <= delay_ms < 17000)  # collector's ping6 process timeout
            elapsed = delay_ms
            # Seq 0 was sent one interval before the notice, seq 1 at
            # the notice. Allow timer scheduling and output timestamp skew.
            age = float(ms) - delay_ms
            if seq == 0:
                require(1000 <= float(ms) < 17000 and 999 <= age <= 1100)
            else:
                require(abs(age) <= 5)
        replies[seq] = float(ms)
        times.append(float(ms))
        stamps.append(stamp)
    if lost_first:
        require(timeout is not None and set(replies) == {1} and elapsed < 16000)
        require(earliest is None or (timeout - earliest).total_seconds() >= 0.995)
    else:
        spacing = elapsed_ms(*arrivals, completed)
        require(0 <= spacing < 17000)
        if timeout is None:
            # Infer send spacing from reply timestamps and RTTs. ping6 sends
            # one second apart. Allow 5 ms output skew and scheduling delays.
            require(995 <= spacing + replies[0] - replies[1])
        # The 17 s process budget begins before send 0, even if a timeout
        # notice appears or reply 0 arrives last. Compare whole microseconds.
        tail_ms = elapsed_ms(seq0_arrival, arrivals[-1], completed)
        require(round(tail_ms * 1000) + round(replies[0] * 1000) < 17_000_000)
    # A time of day can recur on later days. Check both timestamps together.
    key = (target, *stamps, *times)
    require(key not in seen)
    seen.add(key)
    read(stream, "")
    (footer,) = read(stream, rf"--- {IP} ping6 statistics ---")
    require(IPv6Address(footer) == target)
    if lost_first:
        read(stream, r"2 packets transmitted, 1 packets received, 50\.0% packet loss")
        stats = read(stream, rf"round-trip min/avg/max/std-dev = {MS}/{MS}/{MS}/(?:nan|0\.000) ms")
        require(all(float(value) == replies[1] for value in stats))
        return source, target, True, (None, replies[1]), arrivals[-1]
    read(stream, r"2 packets transmitted, 2 packets received, 0\.0% packet loss")
    stats = read(stream, rf"round-trip min/avg/max/std-dev = {MS}/{MS}/{MS}/([0-9]{{1,6}}\.\d{{3}}|nan) ms")
    if stats[3] == "nan":
        # Observed on macOS for two identical printed RTTs. Accept only
        # when every other statistic agrees exactly, with a visible audit
        # record. Other callers (e.g. recovery trials) stay strict.
        require(nan_events is not None and times[0] == times[1] and
                all(float(value) == times[0] for value in stats[:3]))
        nan_events.append(dict(round=index, payload=size, rtt_ms=times[0]))
    else:
        expected = (min(times), sum(times) / 2, max(times), abs(times[0] - times[1]) / 2)
        # Each printed RTT and its aggregate were independently rounded to 0.001 ms.
        require(all(abs(float(actual) - wanted) <= 0.00101 for actual, wanted in zip(stats, expected)))
    return source, target, timeout is not None, (replies[0], replies[1]), arrivals[-1]


def mesh_echo(stream, previous, *, lost=False):
    (target,) = read(stream, rf"ot ping {IP} 32 1 1 64 1")
    target = IPv6Address(target)
    expected = None if previous is None else (previous + 1) % 65536
    if lost:
        # A transmitted echo consumes a sequence even without a reply.
        # Until the first observed reply there is no sequence anchor.
        read(stream, r"1 packets transmitted, 0 packets received\. Packet loss = 100\.0%\.")
        read(stream, "Done")
        require(stream.read(9) == "open-br> ")
        return target, expected, None
    sender, seq, hlim, ms = read(stream, rf"40 bytes from {IP}: icmp_seq=([0-9]{{1,5}}) "
                                          r"hlim=([0-9]{1,3}) time=([0-9]{1,5})ms")
    require(IPv6Address(sender) == target and 1 <= int(hlim) <= 255)
    seq = int(seq)
    require(seq <= 65535 and (expected is None or seq == expected))
    read(stream, r"1 packets transmitted, 1 packets received\. Packet loss = 0\.0%\. "
                 rf"Round-trip min/avg/max = {ms}/{ms}\.000/{ms} ms\.")
    read(stream, "Done")
    require(stream.read(9) == "open-br> ")
    require(int(ms) <= 1300)  # collector waits 1.3 s for the CLI
    return target, seq, int(ms)


def latency_summary(values):
    """Nearest-rank percentiles in milliseconds, without interpolated RTTs."""
    ordered = sorted(values)
    n = len(ordered)
    return dict(count=n, p50_ms=ordered[(50*n-1)//100], p95_ms=ordered[(95*n-1)//100],
                p99_ms=ordered[(99*n-1)//100], max_ms=ordered[-1],
                at_least_1s=sum(t >= 1000 for t in ordered))


def by_payload_order(rounds, slow, slow_mesh, losses):
    """Count every outlier before truncating the detailed event lists."""
    result = []
    for parity, (s3, waveshare) in enumerate(((1232, 8), (8, 1232))):
        count = (rounds + 1 - parity) // 2
        if not count:
            continue
        wired = [event["round"] for event in slow if event["round"] % 2 == parity]
        mesh = [event["round"] for event in slow_mesh if event["round"] % 2 == parity]
        missing = [event["round"] for event in losses if event["round"] % 2 == parity]
        result.append(dict(s3_payload=s3, waveshare_payload=waveshare, rounds=count,
                           wired_at_least_1s=len(wired), wired_slow_rounds=len(set(wired)),
                           mesh_at_least_1s=len(mesh), mesh_losses=len(missing),
                           shared_outlier_rounds=len(set(wired).intersection(mesh + missing))))
    return result


def verify_probes(directory: Path, rounds: int, *, round_times=None, prefix_only=False, routes=None,
                  round_starts=None, latency=False, boundary=None, mesh_losses=None, mesh_rtts=None,
                  wired_losses=None, closed_wired=False):
    """Check complete captures, or an explicitly diagnostic prefix of a live run.

    Optional round_times are aware UTC completion datetimes for the requested
    rounds. Optional round_starts are the earliest allowed UTC timestamps.
    Callers using prefix_only must label the result diagnostic. With latency
    enabled, stream names assume the documented fixed collector order.
    The optional boundary mapping is private comparison state. Never include
    it in reports because it holds the ordered IPv6 addresses.
    Diagnostic only: mesh_losses maps zero-based rounds to the exact set of
    failed directions ("m" from MP10, "p" from P4). A loss requires a complete
    CLI timeout record. Unobserved boundary sequences are returned as None.
    In diagnostics wired_losses identifies first-ping losses by
    round and scheduled peer/payload key. Sequence 1 must still arrive.
    A closed wired diagnosis checks the complete 48-hour transcript.
    An empty mesh_rtts list receives (MP10, P4) RTTs in ms by sender, with
    None for each validated timeout, only after the whole replay succeeds.
    """
    if type(prefix_only) is not bool:
        raise ValueError("invalid prefix flag")
    if type(rounds) is not int or rounds <= 0:
        raise ValueError("expected a positive number of probe rounds")
    require(mesh_rtts is None or (isinstance(mesh_rtts, list) and not mesh_rtts))
    validated = [] if mesh_rtts is not None else None
    require(type(closed_wired) is bool)
    if closed_wired:
        require(not prefix_only and rounds == 48 * 60 * 60 // 30 and wired_losses and
                round_times is not None and round_starts is not None)
    if wired_losses is not None:
        require((prefix_only or closed_wired) and boundary is None and isinstance(wired_losses, dict))
        for i, keys in wired_losses.items():
            require(type(i) is int and 0 <= i < rounds and isinstance(keys, set) and keys)
            require(keys <= ({"s8", "w1232"} if i % 2 else {"s1232", "w8"}))
    wired_losses = wired_losses or {}
    missing_wired = []
    if mesh_losses is None:
        mesh_losses = {}
    require(isinstance(mesh_losses, dict) and all(
        type(i) is int and 0 <= i < rounds and isinstance(keys, set) and keys and keys <= {"m", "p"}
        for i, keys in mesh_losses.items()))
    if round_times is not None:
        if (not isinstance(round_times, (list, tuple)) or len(round_times) != rounds
                or any(not isinstance(t, datetime) or t.utcoffset() != timedelta(0) for t in round_times)
                or any(a >= b for a, b in zip(round_times, round_times[1:]))):
            raise ValueError("expected increasing UTC round completion times")
    if round_starts is not None:
        require(round_times is not None and isinstance(round_starts, (list, tuple)) and
                len(round_starts) == rounds and
                all(isinstance(t, datetime) and t.utcoffset() == timedelta(0) and t <= end
                    for t, end in zip(round_starts, round_times)))
    timings = defaultdict(list)
    slow, slow_mesh = [], []
    previous = [None, None]
    endpoints = None
    seen = set()
    timeouts = 0
    nan_events = []
    losses = []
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
                earliest = round_times[index - 1] if index and completed else None
                if round_starts is not None:
                    earliest = max(earliest or round_starts[index], round_starts[index])
                absent = wired_losses.get(index, ())
                host, a, first, s3, last = wired_pair(
                    wired, sizes[0], seen, completed, earliest, nan_events=nan_events, index=index,
                    lost_first=f"s{sizes[0]}" in absent)
                other, b, second, wave, final_reply = wired_pair(
                    wired, sizes[1], seen, completed, last if completed else None, nan_events=nan_events, index=index,
                    lost_first=f"w{sizes[1]}" in absent)
                for board, size, pair in zip(("s3", "waveshare"), sizes, (s3, wave)):
                    if pair[0] is None:
                        missing_wired.append(dict(round=index, board=board, payload=size, seq=0,
                                                  other_seq_ms=pair[1]))
                # Only a notice followed by both replies is an interim timeout.
                timeouts += (first and s3[0] is not None) + (second and wave[0] is not None)
                lost = mesh_losses.get(index, ())
                c, previous[0], mp = mesh_echo(mesh, previous[0], lost="m" in lost)
                d, previous[1], p4 = mesh_echo(mesh, previous[1], lost="p" in lost)
                last_seq = tuple(previous[i] if ms is not None else None for i, ms in enumerate((mp, p4)))
                if index == 0:
                    first_seq = last_seq
                if completed is not None:
                    # Both mesh commands run sequentially after the last wired
                    # reply. The final CLI argument sets a 1 s timeout.
                    duration = sum(1000 if ms is None else ms for ms in (mp, p4))
                    require(completed - final_reply >= timedelta(milliseconds=duration - 5))
                for direction, key, ms in (("m", "mp10_to_p4", mp), ("p", "p4_to_mp10", p4)):
                    if ms is None:
                        losses.append(dict(round=index, direction=direction))
                    elif latency:
                        timings[key].append(ms)
                    if latency and (ms is None or ms >= 1000):
                        event = losses[-1] if ms is None else dict(round=index, direction=direction, rtt_ms=ms)
                        event.update(other_direction_ms=p4 if direction == "m" else mp,
                                     s3_payload=sizes[0], s3_rtts_ms=list(s3),
                                     waveshare_payload=sizes[1], waveshare_rtts_ms=list(wave))
                        if ms is not None:
                            slow_mesh.append(event)
                if latency:
                    for peer, size, pair, notice in zip(("s3", "waveshare"), sizes,
                                                         (s3, wave), (first, second)):
                        timings[f"wired_{peer}_{size}"].extend(t for t in pair if t is not None)
                        for seq, ms in enumerate(pair):
                            if ms is not None and ms >= 1000:
                                event = dict(round=index, peer=peer, payload=size, seq=seq, rtt_ms=ms,
                                             pair_timeout_notice=notice, other_seq_ms=pair[1-seq])
                                if mp is not None:
                                    event["mp10_to_p4_ms"] = mp
                                if p4 is not None:
                                    event["p4_to_mp10_ms"] = p4
                                slow.append(event)
                current = (host, a, b, c, d)
                require(host == other and len(set(current)) == 5 and all(ip in ULA for ip in current))
                require(int(a) >> 64 == int(b) >> 64 and int(c) >> 64 == int(d) >> 64)
                # Mesh-local traffic must not use the LAN or OMR prefix.
                require(c.packed[:8] not in (host.packed[:8], a.packed[:8]))
                require(any(c.packed[8:]) and any(d.packed[8:]))
                if routes is not None:
                    require(host in lan and a in omr and b in omr)
                require(endpoints is None or current == endpoints)
                endpoints = current
                if validated is not None:
                    validated.append((mp, p4))
            if not prefix_only:
                require(not wired.read(1) and not mesh.read(1))
    except (OSError, ValueError, OverflowError, ZoneInfoNotFoundError):
        raise ValueError("missing, incomplete or inconsistent soak probe evidence") from None
    result = dict(rounds=rounds, wired_replies=4 * rounds, mesh_replies=2 * rounds - len(losses),
                  wired_8_replies=2 * rounds, wired_1232_replies=2 * rounds,
                  wired_interim_timeouts=timeouts)
    if missing_wired:
        result["wired_losses"] = missing_wired
        result["wired_replies"] -= len(missing_wired)
        for event in missing_wired:
            result[f"wired_{event['payload']}_replies"] -= 1
    if losses:
        result["mesh_losses"] = losses
    if nan_events:
        result["wired_equal_rtt_nan_stddev"] = nan_events
    if latency:
        result["by_payload_order"] = by_payload_order(rounds, slow, slow_mesh, losses)
        result["latency"] = {key: latency_summary(values) for key, values in sorted(timings.items())}
        result["mesh_at_least_1s"] = len(slow_mesh)
        result["slowest_mesh_at_least_1s"] = sorted(slow_mesh, key=lambda event: -event["rtt_ms"])[:10]
        result["wired_at_least_1s"] = len(slow)
        result["slowest_wired_at_least_1s"] = sorted(slow, key=lambda event: -event["rtt_ms"])[:10]
    if boundary is not None:
        boundary.update(endpoints=endpoints, first_seq=first_seq, last_seq=last_seq)
    if mesh_rtts is not None:
        mesh_rtts.extend(validated)
    return result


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
