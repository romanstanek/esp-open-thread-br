#!/usr/bin/env python3
"""Mark SRP trial phases, send an isolated browse, or check a saved capture offline."""
import argparse
from bisect import bisect_right
from ipaddress import IPv6Address, IPv6Network
import json
from pathlib import Path
import re
import socket
import time

from mdns_wire import AAAA, PTR, SRV, TXT, records, require

SECOND = 10**9
GROUP = IPv6Address("ff02::fb")
SERVICE = (b"_demo", b"_udp", b"local")
QUERY = bytes.fromhex("000000000001000000000000") + b"\x05_demo\x04_udp\x05local\0\0\x0c\0\x01"
PHASES = ("off", "on", "update", "remove", "rename", "clear", "control", "cleanup")
LIVE = {"on": 1, "update": 2, "rename": 3, "control": 4}
WITHDRAW = {"remove": 2, "clear": 3, "cleanup": 4}
INSTANCES = (b"bench", b"bench", b"studio", b"control")
HOST = (b"lab-node", b"local")
CHECK = (b"lab-check", b"local")


def browse(interface, source):
    """Request a multicast reply with an empty known-answer section."""
    require(source.is_link_local and not source.scope_id, "use the unscoped browser link-local address")
    index = socket.if_nametoindex(interface)
    with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, index)
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 255)
        sock.bind((str(source), 5353, 0, index))
        require(sock.sendto(QUERY, (str(GROUP), 5353, 0, index)) == len(QUERY), "short browse send")


def markers(lines):
    times = []
    for line in lines:
        fields = line.split()
        require(len(fields) == 2 and len(times) < len(PHASES) and
                fields[0] == PHASES[len(times)] and fields[1].isdecimal(), "invalid trial marker")
        stamp = int(fields[1])
        require(stamp > (times[-1] if times else 0), "markers must advance")
        times.append(stamp)
    return times


def expected(version, address):
    instance = (INSTANCES[version - 1],) + SERVICE
    host = CHECK if version == 4 else HOST
    return {(SERVICE, PTR): instance, (instance, SRV): (12344 + version, host),
            (instance, TXT): (f"v={version}".encode(),), (host, AAAA): address}


def verify_leases(lines, times, goodbye, *, withdrawals=None, first_positive=None):
    """Correlate sampled service expiry with each record's first observed goodbye."""
    rename, clear, control = times[4:7]
    first = deadline = previous = last_live = deleted = remaining = None
    renewals = late = after_clear = 0
    counted = False
    # Samples are command completion times with up to one second of
    # serial latency. Allow another 250 ms for clock skew and rounding.
    tolerance = 1250 * 10**6
    for line in lines:
        fields = line.split()
        require(len(fields) == 2 and fields[0].isdecimal(), "invalid studio lease sample")
        stamp = int(fields[0])
        require(rename < stamp < control and stamp != clear, "lease outside studio trial")
        if previous is not None:
            require(stamp > previous, "unordered lease samples")
            if deleted is None:
                require(stamp - previous <= 12 * SECOND, "gap in lease observations")
        previous = stamp
        if fields[1] == "deleted":
            require(last_live and last_live > clear + SECOND, "missing live server after clear")
            if deleted is None:
                deleted = stamp
            continue
        require(deleted is None, "studio returned after deletion")
        require(fields[1].isdecimal() and 0 < int(fields[1]) <= 180000, "invalid remaining lease")
        duration = int(fields[1]) * 10**6
        expiry = stamp + duration
        if first is None:
            require(stamp < clear, "missing original lease")
            require(expiry >= rename + 180 * SECOND - tolerance, "lease predates rename")
            if first_positive is not None:
                require(abs(stamp - first_positive) <= 12 * SECOND,
                        "missing original studio grant")
            first = earliest = deadline = expiry
        elif expiry > deadline + tolerance:
            require(stamp <= deadline + tolerance, "renewal after observed expiry")
            # A slow final command can move the projected expiry later.
            # Bound the next grant's start by the earliest projection,
            # even when the new countdown is first sampled later.
            prior_expiry = earliest
            require(duration > remaining and expiry >= last_live + 180 * SECOND - tolerance,
                    "renewal inconsistent with a new 180-second grant")
            renewals += 1
            late += int(stamp > clear)
            counted = False
            earliest = deadline = expiry
        else:
            earliest, deadline = min(earliest, expiry), max(deadline, expiry)
            require(deadline - earliest <= tolerance, "inconsistent lease countdown")
        if renewals:
            require(deadline - 180 * SECOND <= prior_expiry + tolerance, "renewal after observed expiry")
        elif first_positive is not None:
            # Every sample of the original grant constrains its possible
            # start and expiry, even when the countdown is consistent.
            require(deadline - 180 * SECOND - tolerance <= first_positive < earliest,
                    "missing original studio grant")
        # Allow one outstanding update after clear. Later observations of
        # the same grant can tighten its lower bound past the clear marker.
        if not counted and deadline - 180 * SECOND > clear + tolerance:
            after_clear += 1
            counted = True
            require(after_clear == 1, "repeated grants after clear")
        last_live, remaining = stamp, duration
    require(deleted is not None, "missing server deletion")
    # With markers alone, allow at most one sample interval for an
    # outstanding update. A peer transcript supplies a tighter cutoff.
    require(deadline - 180 * SECOND <= clear + 12 * SECOND + tolerance,
            "grant outside clear observation window")
    require(renewals > late and first < clear - tolerance, "missing renewal through original expiry")
    require(deadline - tolerance <= deleted <= earliest + 12 * SECOND, "deletion outside lease window")
    require(last_live < goodbye and deadline - tolerance <= goodbye <= earliest + 3 * SECOND,
            "PTR goodbye outside lease window")
    if withdrawals is not None:
        # The dedicated host and service can withdraw in separate frames.
        # Check each first goodbye independently, ignoring later repeats.
        require(withdrawals.keys() == {PTR, SRV, TXT, AAAA}, "incomplete studio withdrawal")
        require(all(last_live < stamp and deadline - tolerance <= stamp <= earliest + 3 * SECOND
                    for stamp in withdrawals.values()), "studio withdrawal outside lease window")
    return {"renewals": renewals, "renewals_observed_after_clear": late,
            "deletion_bracket_ms": (deleted - last_live) / 10**6,
            "goodbye_minus_estimated_expiry_ms": (goodbye - deadline) / 10**6}


def verify_off(lines, times, query, peer):
    """Bracket a quiet Ethernet browse with live bench and disabled proxy samples."""
    from split_trial import status
    from studio_samples import COMMAND, unique, validate_exchange
    from studio_service import remaining_ms

    rows = [json.loads(line, object_pairs_hook=unique) for line in lines]
    commands = ("lab srp status", COMMAND, COMMAND, "lab srp status")
    require(len(rows) == len(commands), "expected four disabled-phase exchanges")
    previous = None
    for row, command in zip(rows, commands):
        validate_exchange(row, command, rows[0], previous)
        previous = row
    opening, before, after, closing = rows
    require(times[0] < opening["start_ns"] and before["end_ns"] < query
            and query + 10 * SECOND <= after["start_ns"] and closing["end_ns"] < times[1],
            "disabled samples do not bracket the quiet browse")
    port = re.search(r"\bport=([1-9][0-9]{0,4})\b", opening["reply"])
    require(port and int(port[1]) <= 65535, "invalid disabled SRP port")
    # DNS counters can advance during the Thread-only test. Even a transient
    # socket open, unicast transmission or dropped packet changes other rows.
    def snapshot(row):
        lines = [s.strip() for s in row["reply"].splitlines() if s.strip()]
        return status(row["reply"], int(port[1]), False, True).dns, lines[2:]

    first, previous_mdns = snapshot(opening)
    last, current_mdns = snapshot(closing)
    require(previous_mdns == current_mdns and all(a <= b for a, b in zip(first, last)),
            "disabled session changed")

    deadlines = []
    for row in (before, after):
        reply = row["reply"].replace("\r\n", "\n").removesuffix("\n")
        record = re.fullmatch(
            r"bench\._demo\._udp\.default\.service\.arpa\.\n    deleted: false\n"
            r"    subtypes: \(null\)\n    port: 12345\n    priority: 0\n    weight: 0\n"
            r"    ttl: ([1-9][0-9]{1,2})\n    lease: 180\n    key-lease: 900\n"
            r"([^\n]+)\n([^\n]+)\n    TXT: \[v=31\]\n    host: lab-node\.default\.service\.arpa\.\n"
            r"    addresses: \[([0-9a-fA-F:]+)\]\nDone", reply)
        require(record and 30 <= int(record[1]) <= 180, "wrong disabled bench registration")
        try:
            address = IPv6Address(record[4])
        except ValueError:
            raise ValueError("invalid disabled bench address") from None
        require(address == peer, "wrong disabled bench address")
        lease = remaining_ms(record[2], "lease", 180)
        key = remaining_ms(record[3], "key-lease", 900)
        require(key - lease == 720_000 and row["start_ns"] + lease * 10**6 > after["end_ns"],
                "disabled registration does not cover the browse")
        deadlines.append((row["start_mono_ns"] + lease * 10**6, row["end_mono_ns"] + lease * 10**6))
    # Allow 10 ms for clock drift and millisecond rounding. A renewal must
    # grant a full lease at some point since the opening service sample.
    tolerance = 10_000_000
    (early, late), (new_early, new_late) = deadlines
    require(max(early, new_early) <= min(late, new_late) + tolerance
            or new_late + tolerance >= before["start_mono_ns"] + 180 * SECOND,
            "inconsistent disabled lease deadline")
    return dict(verified_server_exchanges=2, verified_status_exchanges=2,
                quiet_ms=(after["start_ns"] - query) / 10**6)


def verify(frames, times, router, browser, address, *, native_startup=False, leases=None, studio_ttl=None,
           local_edit=False, off_lines=None):
    require(len(times) == len(PHASES), "missing trial markers")
    require(router != browser and router.is_link_local and browser.is_link_local,
            "need distinct link-local router and browser")
    require(any(address in IPv6Network(net) for net in ("fc00::/7", "2000::/3")), "invalid peer address")
    entries = {v: expected(v, address) for v in range(1, 5)}
    watched = set().union(*entries.values())
    goodbyes = {}
    withdrawals = {}
    answers = {phase: {} for phase in LIVE}
    probes = {}
    last_record = {}
    bench_until = {}
    bench_live = False
    first_replacement = {}
    last_old_refresh = None
    paired_updates = []
    update_answer = set()
    # Only the native runner marks the actual start call and guarantees a
    # query-free interval. Physical captures may begin browsing immediately.
    startup_until = {}
    advertised = first_browse = first_positive = None
    # Track the last possible natural expiry even if a cache missed a goodbye.
    expires = 0
    for stamp, src, dst, payload in frames:
        i = bisect_right(times, stamp) - 1
        if i < 0:
            continue
        phase = PHASES[i]
        if src == browser and dst == GROUP and payload.lower() == QUERY:
            if phase == "off" and stamp + 10 * SECOND <= times[1]:
                probes[phase] = stamp
            if (phase == "clear" and phase in goodbyes and stamp > max(expires, goodbyes[phase])
                    and stamp + 2 * SECOND <= times[6]):
                probes[phase] = stamp
            if phase in LIVE:
                if phase == "update":
                    require(stamp != last_old_refresh, "update: stale record tied with probe")
                if phase == "on" and first_browse is None:
                    first_browse = stamp
                # Keep unanswered probes too. A later success cannot cover
                # a gap while the service should have remained available.
                require(stamp not in answers[phase], f"{phase}: ambiguous simultaneous browse probes")
                answers[phase][stamp] = []
                probes[phase] = stamp
            continue
        retired, replaced = set(), set()
        for owner, kind, ttl, value, flush in records(payload, with_flush=True, full_srv=True):
            key = owner, kind
            if key not in watched:
                continue
            require(src == router and dst == GROUP, f"{phase}: conflicting source or non-multicast reply")
            if kind == SRV:
                require(value[:2] == (0, 0), f"{phase}: unexpected SRV priority or weight")
                value = value[2:]
            version = LIVE.get(phase, WITHDRAW.get(phase))
            require(version, "publication before mDNS startup")
            wanted = entries[version]
            # A replacement may withdraw the old value and announce a new
            # one together. For identical data, capture order cannot settle
            # conflicting lifetimes at the same timestamp.
            # A physical edit starts with a local clear. Until the SRP
            # update arrives the server can still advertise the old data.
            refresh = (local_edit and phase == "update" and kind in (SRV, TXT)
                       and ttl and entries[1].get(key) == value)
            if refresh:
                require(not first_replacement and phase not in probes,
                        "update: stale record after replacement or probe")
                last_old_refresh = stamp
            elif phase == "update" and ttl and kind in (SRV, TXT):
                require(last_old_refresh != stamp, "update: stale record tied with replacement")
            if refresh or wanted.get(key) == value:
                previous = last_record.get(key)
                require(not previous or previous[0] != stamp or previous[1] == ttl,
                        f"{phase}: conflicting lifetimes at the same timestamp")
                last_record[key] = stamp, ttl
            if not ttl:
                if phase == "update" and entries[1].get(key) == value:
                    retired.add(kind)
                if phase == "clear" and wanted.get(key) == value:
                    withdrawals.setdefault(kind, stamp)
                if phase in WITHDRAW and kind == PTR:
                    require(value == wanted[key], f"{phase}: wrong goodbye")
                    goodbyes.setdefault(phase, stamp)
                elif phase in LIVE and key in wanted and value == wanted[key]:
                    raise ValueError(f"{phase}: unexpected withdrawal")
                continue
            # A cache may miss any replacement or goodbye. Include both
            # bench versions and host refreshes between service names, but
            # exclude the separate control registration after the quiet test.
            if version != 4:
                expires = max(expires, stamp + ttl * SECOND)
            if phase == "remove" and key == (HOST, AAAA) and value == address:
                continue
            require(refresh or (key in wanted and value == wanted[key]), f"{phase}: stale or unexpected record")
            # The pinned multicast responder uses the registered service
            # TTL, not the remaining lease. The unchanged host can retain
            # its earlier AAAA registration across the service rename.
            if studio_ttl is not None and version == 3 and kind in (PTR, SRV, TXT):
                require(ttl == studio_ttl, "studio service TTL differs from server grant")
            if phase == "update" and kind in (SRV, TXT) and not refresh:
                # Any of the packets in the first capture tick could have
                # arrived first. A later refresh need not repeat the flush.
                if first_replacement.setdefault(kind, stamp) == stamp:
                    require(flush, "update: missing cache flush on replacement")
                replaced.add(kind)
            if phase in ("on", "update") and len(update_answer) < 4:
                # Check before refreshing even the unchanged PTR or AAAA.
                # Unsolicited replacements must survive to the fresh browse.
                if bench_live or phase == "update":
                    require(bench_live and min(bench_until.values()) > stamp,
                            "update: missing or expired bench registration")
                bench_until[kind] = stamp + ttl * SECOND
                bench_live = len(bench_until) == 4 and min(bench_until.values()) > stamp
            if phase == "rename" and owner != HOST and first_positive is None:
                first_positive = stamp
            if phase in WITHDRAW:
                require(phase == "clear" and phase not in goodbyes and kind not in withdrawals,
                        f"{phase}: service still advertised")
            if native_startup and phase == "on" and first_browse is None and advertised is None:
                startup_until[kind] = stamp + ttl * SECOND
                if len(startup_until) == len(wanted) and min(startup_until.values()) > stamp:
                    advertised = stamp
            if phase in LIVE and phase in probes and 0 < stamp - probes[phase] <= 2 * SECOND:
                answers[phase][probes[phase]].append((stamp, kind, ttl))
                if phase == "update" and len(answers[phase]) == 1:
                    update_answer.add(kind)
        if replaced == {SRV, TXT}:
            paired_updates.append(stamp)
        # A single packet can retire and replace a value atomically. A
        # separate goodbye must be strictly later than its replacement.
        for kind in retired - replaced:
            require(first_replacement.get(kind, stamp) < stamp, "update: withdrawal before replacement")
    require("off" in probes, "missing ten-second disabled browse window")
    require(set(goodbyes) == set(WITHDRAW), "missing PTR goodbye")
    require("clear" in probes, "missing post-TTL browse and quiet interval")
    results = {}
    for phase, queries in answers.items():
        # Never combine unrelated queries or records with disjoint lifetimes.
        complete = []
        for query, events in queries.items():
            until = {}
            for stamp, kind, ttl in events:
                until[kind] = stamp + ttl * SECOND
                if len(until) == 4 and min(until.values()) > stamp:
                    complete.append((query, stamp))
                    break
        require(complete and len(complete) == len(queries), f"{phase}: incomplete answer to fresh browse")
        if phase == "rename":
            require(complete[-1][0] - complete[0][1] >= 180 * SECOND,
                    "need another complete browse after the initial lease")
        results[phase] = {"complete_browses": len(complete),
                          "first_response_ms": (complete[0][1] - complete[0][0]) / 10**6,
                          "observed_ttls_s": sorted({ttl for events in queries.values() for _, _, ttl in events})}
    report = {"scope": "Ethernet mDNS records only", "answers": results,
              "first_goodbye_ms": {p: (t - times[PHASES.index(p)]) / 10**6 for p, t in goodbyes.items()},
              "post_ttl_browse_ms": (probes["clear"] - expires) / 10**6}
    # A later fresh response can conceal missing unsolicited updates.
    # Keep tied timestamps distinct from proof of a shared datagram.
    probe = min(answers["update"])
    report["update_wire"] = {
        "first_srv_ms": (first_replacement[SRV] - times[2]) / 10**6,
        "first_txt_ms": (first_replacement[TXT] - times[2]) / 10**6,
        "both_before_probe": max(first_replacement.values()) < probe,
        "paired_packets_before_probe": sum(t < probe for t in paired_updates),
    }
    if leases is not None:
        report["studio"] = verify_leases(leases, times, goodbyes["clear"], withdrawals=withdrawals,
                                         first_positive=first_positive)
        require(probes["clear"] > max(withdrawals.values()), "quiet probe before complete studio withdrawal")
        if studio_ttl is not None:
            report["studio"]["verified_service_ttl_s"] = studio_ttl
        report["scope"] = "Ethernet mDNS records and sampled studio server lease"
    if off_lines is not None:
        report["off"] = verify_off(off_lines, times, probes["off"], address)
        report["scope"] += " with sampled live bench registration and disabled proxy"
    if native_startup:
        require(advertised is not None and advertised < first_browse,
                "on: missing complete unsolicited advertisement before browse")
        report["native_start_to_advertisement_ms"] = (advertised - times[PHASES.index("on")]) / 10**6
    return report


def link_senders(stream, endpoints):
    """Require one Ethernet segment and distinct, stable multicast senders."""
    from mdns_pcap import _frames, ipv6_vlan

    # The decoded packet iterator discards the VLAN and Ethernet header.
    # On a trunk, identical link-local addresses can exist on different links.
    vlan = None
    sources = {}
    addresses = {endpoint.packed for endpoint in endpoints}
    end = 0
    for end, frame in _frames(stream):
        tags = ipv6_vlan(frame)
        if tags is None:
            continue
        require(vlan is None or tags == vlan, "mixed IPv6 VLANs")
        vlan = tags
        ip = 14 + 4 * len(tags)
        src = frame[ip + 8:ip + 24]
        if src not in addresses or frame[ip + 24:ip + 40] != GROUP.packed:
            continue
        require(frame[:6] == b"\x33\x33" + GROUP.packed[-4:], "wrong Ethernet multicast destination")
        mac = frame[6:12]
        require(any(mac) and not mac[0] & 1 and sources.setdefault(src, mac) == mac,
                "invalid or conflicting Ethernet source")
    require(len(set(sources.values())) == len(sources), "shared Ethernet source")
    stream.seek(0)
    return end, sources


def check_link(stream, endpoints):
    return link_senders(stream, endpoints)[0]


def verify_capture(stream, times, router, browser, address, *, leases=None, studio_ttl=None, off_lines=None):
    """Bind link-local evidence to one captured Ethernet segment."""
    from mdns_pcap import packets
    check_link(stream, (router, browser))
    return verify(packets(stream), times, router, browser, address, leases=leases, studio_ttl=studio_ttl,
                  local_edit=True, off_lines=off_lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    mark = commands.add_parser("mark")
    mark.add_argument("timeline", type=Path)
    mark.add_argument("phase", choices=PHASES)
    probe = commands.add_parser("browse", help="send one IPv6 mDNS query on an isolated lab interface")
    probe.add_argument("interface")
    probe.add_argument("browser", type=IPv6Address)
    check = commands.add_parser("check")
    check.add_argument("timeline", type=Path)
    check.add_argument("capture", type=Path)
    check.add_argument("--off-log", type=Path, help="timed disabled proxy and bench server exchanges")
    check.add_argument("--require-early-update", action="store_true",
                       help="require the replacement SRV and TXT before the first update probe")
    evidence = check.add_mutually_exclusive_group()
    evidence.add_argument("--studio-log", type=Path, help="timed raw server service exchanges")
    check.add_argument("--peer-log", type=Path, help="timed peer clear and empty list alongside --studio-log")
    evidence.add_argument("--leases", type=Path, help="studio server sample times (ns) and remaining ms or deleted")
    for field in ("router", "browser", "peer"):
        check.add_argument(field, type=IPv6Address)
    args = parser.parse_args()
    try:
        if args.action == "browse":
            browse(args.interface, args.browser)
            return
        if args.action == "mark":
            with args.timeline.open("a+", encoding="ascii") as stream:
                stream.seek(0)
                times = markers(stream)
                require(len(times) < len(PHASES) and PHASES[len(times)] == args.phase, "out-of-order marker")
                print(args.phase, time.time_ns(), file=stream)
            return
        with args.timeline.open(encoding="ascii") as stream, args.capture.open("rb") as capture:
            leases = args.leases.read_text(encoding="ascii").splitlines() if args.leases else None
            times = markers(stream)
            require(len(times) == len(PHASES), "missing trial markers")
            require(not args.peer_log or args.studio_log, "--peer-log requires --studio-log")
            studio_ttl = None
            if args.studio_log:
                from studio_samples import replay
                peer_lines = args.peer_log.read_text().splitlines() if args.peer_log else None
                with args.studio_log.open() as raw:
                    leases, studio_ttl = replay(raw, args.peer, times, peer_lines=peer_lines)
            report = verify_capture(capture, times, args.router, args.browser, args.peer,
                                    leases=leases, studio_ttl=studio_ttl,
                                    off_lines=args.off_log.read_text().splitlines() if args.off_log else None)
            if args.require_early_update:
                require(report["update_wire"]["both_before_probe"], "missing SRV or TXT before update probe")
            if args.studio_log:
                report["studio"]["verified_server_exchanges"] = len(leases)
            if args.peer_log:
                report["studio"]["verified_peer_exchanges"] = len(peer_lines)
                report["scope"] += " with local peer clear and empty service list"
            print(json.dumps(report, indent=2))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
