#!/usr/bin/env python3
"""Observe one macOS IPv6 failover trial. Never configure routes or devices."""
import argparse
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("peer", type=ipaddress.IPv6Address)
    parser.add_argument("--interface", default="en0")
    parser.add_argument("--count", type=int, default=300)
    parser.add_argument("--payload", type=int, default=8)
    args = parser.parse_args()
    if not 1 <= args.count <= 65535 or not 8 <= args.payload <= 1232:
        parser.error("Use 1..65535 packets and 8..1232 payload bytes")
    peer = str(args.peer)
    interface, hop = gateway(peer)
    if interface != args.interface or not hop.startswith("fe80:"):
        parser.error("Expected a link-local gateway on the selected interface")
    # Bind probes to the test link even if a default route appears during loss.
    cmd = ["ping6", "--apple-time", "-n", "-B", interface, "-c", str(args.count), "-s", str(args.payload), peer]
    start = time.monotonic()
    last = None
    # A pipe read only at the end would block the sender on long trials.
    with tempfile.TemporaryFile(mode="w+") as log, subprocess.Popen(
        cmd, stdout=log, stderr=subprocess.STDOUT, text=True
    ) as ping:
        try:
            while ping.poll() is None:
                route = gateway(peer)
                if route != last:
                    print(f"{time.monotonic()-start:.2f}s route", *route, flush=True)
                    last = route
                time.sleep(0.25)
        finally:
            if ping.poll() is None:
                ping.terminate()
        log.seek(0)
        output = log.read()
    received = replies(output, args.count)
    print(f"{len(received)}/{args.count} replies, missing sequence ranges {gaps(received, args.count)}")
    summarize_gaps(output, received, args.count)
    late = slow_replies(output, args.count)
    print(f"Replies taking at least one probe interval (sequence to RTT in ms): {late}")
    return 0 if len(received) == args.count else 1


if __name__ == "__main__":
    raise SystemExit(main())
