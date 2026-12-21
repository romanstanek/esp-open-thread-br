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


def gateway(peer):
    try:
        route = subprocess.run(["route", "-n", "get", "-inet6", peer],
                               text=True, capture_output=True, timeout=3)
    except subprocess.TimeoutExpired:
        return "-", "timeout"
    fields = dict(re.findall(r"^\s*(gateway|interface):\s*(\S+)", route.stdout, re.M))
    return fields.get("interface", "-"), fields.get("gateway", "-")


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
    if not re.search(rf"(?m)^{count} packets? transmitted\b", output):
        raise SystemExit("Incomplete probe run: " + output[-500:])
    return {int(n) for n in re.findall(r"\bicmp_seq=(\d+)\s+hlim=", output)
            if int(n) < count}


def slow_replies(output, count):
    # Count a sequence once, using its first valid reply even if duplicated.
    timings = {}
    for seq, ms in re.findall(r"\bicmp_seq=(\d+)\s+hlim=\d+\s+time=([0-9.]+) ms", output):
        if int(seq) < count:
            timings.setdefault(int(seq), float(ms))
    return {seq: ms for seq, ms in timings.items() if ms >= 1000}


def arrival_gaps(output, count):
    """Intervals between first arrivals, preserving reordering across midnight."""
    seen = set()
    intervals = []
    offset = 0
    previous = None
    for line in output.splitlines():
        reply = re.search(r"\bicmp_seq=(\d+)\s+hlim=", line)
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


def replay(directory):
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
    print(routes, end="")
    return report(output, count)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("peer", nargs="?", type=ipaddress.IPv6Address)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--capture", type=Path, help="save a live trial in a new directory")
    mode.add_argument("--replay", type=Path, help="summarize a saved trial offline")
    parser.add_argument("--interface", default="en0")
    parser.add_argument("--count", type=int, default=300)
    parser.add_argument("--payload", type=int, default=8)
    args = parser.parse_args()
    if args.replay:
        if args.peer:
            parser.error("Replay uses the saved trial only. Omit the peer.")
        return replay(args.replay)
    if not args.peer:
        parser.error("A live trial requires a peer")
    if not 1 <= args.count <= 65535 or not 8 <= args.payload <= 1232:
        parser.error("Use 1..65535 packets and 8..1232 payload bytes")
    peer = str(args.peer)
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
