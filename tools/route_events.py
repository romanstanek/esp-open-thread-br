"""Passive Darwin IPv6 routing socket diagnostics for a single lab OMR."""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import datetime
from ipaddress import IPv6Address, IPv6Network
import json
import math
import os
from pathlib import Path
import socket
import struct
import sys
import time

KINDS = {1: "add", 2: "delete", 3: "change", 4: "get", 6: "redirect", 7: "miss"}
HEADER = 92  # Darwin net/route.h rt_msghdr, including 14 uint32_t metrics
INTERVAL = 10


def require(ok):
    if not ok:
        raise ValueError("invalid route event evidence")


def decode(packet, prefix, index):
    """Decode Darwin RTM_VERSION 5. Never retain unrelated messages."""
    require(len(packet) >= 4)
    length, version, kind = struct.unpack_from("<HBB", packet)
    require(length == len(packet) and version == 5)
    if kind not in KINDS:
        return None
    require(length >= HEADER)
    interface, flags, bits, error = struct.unpack_from("<H2xII8xi", packet, 4)
    if not bits & 1:
        return None
    attrs = {}
    pos = HEADER
    for bit in (1, 2, 4):  # DST, GATEWAY, NETMASK are first, in this order.
        if bits & bit:
            require(pos < length)
            size = packet[pos]
            attrs[bit] = packet[pos:pos + size]
            pos += max(4, (size + 3) & ~3)
            require(pos <= length)
    dst = attrs[1]
    if len(dst) < 2 or dst[1] != 30:  # Darwin AF_INET6
        return None
    require(len(dst) == 28)
    address = IPv6Address(dst[8:24])
    if address not in prefix:
        return None
    if flags & 4:
        target = "host"
    elif 4 in attrs:
        # Masks may be compact and their family byte is not authoritative.
        mask = attrs[4][8:24].ljust(16, b"\0")
        if mask != prefix.netmask.packed or address != prefix.network_address:
            return None
        target = "prefix"
    else:
        target = "lookup"
    gateway = None
    match = interface == index
    hop = attrs.get(2, b"")
    if len(hop) >= 2 and hop[1] == 30:
        require(len(hop) == 28)
        if IPv6Address(hop[8:24]).is_link_local:
            # Darwin may put the index in both the second IPv6 word
            # (KAME) and sin6_scope_id. Neither is part of the gateway ID.
            embedded = int.from_bytes(hop[10:12], "big")
            scope = int.from_bytes(hop[24:28], "little")
            match = match and embedded in (0, index) and scope in (0, index)
            gateway = str(IPv6Address(hop[8:10] + b"\0\0" + hop[12:24]))
    return dict(kind=KINDS[kind], target=target, destination=str(address), gateway=gateway,
                interface_match=match, error=error, flags=flags)


def check_index(sample, index):
    # Legacy tables name the interface but lack its Darwin index.
    if "interface_index" not in sample:
        return False
    require(type(sample["interface_index"]) is int and sample["interface_index"] == index)
    return True


def observe(table, path, seconds):
    require(sys.platform == "darwin" and 0 < seconds <= 8 * 86400)
    with table.open() as source:
        first = json.loads(source.readline())
    prefix = IPv6Network(first["prefix"])
    require(prefix.prefixlen == 64 and prefix.network_address.packed[0] == 0xfd)
    name = first["interface"]
    index = socket.if_nametoindex(name)
    check_index(first, index)
    with socket.socket(socket.AF_ROUTE, socket.SOCK_RAW, socket.AF_INET6) as sock, \
            open(path, "x", opener=lambda p, f: os.open(p, f, 0o600)) as out:
        started = time.monotonic()
        sequence = 0

        def emit(**fields):
            nonlocal sequence
            row = dict(seq=sequence, at=time.time(), elapsed=time.monotonic() - started, **fields)
            print(json.dumps(row), file=out, flush=True)
            sequence += 1

        emit(kind="start", interface=name, prefix=str(prefix), index=index)
        beat = started + INTERVAL
        while True:
            now = time.monotonic()
            if now >= started + seconds:
                require(socket.if_nametoindex(name) == index)
                emit(kind="end")
                return
            if now >= beat:
                require(socket.if_nametoindex(name) == index)
                emit(kind="heartbeat")
                beat = now + INTERVAL
                continue
            sock.settimeout(min(beat, started + seconds) - now)
            try:
                # CPython cannot decode AF_ROUTE sender addresses with recvmsg.
                # The receive buffer exceeds the 16-bit rtm_msglen maximum.
                packet = sock.recv(65536)
            except TimeoutError:
                continue
            event = decode(packet, prefix, index)
            if event:
                emit(**event)


def summarize(rows, samples, at=None, peer=None):
    """Compare receipt times with validated table samples, without identifying the host."""
    require(len(rows) >= 2)
    first, last = rows[0], rows[-1]
    prefix = IPv6Network(samples[0]["prefix"])
    require(first["kind"] == "start" and first["prefix"] == str(prefix)
            and first["interface"] == samples[0]["interface"]
            and type(first["index"]) is int and first["index"] > 0)
    times = [r["at"] for r in samples]
    labels = {}
    verified = "interface_index" in samples[0]
    for sample in samples:
        require(check_index(sample, first["index"]) == verified)
        for hop in sample["gateways"]:
            if hop != "on-link":
                labels.setdefault(hop, len(labels) + 1)
    stamp = None
    if at is not None:
        when = datetime.fromisoformat(at.replace("Z", "+00:00"))
        require(when.tzinfo is not None)
        stamp = when.timestamp()
    counts = Counter()
    near = []
    matched = unmatched = unbracketed = 0
    previous = first
    beat = 0
    for i, row in enumerate(rows):
        kind, elapsed, receipt = row["kind"], row["elapsed"], row["at"]
        require(type(row["seq"]) is int and row["seq"] == i and
                all(type(t) in (int, float) and math.isfinite(t) for t in (elapsed, receipt)) and
                previous["at"] <= receipt and previous["elapsed"] <= elapsed and
                0 <= elapsed - beat <= INTERVAL + 5 and
                abs((receipt - first["at"]) - (elapsed - first["elapsed"])) < 1)
        previous = row
        common = {"seq", "at", "elapsed", "kind"}
        if not i:
            require(row.keys() == common | {"prefix", "interface", "index"} and elapsed < 1)
            continue
        if kind in ("heartbeat", "end"):
            require(row.keys() == common and (kind != "end" or i == len(rows) - 1))
            beat = elapsed
            continue
        require(kind in KINDS.values() and row.keys() == common | {
            "destination", "error", "flags", "gateway", "interface_match", "target"})
        target, hop, flags, error = row["target"], row["gateway"], row["flags"], row["error"]
        require(type(flags) is int and 0 <= flags < 2**32 and type(error) is int and 0 <= error < 2**31
                and type(row["interface_match"]) is bool and target in ("host", "lookup", "prefix")
                and (target == "host") == bool(flags & 4))
        dest = IPv6Address(row["destination"])
        require(str(dest) == row["destination"] and dest.scope_id is None and dest in prefix
                and (target != "prefix" or dest == prefix.network_address))
        if hop is not None:
            gateway = IPv6Address(hop)
            require(str(gateway) == hop and gateway.scope_id is None and gateway.is_link_local)
            labels.setdefault(hop, len(labels) + 1)
        counts[kind + "_" + target] += 1
        left, right = bisect_left(times, receipt) - 1, bisect_right(times, receipt)
        bracketed = left >= 0 and right < len(times)
        matching = None
        if not bracketed:
            unbracketed += 1
        elif kind == "get" and not error and target in ("prefix", "host"):
            # A tied snapshot can contradict both strict time bounds.
            matching = (hop is not None and row["interface_match"] and flags & 3 == 3
                        and not flags & 0x1008
                        and all(hop in samples[j]["gateways"] for j in range(left, right + 1)))
            if matching:
                matched += 1
            else:
                unmatched += 1
        if stamp is not None and abs(receipt - stamp) <= 2:
            near.append(dict(offset_s=round(receipt - stamp, 6), kind=kind, target=target,
                             gateway=labels.get(hop), interface_match=row["interface_match"], error=error))
            if kind == "get":
                near[-1].update(flags=flags, matching_both_samples=matching)
            if peer is not None and target != "prefix":
                near[-1]["same_destination"] = dest == peer
    require(first["at"] < times[-1] and last["at"] > times[0])
    result = dict(diagnostic_only=True, ended=last["kind"] == "end", span_s=round(last["elapsed"], 3),
                  counts=dict(counts), unbracketed=unbracketed, interface_index_verified=verified,
                  gets_matching_both_samples=matched, gets_not_matching_both_samples=unmatched)
    if stamp is not None:
        require(first["at"] < stamp - 2 and last["at"] > stamp + 2)
        result["within_two_seconds"] = near
    return result


def overlap(left, right):
    """Compare ordered Darwin notifications strictly inside both table and event spans.

    Callers validate both table sequences first. Equal decoded notifications
    need not identify a unique kernel request, especially for repeated GETs.
    """
    reports = [summarize(rows, samples) for samples, rows in (left, right)]
    require(left[0] != right[0] and left[1] != right[1])
    a, b = left[1][0], right[1][0]
    require(all(a[key] == b[key] for key in ("prefix", "interface", "index")))
    streams = (*left, *right)
    start = max(stream[0]["at"] for stream in streams)
    stop = min(stream[-1]["at"] for stream in streams)
    require(start < stop)
    x, y = ([row for row in rows if start < row["at"] < stop and row["kind"] in KINDS.values()]
            for rows in (left[1], right[1]))
    require(x and y)

    def payload(row):
        return {k: v for k, v in row.items() if k not in ("at", "seq", "elapsed")}

    same = len(x) == len(y) and all(payload(i) == payload(j) for i, j in zip(x, y))
    return dict(diagnostic_only=True, overlap_s=round(stop - start, 3),
                ended=[r["ended"] for r in reports],
                interface_index_verified=[r["interface_index_verified"] for r in reports],
                notifications=[len(x), len(y)], same_ordered_payloads=same,
                max_receipt_delta_us=(round(max(abs(i["at"] - j["at"]) for i, j in zip(x, y)) * 1e6)
                                      if same else None))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("table", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--seconds", type=int, required=True)
    args = parser.parse_args()
    try:
        observe(args.table, args.output, args.seconds)
    except (ValueError, TypeError, KeyError, OSError, RecursionError):
        parser.exit(2, "Route event observation failed. Check the private capture and interface.\n")
