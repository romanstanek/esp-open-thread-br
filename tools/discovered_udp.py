#!/usr/bin/env python3
"""Probe a supplied SRP endpoint on an isolated Mac bench, without doing discovery.

python3 tools/discovered_udp.py en0 HOST CLIENT_PORT PEER private/run.jsonl --count 2 --timeout 30

Use the fresh OMR AAAA for PEER and confirm SRV port 5540. Grant the same
fixed tuple on both routers. On the Thread peer use 'ot udp open' and
'ot udp bind PEER 5540'. Only after seeing a matching receipt, issue the
'ot udp send' command in the new private log. Keep peer receipts separately.
A matching UDP echo alone cannot authenticate the peer or prove discovery.

Each request uses its full timeout in seconds to observe duplicates. Only
one exact echo per window and no unexpected traffic yields exit status 0.
The flushed JSON lines preserve partial results. Times include operator delay.
Hardware behavior remains untested.
"""
import argparse
from ipaddress import IPv6Address
import json
import os
import secrets
import socket
import sys
import time


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid trial arguments. See --help.\n")


def run(args, log, counts):
    def record(event, *, stamp=None, **fields):
        now = time.monotonic_ns() if stamp is None else stamp
        print(json.dumps(dict(event=event, time_ns=time.time_ns(), monotonic_ns=now, **fields)),
              file=log, flush=True)

    host, peer, port = str(args.host), str(args.peer), args.client_port
    record("start", interface=args.interface, host=host, port=port, peer=peer,
           service=5540, count=args.count, timeout=args.timeout)
    index = socket.if_nametoindex(args.interface)
    with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as sock:
        # Darwin's netinet6/in6.h defines IPV6_BOUND_IF even when Python omits it.
        sock.setsockopt(socket.IPPROTO_IPV6, getattr(socket, "IPV6_BOUND_IF", 125), index)
        sock.bind((host, port))
        previous = set()
        for seq in range(1, args.count + 1):
            nonce = f"OBR1-{secrets.token_hex(16)}-{seq}"
            payload = nonce.encode("ascii")
            sock.settimeout(args.timeout)
            if sock.sendto(payload, (peer, 5540)) != len(payload):
                raise OSError("short datagram")
            start = time.monotonic_ns()
            deadline = start + args.timeout * 10**9
            counts["sent"] += 1
            record("sent", stamp=start, seq=seq, nonce=nonce, reply=f"ot udp send {host} {port} {nonce}")
            matched = False
            while True:
                remaining = deadline - time.monotonic_ns()
                if remaining <= 0:
                    break
                sock.settimeout(remaining / 10**9)
                try:
                    data, source = sock.recvfrom(len(payload) + 1)
                except socket.timeout:
                    continue  # A socket timeout may precede the monotonic deadline.
                received = time.monotonic_ns()
                if IPv6Address(source[0]) != args.peer or source[1] != 5540:
                    event = "wrong_source"
                elif data in previous or received >= deadline:
                    event = "stale"
                elif data != payload:
                    event = "wrong_payload"
                elif matched:
                    event = "duplicate"
                else:
                    matched = True
                    event = "echo"
                counts[event] += 1
                record(event, stamp=received, seq=seq, elapsed_ms=round((received - start) / 10**6, 3))
                if sum(counts[k] for k in ANOMALIES) >= 32:
                    raise OSError("too many unexpected packets")
            if not matched:
                counts["timeout"] += 1
                record("timeout", seq=seq)
            record("window_end", seq=seq)
            previous.add(payload)
    record("complete", **counts)


ANOMALIES = ("wrong_source", "wrong_payload", "stale", "duplicate")


def main(argv=None):
    parser = Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("interface")
    parser.add_argument("host", type=IPv6Address)
    parser.add_argument("client_port", type=int)
    parser.add_argument("peer", type=IPv6Address)
    parser.add_argument("log")
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=30)
    args = parser.parse_args(argv)
    for address in (args.host, args.peer):
        raw = address.packed
        if (address.scope_id is not None or not any(raw[8:]) or
                not (raw[0] & 0xfe == 0xfc or raw[0] & 0xe0 == 0x20)):
            parser.error("expected unscoped global or ULA addresses")
    if (args.host.packed[:8] == args.peer.packed[:8] or not 1 <= args.client_port <= 65535 or
            not 1 <= args.count <= 20 or not 1 <= args.timeout <= 240 // args.count):
        parser.error("check prefixes, port, count and timeout")
    if sys.platform != "darwin":
        parser.exit(2, "This client requires macOS interface binding.\n")
    counts = dict.fromkeys(("sent", "echo", "timeout", *ANOMALIES), 0)
    complete = False
    try:
        with open(args.log, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as log:
            run(args, log, counts)
        complete = True
    except (OSError, KeyboardInterrupt):
        print("Trial incomplete. Check interface, socket and private log.", file=sys.stderr)
    print(json.dumps(dict(complete=complete, requested=args.count, **counts)))
    return 0 if complete and counts["echo"] == args.count and not any(counts[k] for k in ANOMALIES) else 1


if __name__ == "__main__":
    sys.exit(main())
