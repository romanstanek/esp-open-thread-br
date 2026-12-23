#!/usr/bin/env python3
"""Observe one macOS IPv6 failover trial. Never configure routes or devices."""
import argparse
from contextlib import ExitStack
from pathlib import Path
import json
import ipaddress
import re
import subprocess
import time
import tempfile

REPLY = re.compile(r"\bicmp_seq=(\d+)\s+hlim=\d+\b")


def parse_route(output, peer, *, detail=False):
    """Recognize an OMR /64 or its cached per-peer macOS route."""
    fields = {}
    for line in output.splitlines():
        key, sep, value = line.strip().partition(":")
        if not sep or key not in ("interface", "gateway", "flags", "destination", "mask"):
            continue
        if key in fields:
            raise ValueError("ambiguous route")
        fields[key] = value.strip()
    interface = fields["interface"]
    gateway = ipaddress.IPv6Address(fields["gateway"])
    target = ipaddress.IPv6Address(peer)
    destination = ipaddress.IPv6Address(fields["destination"])
    flags = fields["flags"]
    if not re.fullmatch(r"<[A-Z0-9_, ]+>", flags):
        raise ValueError("missing route flags")
    flags = {flag.strip() for flag in flags[1:-1].split(",")}
    if (not {"UP", "GATEWAY"} <= flags or flags.intersection({"REJECT", "BLACKHOLE"}) or
            not gateway.is_link_local or gateway.scope_id != interface or not interface):
        raise ValueError("unusable gateway")
    if "HOST" in flags:
        if destination != target or "mask" in fields:
            raise ValueError("wrong host route")
    elif (destination != ipaddress.IPv6Network((target, 64), strict=False).network_address or
          ipaddress.IPv6Address(fields["mask"]) != ipaddress.IPv6Address("ffff:ffff:ffff:ffff::")):
        raise ValueError("not a route to the peer prefix")
    result = (interface, str(gateway))
    return (*result, "host" if "HOST" in flags else "prefix") if detail else result


def gateway(peer, *, detail=False):
    def error(reason):
        return ("-", reason, reason) if detail else ("-", reason)

    try:
        route = subprocess.run(["route", "-n", "get", "-inet6", peer],
                               text=True, capture_output=True, timeout=3)
    except subprocess.TimeoutExpired:
        return error("timeout")
    if route.returncode:
        return error("missing")
    try:
        return parse_route(route.stdout, peer, detail=detail)
    except (ValueError, KeyError):
        return error("unusable")


def observe_pair(peers, interface, count):
    """Sample existing routes only. Gateway numbers are local to this run."""
    start = time.monotonic()
    identities, changes = {}, []
    previous = None
    totals = {"prefix": 0, "host": 0, "missing": 0, "unusable": 0, "timeout": 0, "wrong_interface": 0}
    skipped = split = 0
    for i in range(count):
        remaining = start + i - time.monotonic()
        if remaining <= -1:
            skipped += 1
            continue
        if remaining > 0:
            time.sleep(remaining)
        routes = []
        for peer in peers:
            device, hop, kind = gateway(peer, detail=True)
            if kind in ("prefix", "host") and device != interface:
                kind = "wrong_interface"
            totals[kind] += 1
            routes.append(identities.setdefault(hop, len(identities) + 1) if kind in ("prefix", "host") else None)
        if all(routes) and routes[0] != routes[1]:
            split += 1
        if previous != routes:
            changes.append(dict(sample=i, elapsed_s=round(time.monotonic() - start, 3), gateways=routes))
            previous = routes
    return dict(diagnostic_only=True, requested=count, skipped=skipped, lookups=totals,
                distinct_gateways=len(identities), split_samples=split, changes=changes,
                elapsed_s=round(time.monotonic() - start, 3))


def gaps(received, count):
    missing = []
    start = None
    for seq in range(count + 1):
        if seq < count and seq not in received:
            if start is None:
                start = seq
        elif start is not None:
            missing.append((start, seq - 1))
            start = None
    return missing


def replies(output, count):
    totals = re.findall(r"(?m)^(\d+) packets? transmitted\b", output)
    if totals != [str(count)]:
        raise SystemExit("Incomplete probe run: expected one matching transmission summary")
    received = set(first_rtts(output, count))
    summary = re.search(r"(?m)^\d+ packets? transmitted,\s*(\d+) packets? received\b", output)
    if summary and int(summary[1]) != len(received):
        raise SystemExit("Incomplete probe run: received count disagrees with unique replies")
    return received


def first_rtts(output, count):
    """Missing timing on a first reply cannot be repaired by a duplicate."""
    timings = {}
    for line in output.splitlines():
        match = REPLY.search(line)
        if not match:
            continue
        seq = int(match[1])
        if seq < count and seq not in timings:
            rtt = re.search(r"\btime=(\d+(?:\.\d+)?) ms\b", line[match.end():])
            timings[seq] = float(rtt[1]) if rtt else None
    return timings


def slow_replies(output, count):
    return {seq: ms for seq, ms in first_rtts(output, count).items() if ms is not None and ms >= 1000}


PHASES = ("baseline", "gateway", "between", "election", "after")


def phase_cuts(count, boundaries):
    """Use observed send sequences, never estimate sequences from elapsed time."""
    fault, handoff, promotion, settled = boundaries
    if not 0 < fault <= handoff <= promotion <= settled < count:
        raise SystemExit("Expected 0 < fault <= handoff <= promotion <= settled < probe count")
    return (0, *boundaries, count)


def summarize_windows(output, count, boundaries):
    times = first_rtts(output, count)
    cuts = phase_cuts(count, boundaries)
    for label, start, stop in zip(("baseline", "gateway", "between", "election", "after"), cuts, cuts[1:]):
        if start == stop:
            print(f"{label} no probes sent")
            continue
        values = [times[seq] for seq in range(start, stop) if seq in times]
        known = [ms for ms in values if ms is not None]
        peak = f"{max(known):.3f}" if known else "unknown"
        print(f"{label} seq={start}..{stop-1} replies={len(values)}/{stop-start} "
              f"missing={stop-start-len(values)} late={sum(ms >= 1000 for ms in known)} "
              f"untimed={len(values)-len(known)} max_rtt_ms={peak}")


def longest_consecutive_misses(received, start, stop):
    longest = run = 0
    for seq in range(start, stop):
        if seq not in received:
            run += 1
            longest = max(longest, run)
        else:
            run = 0
    return longest


def enforce_phase_misses(output, count, boundaries, limits):
    """Cap consecutive misses inside each observed phase. Empty phases are ambiguous."""
    if len(limits) != len(PHASES) or any(type(limit) is not int or limit < 0 for limit in limits):
        raise SystemExit("Expected five non-negative consecutive miss limits")
    received = replies(output, count)
    cuts = phase_cuts(count, boundaries)
    ok = True
    for label, start, stop, limit in zip(PHASES, cuts, cuts[1:], limits):
        if start == stop:
            raise SystemExit(f"Ambiguous phase {label}: no probes sent")
        longest = longest_consecutive_misses(received, start, stop)
        phase_ok = longest <= limit
        ok = ok and phase_ok
        print(f"{label} consecutive_misses={longest} limit={limit} {'PASS' if phase_ok else 'FAIL'}")
    return ok


def arrival_gaps(output, count):
    """Intervals between first arrivals, preserving reordering across midnight."""
    seen = set()
    intervals = []
    offset = 0
    previous = None
    for line in output.splitlines():
        reply = REPLY.search(line)
        if not reply:
            continue
        seq = int(reply[1])
        if seq >= count or seq in seen:
            continue
        seen.add(seq)
        stamp = re.search(r"\b(\d{2}):(\d{2}):(\d{2}\.\d+)", line[:reply.start()])
        if not stamp:
            return None
        now = offset + int(stamp[1]) * 3600 + int(stamp[2]) * 60 + float(stamp[3])
        if previous:
            last, prior = previous
            if now < last - 43200:
                offset += 86400
                now += 86400
            if now < last:
                return None
            intervals.append((now - last, prior, seq))
        previous = now, seq
    return intervals


def summarize_gaps(output, received, count):
    missing = gaps(received, count)
    longest = max((end - start + 1 for start, end in missing), default=0)
    print(f"Longest run of missing probes: {longest}")
    for start, end in missing:
        recovery = end + 1 if end + 1 < count else "not observed"
        print(f"Missing {start}..{end}, next received sequence {recovery}")
    intervals = arrival_gaps(output, count)
    if intervals:
        seconds, prior, seq = max(intervals, key=lambda item: item[0])
        print(f"Longest interval between replies: {seconds:.3f}s (sequence {prior} to {seq})")
    else:
        print("Reply interval unavailable (need two timestamped replies and a stable clock)")


def report(output, count):
    received = replies(output, count)
    print(f"{len(received)}/{count} replies, missing sequence ranges {gaps(received, count)}")
    summarize_gaps(output, received, count)
    late = slow_replies(output, count)
    print(f"Replies taking at least one probe interval (sequence to RTT in ms): {late}")
    return 0 if len(received) == count else 1


def timely(output, count):
    """Require exactly one timed reply per probe, below the 1 Hz interval."""
    times = first_rtts(output, count)
    sequences = REPLY.findall(output)
    extra = len(sequences) - len(times)
    untimed = sum(ms is None for ms in times.values())
    late = sum(ms is not None and ms >= 1000 for ms in times.values())
    summary = re.search(r"(?m)^\d+ packets? transmitted,\s*\d+ packets? received\b(.*)$", output)
    duplicates = "(DUP!)" in output or (summary and re.search(r"\b[1-9]\d* duplicates?\b", summary[1]))
    ok = bool(summary and len(times) == count and not (extra or duplicates or untimed or late))
    print(f"Timely replies {'PASS' if ok else 'FAIL'} missing={count-len(times)} "
          f"late={late} untimed={untimed} extra={extra} duplicate_marker={int(bool(duplicates))} "
          f"summary={int(bool(summary))}")
    return ok


def check_probe_identity(metadata, output):
    """Bind saved macOS ping6 output to the requested peer and payload."""
    if set(metadata) == {"count"}:
        return  # Legacy sequence-only summaries have no endpoint metadata.
    size = metadata.get("payload")
    if type(size) is not int or not 8 <= size <= 1232 or not isinstance(metadata.get("peer"), str):
        raise SystemExit("Invalid trial capture: missing or invalid peer or payload")
    headers = [line for line in output.splitlines() if line.startswith("PING6(")]
    header = len(headers) == 1 and re.fullmatch(
        rf"PING6\({size+48}=40\+8\+{size} bytes\) \S+ --> (\S+)", headers[0])
    try:
        peer = ipaddress.IPv6Address(metadata["peer"])
        if not header or ipaddress.IPv6Address(header[1]) != peer:
            raise ValueError
        for line in output.splitlines():
            # Use the same reply marker as first_rtts. Route errors and
            # interim timeouts may legitimately lack a reply address.
            reply = REPLY.search(line)
            if reply:
                source = re.fullmatch(rf"(?:\d{{2}}:\d{{2}}:\d{{2}}\.\d+\s+)?{size+8} bytes from (\S+),\s+",
                                      line[:reply.start()])
                if not source or ipaddress.IPv6Address(source[1]) != peer:
                    raise ValueError
    except ValueError:
        raise SystemExit("Invalid trial capture: ping6 peer or payload mismatch") from None


def replay(directory, windows=None, require_timely=False, max_consecutive_misses=None):
    # Never use a saved address or interface to launch a new probe.
    try:
        metadata = json.loads((directory / "trial.json").read_text())
        count = metadata["count"]
        if type(count) is not int or not 1 <= count <= 65535:
            raise ValueError("invalid probe count")
        routes = (directory / "routes.log").read_text()
        output = (directory / "ping.log").read_text()
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f"Invalid trial capture: {error}") from error
    check_probe_identity(metadata, output)
    print(routes, end="")
    status = report(output, count)
    if windows:
        summarize_windows(output, count, windows)
    if max_consecutive_misses is not None:
        if not windows:
            raise SystemExit("Consecutive miss limits require explicit phase windows")
        if not enforce_phase_misses(output, count, windows, max_consecutive_misses):
            return 1
        # Expected handoff loss can still satisfy the per-phase consecutive caps.
        status = 0
    if require_timely and not timely(output, count):
        return 1
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("peer", nargs="?", type=ipaddress.IPv6Address)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--capture", type=Path, help="save a live trial in a new directory")
    mode.add_argument("--replay", type=Path, help="summarize a saved trial offline")
    mode.add_argument("--observe-pair", type=ipaddress.IPv6Address, metavar="SECOND_PEER",
                      help="sample both macOS routes once per second without sending pings")
    parser.add_argument("--windows", nargs=4, type=int, metavar=("FAULT", "HANDOFF", "PROMOTION", "SETTLED"),
                        help="first probe sequence of each observed phase (replay only)")
    parser.add_argument("--require-timely", action="store_true",
                        help="require one reply below 1000 ms for every probe (replay only)")
    parser.add_argument("--max-consecutive-misses", nargs=5, type=int,
                        metavar=("BASELINE", "GATEWAY", "BETWEEN", "ELECTION", "AFTER"),
                        help="maximum consecutive missed probes in each observed phase "
                             "(replay with --windows only)")
    parser.add_argument("--interface", default="en0")
    parser.add_argument("--count", type=int, default=300)
    parser.add_argument("--payload", type=int, default=8)
    args = parser.parse_args()
    if args.replay:
        if args.peer:
            parser.error("Replay uses the saved trial only. Omit the peer.")
        if args.max_consecutive_misses is not None and not args.windows:
            parser.error("--max-consecutive-misses requires --windows")
        return replay(args.replay, args.windows, args.require_timely, args.max_consecutive_misses)
    if args.windows or args.require_timely or args.max_consecutive_misses is not None:
        parser.error("--windows, --require-timely and --max-consecutive-misses require --replay")
    if not args.peer:
        parser.error("A live trial requires a peer")
    if not 1 <= args.count <= 65535 or not 8 <= args.payload <= 1232:
        parser.error("Use 1..65535 packets and 8..1232 payload bytes")
    peer = str(args.peer)
    if args.observe_pair is not None:
        second = args.observe_pair
        if (args.peer == second or args.peer.scope_id or second.scope_id or
                not any(args.peer in ipaddress.IPv6Network(prefix) for prefix in ("fc00::/7", "2000::/3")) or
                second not in ipaddress.IPv6Network((args.peer, 64), strict=False)):
            parser.error("Expected two distinct unicast Thread peers on one /64")
        result = observe_pair((peer, str(second)), args.interface, args.count)
        print(json.dumps(result))
        return int(result["lookups"]["host"] + result["lookups"]["prefix"] != 2 * args.count)
    interface, hop = gateway(peer)
    if interface != args.interface or not hop.startswith("fe80:"):
        parser.error("Expected a link-local gateway on the selected interface")
    # Bind probes to the test link even if a default route appears during loss.
    cmd = ["ping6", "--apple-time", "-n", "-B", interface, "-c", str(args.count), "-s", str(args.payload), peer]
    with ExitStack() as files:
        routes = None
        if args.capture:
            try:
                args.capture.mkdir(mode=0o700, parents=True)
                metadata = dict(peer=peer, interface=interface, count=args.count, payload=args.payload,
                                start_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
                (args.capture / "trial.json").write_text(json.dumps(metadata) + "\n")
                routes = files.enter_context((args.capture / "routes.log").open("x"))
                log = files.enter_context((args.capture / "ping.log").open("x+"))
            except OSError as error:
                parser.error(f"Cannot create new trial capture: {error}")
        else:
            log = files.enter_context(tempfile.TemporaryFile(mode="w+"))
        start = time.monotonic()
        last = None
        # Write directly to a file so the sender cannot block on a full pipe.
        with subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, text=True) as ping:
            try:
                while ping.poll() is None:
                    route = gateway(peer)
                    if route != last:
                        line = f"{time.monotonic()-start:.2f}s route {route[0]} {route[1]}"
                        print(line, flush=True)
                        if routes:
                            print(line, file=routes, flush=True)
                        last = route
                    time.sleep(0.25)
            finally:
                if ping.poll() is None:
                    ping.terminate()
        log.seek(0)
        output = log.read()
    return report(output, args.count)


if __name__ == "__main__":
    raise SystemExit(main())
