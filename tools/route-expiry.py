#!/usr/bin/env python3
"""Compare Ethernet Route Information lifetimes with a macOS route table."""
import argparse
from datetime import datetime, timezone
from contextlib import ExitStack
import ipaddress
import json
import math
import struct
import subprocess
import sys
import time

from mdns_pcap import ipv6_vlan

Address = ipaddress.IPv6Address
Network = ipaddress.IPv6Network


def omr(text):
    if not isinstance(text, str) or "%" in text:
        raise ValueError("expected an unscoped OMR /64")
    prefix = Network(text)
    if prefix.prefixlen != 64:
        raise ValueError("expected an OMR /64")
    return prefix


def route_rows(table):
    rows = (line.split() for line in table.splitlines() if line.strip())
    if not any(fields == ["Internet6:"] for fields in rows):
        raise ValueError("missing IPv6 route table")
    if next(rows, [])[:4] != ["Destination", "Gateway", "Flags", "Netif"]:
        raise ValueError("unrecognized netstat output")
    for fields in rows:
        if len(fields) == 1 and fields[0].endswith(":"):
            break
        yield fields


def observed_link(table, interface):
    """Require a stable direct link-local route even after the OMR disappears.

    A missing interface or header-only table is not evidence of expiry.
    This checks table continuity, not physical carrier.
    """
    links = set()
    for fields in route_rows(table):
        if len(fields) < 4 or fields[3] != interface or "/" not in fields[0]:
            continue
        destination, length = fields[0].rsplit("/", 1)
        address, scoped, zone = destination.partition("%")
        if not Address(address).is_link_local or not 10 <= int(length) < 128:
            continue
        flags = fields[2]
        if "U" not in flags or any(flag in flags for flag in "GRBH"):
            continue
        if scoped and zone != interface:
            raise ValueError("link-local route scope does not match interface")
        if fields[1].startswith("link#"):
            Network((address, int(length)))  # Reject host bits in a direct network route.
            index = fields[1][5:]
            if not index.isdecimal() or int(index) <= 0:
                raise ValueError("invalid link-local interface index")
            links.add(int(index))
    if len(links) != 1:
        raise ValueError("missing or ambiguous direct link-local interface route")
    return links.pop()


def gateways(table, interface, prefix):
    """Only explicit routes to this /64 count. A default can mask expiry."""
    hops = set()
    for fields in route_rows(table):
        if "/" not in fields[0]:
            continue
        destination, length = fields[0].rsplit("/", 1)
        address, scoped, zone = destination.partition("%")
        if length != "64" or Address(address) != prefix.network_address:
            continue
        if len(fields) < 4:
            raise ValueError("incomplete route row")
        if fields[3] != interface:
            continue
        if scoped and zone != interface:
            raise ValueError("destination scope does not match route interface")
        flags = fields[2]
        if "U" not in flags or any(flag in flags for flag in "RBH"):
            continue
        if not fields[1].startswith("link#"):
            address, scoped, zone = fields[1].partition("%")
            if scoped and zone != interface:
                raise ValueError("gateway scope does not match route interface")
            hops.add(str(Address(address)))
        else:
            hops.add("on-link")
    return sorted(hops)


def observe(args, outputs):
    end = time.monotonic() + args.seconds
    index = 0
    link = None
    while True:
        result = subprocess.run(["netstat", "-rn", "-f", "inet6"], text=True,
                                capture_output=True, check=True, timeout=3)
        at = time.time()
        # Parse the whole snapshot before writing either timeline.
        current = observed_link(result.stdout, args.interface)
        if link is not None and link != current:
            raise ValueError("route interface index changed during sampling")
        link = current
        rows = [dict(sample=index, at=at, prefix=str(prefix), interface=args.interface,
                     interface_index=current, gateways=gateways(result.stdout, args.interface, prefix))
                for prefix, _ in outputs]
        for row, (_, stream) in zip(rows, outputs):
            print(json.dumps(row), file=stream, flush=True)
        index += 1
        if time.monotonic() >= end:
            break
        time.sleep(1)


def frames(stream):
    """Read classic tcpdump Ethernet pcap, including nanosecond variants."""
    header = stream.read(24)
    formats = {bytes.fromhex("d4c3b2a1"): ("<", 1e6), bytes.fromhex("a1b2c3d4"): (">", 1e6),
               bytes.fromhex("4d3cb2a1"): ("<", 1e9), bytes.fromhex("a1b23c4d"): (">", 1e9)}
    if len(header) != 24 or header[:4] not in formats:
        raise ValueError("expected classic pcap, not pcapng")
    endian, scale = formats[header[:4]]
    major, minor, snaplen = struct.unpack_from(endian + "HH8xI", header, 4)
    if (major, minor) != (2, 4) or snaplen < 14:
        raise ValueError("expected pcap 2.4 with an Ethernet snapshot length")
    if struct.unpack_from(endian + "I", header, 20)[0] & 0xffff != 1:
        raise ValueError("expected Ethernet capture")
    while record := stream.read(16):
        if len(record) != 16:
            raise ValueError("partial packet header")
        sec, frac, size, original = struct.unpack(endian + "4I", record)
        if frac >= scale:
            raise ValueError("invalid packet timestamp fraction")
        if not 14 <= size <= min(snaplen, 1 << 20) or size != original:
            raise ValueError("oversized or truncated capture packet")
        data = stream.read(size)
        if len(data) != size:
            raise ValueError("partial packet")
        yield sec + frac / scale, data


def routes(frame, prefix, *, check_source=False, with_preference=False, more_specific=None):
    """Extract matching /64 RIOs, optionally collecting narrower routes in that prefix."""
    if prefix.prefixlen != 64:
        raise ValueError("expected an OMR /64")
    offset = 12
    while frame[offset:offset+2] in (b"\x81\x00", b"\x88\xa8"):
        offset += 4
    if frame[offset:offset+2] != b"\x86\xdd":
        return
    ip = frame[offset+2:]
    if len(ip) < 41 or ip[0] >> 4 != 6 or ip[6] != 58 or ip[40] != 134:
        return
    size = int.from_bytes(ip[4:6], "big")
    src = Address(ip[8:24])
    dst = Address(ip[24:40])
    if dst.is_unspecified or (dst.is_multicast and dst != Address("ff02::1")):
        return
    ra = ip[40:40+size]
    if len(ra) != size or size < 16 or ip[7] != 255 or not src.is_link_local or ra[1]:
        raise ValueError("invalid or incomplete router advertisement")
    pseudo = ip[8:40] + struct.pack("!II", size, 58)
    if size % 8 or sum(word for word, in struct.iter_unpack("!H", pseudo + ra)) % 65535:
        raise ValueError("invalid RA length or checksum")
    # Validate the complete advertisement before exposing any route.
    matches = []
    narrower = []
    saw_mac = False
    pos = 16
    while pos < size:
        length = ra[pos+1] * 8
        if not length or pos + length > size:
            raise ValueError("invalid RA option length")
        opt = ra[pos:pos+length]
        if check_source and opt[0] == 1:
            if saw_mac or length != 8 or opt[2:] != frame[6:12]:
                raise ValueError("ambiguous router link-layer identity")
            saw_mac = True
        if opt[0] == 24 and opt[2] == 64:
            if length not in (16, 24):
                raise ValueError("invalid /64 route option")
            # Reserved preference (binary 10) invalidates only this RIO.
            if (opt[3] & 0x18) != 0x10 and opt[8:16] == prefix.network_address.packed[:8]:
                item = (str(src), int.from_bytes(opt[4:8], "big"))
                if with_preference:
                    item += ({0: 0, 8: 1, 24: -1}[opt[3] & 0x18],)
                matches.append(item)
        if (more_specific is not None and opt[0] == 24 and 64 < opt[2] <= 128 and length == 24
                and (opt[3] & 0x18) != 0x10 and opt[8:16] == prefix.network_address.packed[:8]):
            narrower.append((Network((opt[8:24], opt[2]), strict=False), int.from_bytes(opt[4:8], "big")))
        pos += length
    if more_specific is not None:
        more_specific.extend(narrower)
    yield from matches


def read_samples(stream):
    """Decode one JSON object per line without silently replacing observations."""
    def unique(pairs):
        row = dict(pairs)
        if len(row) != len(pairs):
            raise ValueError("duplicate field")
        return row

    def invalid_constant(_):
        raise ValueError("nonfinite number")

    rows = []
    try:
        for line in stream:
            row = json.loads(line, object_pairs_hook=unique, parse_constant=invalid_constant)
            if not isinstance(row, dict):
                raise ValueError("not an object")
            rows.append(row)
    except (ValueError, RecursionError):
        raise ValueError("invalid route sample JSON") from None
    return rows


def validate_samples(samples, *, require_index=False):
    if len(samples) < 2:
        raise ValueError("need at least two route samples")
    required = {"prefix", "at", "gateways", "interface"}
    if any(not isinstance(row, dict) or not required <= row.keys() for row in samples):
        raise ValueError("incomplete route sample")
    first = samples[0]
    if not isinstance(first["interface"], str) or not first["interface"].strip():
        raise ValueError("missing route interface")
    prefix = omr(first["prefix"])
    # Historical single-prefix captures had timestamps only. A dropped
    # indexed row can hide a stale gateway even inside the 3 s gap limit.
    # Older files identify only the interface name. Never mix formats.
    if any("interface_index" in row for row in samples):
        link = first.get("interface_index")
        if any(type(row.get("interface_index")) is not int or
               not 0 < row["interface_index"] == link for row in samples):
            raise ValueError("missing or inconsistent route interface index")
    indexed = require_index or any("sample" in row for row in samples)
    for i, row in enumerate(samples):
        if indexed and (type(row.get("sample")) is not int or row["sample"] != i):
            raise ValueError("missing or out-of-order route sample")
        if (type(row["at"]) not in (int, float) or not math.isfinite(row["at"])
                or not isinstance(row["gateways"], list)
                or any(not isinstance(h, str) for h in row["gateways"])
                or len(set(row["gateways"])) != len(row["gateways"])):
            raise ValueError("invalid route sample")
        for hop in row["gateways"]:
            if hop != "on-link" and ("%" in hop or str(Address(hop)) != hop):
                raise ValueError("invalid route gateway")
        if (row["interface"], row["prefix"]) != (first["interface"], first["prefix"]):
            raise ValueError("mixed interfaces or prefixes")
        if i and not 0 < row["at"] - samples[i-1]["at"] <= 3:
            raise ValueError("route sampling gap or clock change")
    return prefix


def continuity(samples, at=None, *, timeout=False):
    """Describe sampled prefix changes without inferring expiry or peer reachability."""
    validate_samples(samples, require_index=True)
    labels, changes = {}, []
    previous = None
    empty = multiple = 0
    for i, row in enumerate(samples):
        hops = row["gateways"]
        if any(h != "on-link" and not Address(h).is_link_local for h in hops):
            raise ValueError("unexpected gateway")
        current = sorted(0 if h == "on-link" else labels.setdefault(h, len(labels) + 1)
                         for h in hops)
        empty += not current
        multiple += len(current) > 1
        if previous != current:
            changes.append(dict(sample=i, utc=datetime.fromtimestamp(row["at"], timezone.utc).isoformat(),
                                gateways=current))
            previous = current
    result = dict(diagnostic_only=True, samples=len(samples), empty_samples=empty,
                  multiple_samples=multiple, distinct_gateways=len(labels), changes=changes,
                  span_s=round(samples[-1]["at"] - samples[0]["at"], 3),
                  max_interval_s=round(max(b["at"] - a["at"] for a, b in zip(samples, samples[1:])), 3))
    if at is not None:
        event = datetime.fromisoformat(at.replace("Z", "+00:00"))
        if event.tzinfo is None:
            raise ValueError("event requires a timezone")
        stamp = event.timestamp()
        # A timestamp tie cannot establish whether a lookup preceded the sample.
        before = next((row for row in reversed(samples) if row["at"] < stamp), None)
        after = next((row for row in samples if row["at"] > stamp), None)
        if before is None or after is None:
            raise ValueError("event outside observed interval")

        def window(first):
            return [
                dict(sample=row["sample"], offset_s=round(row["at"] - stamp, 6),
                     gateways=sorted(0 if h == "on-link" else labels[h] for h in row["gateways"]))
                for row in samples[first["sample"]:after["sample"] + 1]]

        result["bracket"] = window(before)
        if timeout:
            # Detection can lag process exit. Show the two seconds before
            # detection, without claiming to know the exact lookup start.
            lower = next((row for row in reversed(samples) if row["at"] < stamp - 2), None)
            result["timeout_window"] = dict(complete=lower is not None,
                                            samples=window(lower or samples[0]))
    return result


def validate_pair(old, new):
    """Check synchronized observations without assuming a particular transition."""
    if validate_samples(old, require_index=True) == validate_samples(new, require_index=True):
        raise ValueError("expected two distinct /64s")
    if (len(old) != len(new) or old[0]["interface"] != new[0]["interface"] or
            old[0].get("interface_index") != new[0].get("interface_index")):
        raise ValueError("unmatched route timelines")
    for left, right in zip(old, new):
        if left["at"] != right["at"]:
            raise ValueError("unmatched route timestamps")
        for hop in left["gateways"] + right["gateways"]:
            if "%" in hop or not Address(hop).is_link_local:
                raise ValueError("expected an unscoped link-local gateway")


def paired_bounds(old, new):
    """Return indices of the first OLD absence and first NEW presence."""
    validate_pair(old, new)
    lost = gained = None
    for i, (left, right) in enumerate(zip(old, new)):
        if not i and (not left["gateways"] or right["gateways"]):
            raise ValueError("need an OLD-only baseline")
        if not left["gateways"] and not right["gateways"]:
            raise ValueError("interrupted switch, neither route present")
        if lost is None and not left["gateways"]:
            lost = i
        if gained is None and right["gateways"]:
            gained = i
        if (lost is not None and left["gateways"]) or (gained is not None and not right["gateways"]):
            raise ValueError("interrupted route transition")
    if lost is None or gained is None:
        raise ValueError("need a NEW-only final sample")
    return lost, gained


def paired(old, new):
    """Bracket one sampled route change without inferring RIO expiry or reachability."""
    lost, gained = paired_bounds(old, new)
    print("Sampled route presence only (Unix seconds)")
    print(f"OLD last present {old[lost-1]['at']}, first absent {old[lost]['at']}")
    print(f"NEW last absent {new[gained-1]['at']}, first present {new[gained]['at']}")
    return 0


def report(samples, packets, tolerance):
    prefix = validate_samples(samples)
    first = samples[0]
    last = {}
    stale = {}
    withdrawn = set()
    unsupported = set()
    baseline = False
    gap = interrupted = None
    pending = iter(samples)
    sample = next(pending)

    def check_before(limit):
        # Check each sample against only the advertisements seen by then.
        # Process all RAs at the same timestamp before judging that sample.
        nonlocal sample, baseline, gap, interrupted
        while sample is not None and sample["at"] < limit:
            hops = sample["gateways"]
            # Initial table entries can predate capture. Once an advertised
            # route is observed, every subsequent hop needs prior evidence.
            if baseline and not hops and gap is None:
                gap = sample["at"]
            if gap is not None and hops and interrupted is None:
                interrupted = gap, sample["at"]
            if any(h in last and last[h][1] for h in hops):
                baseline = True
            if baseline:
                unsupported.update(h for h in hops if h not in last)
            for gateway in hops:
                if gateway in last:
                    received, lifetime = last[gateway]
                    if lifetime != 0xffffffff and sample["at"] > received + lifetime + tolerance:
                        stale.setdefault(gateway, (sample["at"], received + lifetime))
            sample = next(pending, None)

    previous = vlan = None
    for at, frame in packets:
        if previous is not None and at < previous:
            raise ValueError("capture timestamps out of order")
        previous = at
        if first["at"] <= at <= samples[-1]["at"]:
            # OLD and NEW reports read the same capture independently.
            # Check the link before filtering by prefix so each report
            # rejects a different VLAN even if it carries only the other RIO.
            tags = ipv6_vlan(frame)
            if tags is None:
                continue
            if vlan is not None and tags != vlan:
                raise ValueError("mixed IPv6 VLANs in route observation window")
            vlan = tags
            for hop, lifetime in routes(frame, prefix):
                check_before(at)
                if lifetime == 0:
                    withdrawn.add(hop)
                last[hop] = at, lifetime
    check_before(math.inf)
    observed = {hop for row in samples for hop in row["gateways"]}
    if not last or not observed:
        raise ValueError("missing matching advertisements or baseline gateway")
    start = first["at"]
    previous = None
    for row in samples:
        if row["gateways"] != previous:
            previous = row["gateways"]
            print(f"+{row['at']-start:.2f}s gateways {', '.join(previous) or 'none'}")
    status = 0
    for hop, (at, lifetime) in sorted(last.items()):
        print(f"{hop} last advertisement +{at-start:.2f}s, lifetime {lifetime}s")
        if hop in withdrawn:
            print("  Explicit withdrawal during trial")
            status = 2
        elif lifetime == 0xffffffff:
            print("  Infinite route lifetime")
            status = 2
    if stale:
        for hop, (seen, deadline) in sorted(stale.items()):
            print(f"STALE: {hop} at +{seen-start:.2f}s exceeded deadline +{deadline-start:.2f}s and tolerance")
        return 1
    if observed - last.keys():
        raise ValueError("missing matching advertisements for observed gateway")
    if unsupported:
        print("INCONCLUSIVE: gateway selected before matching advertisement")
        return 2
    if interrupted is not None:
        lost, restored = interrupted
        print(f"INTERRUPTED: absent at +{lost-start:.2f}s, present again at +{restored-start:.2f}s")
        return 2
    if status:
        return status
    deadline = max(at + lifetime for at, lifetime in last.values())
    print(f"Last advertised route expires at +{deadline-start:.2f}s")
    # A route can switch between advertisers. Only judge the final loss of
    # the explicit prefix, never infer expiry from an individual next hop.
    live = [i for i, row in enumerate(samples) if row["gateways"]]
    final = live[-1]
    if samples[-1]["at"] < deadline + tolerance or final + 1 == len(samples):
        print("INCOMPLETE: keep sampling beyond the lifetime and tolerance")
        return 2
    before, after = samples[final]["at"], samples[final+1]["at"]
    print(f"Final disappearance between +{before-start:.2f}s and +{after-start:.2f}s")
    # The final observed hop must itself carry a longest-lived RIO.
    # A later advertisement for a different hop is not evidence of use.
    if not any(last[h][0] + last[h][1] == deadline for h in samples[final]["gateways"]):
        print("INCONCLUSIVE: final gateway does not match the latest expiry deadline")
        return 2
    if after < deadline - tolerance or before < max(at for at, _ in last.values()):
        print("INCONCLUSIVE: route disappeared early or no baseline after the last RA")
        return 2
    print("Observed route disappearance consistent with advertised expiry")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    sample = commands.add_parser("observe")
    sample.add_argument("prefix", type=omr)
    sample.add_argument("--also", nargs=2, metavar=("PREFIX", "FILE"),
                        help="sample a second /64 from each snapshot into a new JSONL file")
    sample.add_argument("--interface", required=True)
    sample.add_argument("--seconds", type=int, required=True)
    review = commands.add_parser("continuity", help="summarize sampled /64 changes without a packet capture")
    review.add_argument("samples")
    review.add_argument("--at", help="bracket an ISO 8601 event time with explicit timezone")
    failed = commands.add_parser("failure", help="bracket an interrupted soak lookup")
    failed.add_argument("samples")
    failed.add_argument("directory")
    for command in (review, failed):
        command.add_argument("--events", help="private Darwin route event JSONL for the same OMR")
    overlap = commands.add_parser("overlap", help="compare two passive route observers on the same interface")
    overlap.add_argument("files", nargs=4, metavar="FILE", help="table1 events1 table2 events2")
    analyze = commands.add_parser("report")
    analyze.add_argument("samples")
    analyze.add_argument("capture")
    analyze.add_argument("--tolerance", type=int, default=3)
    compare = commands.add_parser("paired", help="bracket a sampled OLD to NEW route switch")
    compare.add_argument("old")
    compare.add_argument("new")
    args = parser.parse_args()
    try:
        if args.mode == "observe":
            if args.seconds < 1 or not args.interface.strip():
                parser.error("use a nonempty interface and a positive duration")
            with ExitStack() as stack:
                outputs = [(args.prefix, sys.stdout)]
                if args.also:
                    other = omr(args.also[0])
                    if other == args.prefix:
                        parser.error("--also requires a distinct /64")
                    outputs.append((other, stack.enter_context(open(args.also[1], "x"))))
                observe(args, outputs)
            return 0
        if args.mode == "overlap":
            from route_events import overlap
            with ExitStack() as stack:
                left, events, right, other = [read_samples(stack.enter_context(open(path, encoding="utf-8")))
                                              for path in args.files]
            for samples in (left, right):
                validate_samples(samples, require_index=True)
            print(json.dumps(overlap((left, events), (right, other))))
            return 0
        if args.mode in ("failure", "continuity"):
            with open(args.samples, encoding="utf-8") as rows:
                samples = read_samples(rows)
            if args.mode == "failure":
                from pathlib import Path
                from route_failure import failure
                prefix = validate_samples(samples, require_index=True)
                event, at, peer = failure(Path(args.directory), prefix, samples[0]["interface"])
                review = continuity(samples, at, timeout=event["outcome"] == "timeout")
                result = dict(diagnostic_only=True, **event, bracket=review["bracket"])
                if "timeout_window" in review:
                    result["timeout_window"] = review["timeout_window"]
            else:
                at = args.at
                peer = None
                result = continuity(samples, at)
            if args.events:
                from route_events import summarize
                with open(args.events, encoding="utf-8") as events:
                    result["events"] = summarize(read_samples(events), samples, at, peer)
            print(json.dumps(result))
            return 0
        if args.mode == "paired":
            with open(args.old, encoding="utf-8") as old, open(args.new, encoding="utf-8") as new:
                return paired(read_samples(old), read_samples(new))
        if args.tolerance < 0:
            parser.error("tolerance must be nonnegative")
        with open(args.samples, encoding="utf-8") as rows, open(args.capture, "rb") as capture:
            return report(read_samples(rows), frames(capture), args.tolerance)
    except (ValueError, KeyError, TypeError, OverflowError, OSError, RecursionError, subprocess.SubprocessError):
        print("Incomplete trial: check route samples, interface and capture", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
