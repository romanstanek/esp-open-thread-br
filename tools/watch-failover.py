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
    late = slow_replies(output, args.count)
    print(f"Replies taking at least one probe interval (sequence to RTT in ms): {late}")
    return 0 if len(received) == args.count else 1


if __name__ == "__main__":
    raise SystemExit(main())
