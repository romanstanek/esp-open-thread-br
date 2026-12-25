#!/usr/bin/env python3
"""Report multicast _demo._udp record timing around a two-router outage.

python3 tools/discovery_gap.py CAPTURE FAULT_NS OLD_ROUTER NEW_ROUTER INSTANCE HOST TXT PEER
    [--port 5540] [--updated-port 5541] [--updated-txt v=2] [--new-peer NEW_OMR_ADDRESS]
    [--echo-log POST_FAULT_JSONL [--require-survivor]]

Supply Unix nanoseconds on the tap's clock, two link-local publisher
addresses, single instance and host labels, one initial TXT string and
the original OMR AAAA. For a prefix change, supply the preferred address
on the replacement /64 with --new-peer. Use continuous, single-VLAN Ethernet
capture, ending before the old publisher returns. Require distinct, stable
publisher MACs and the mDNS multicast destination. Only multicast answers
count. Each initial record must be live when the fault occurs. After the
survivor changes a port or TXT, a live rollback of that field fails replay.

Event times are signed nanoseconds relative to the fault. Null
means unobserved. Natural expiry projects the last advertised TTL without
refreshes or goodbyes. A complete replacement requires overlapping live
records from the new router alone with a consistent port and TXT version.
The old service expiry excludes the separately cached host address.
These metrics do not measure client cache behavior, application outage,
capture completeness or Thread registration.

Optional echo replay requires an isolated post-fault discovered_udp.py
log and complete tap traffic for the final endpoint on UDP 5540. Every
request needs the final live records. A reply measures the observed
exchange, including any operator delay. --require-survivor checks that
both Ethernet directions use the replacement publisher's observed MAC.
"""
from contextlib import nullcontext
from ipaddress import IPv6Address
from itertools import groupby
import json
from operator import itemgetter

from matter_ports import PrivateParser
from discovered_wire import exchanges
from discovery_trial import GROUP, SECOND, link_senders
from mdns_pcap import packets
from mdns_wire import AAAA, PTR, SRV, TXT, records, require
from split_wire import label

KINDS = {PTR: "PTR", SRV: "SRV", TXT: "TXT", AAAA: "AAAA"}


def multicast_records(batch):
    for _, src, dst, message in batch:
        if dst == GROUP:
            for record in records(message, full_srv=True):
                yield src, record


def report(stream, fault_ns, old_router, new_router, instance, host, txt, peer, *,
           port=5540, updated_txt=None, updated_port=None, new_peer=None, echo_log=None, require_survivor=False,
           track_interruption=False):
    """Report replacement timing and optionally its first interruption within the capture."""
    old, new, address = map(IPv6Address, (old_router, new_router, peer))
    require(type(fault_ns) is int and fault_ns > 0 and type(port) is int and 1 <= port <= 65535)
    require(old != new and all(a.is_link_local and a.scope_id is None for a in (old, new)))
    successor = address if new_peer is None else IPv6Address(new_peer)
    for endpoint in (address, successor):
        require(endpoint.scope_id is None and any(endpoint.packed[8:]) and
                (endpoint.packed[0] & 0xfe == 0xfc or endpoint.packed[0] & 0xe0 == 0x20))
    if new_peer is not None:
        require(address.packed[:8] != successor.packed[:8], "need a different replacement /64")
    require("." not in host and 1 <= len(txt.encode()) <= 255)
    if updated_txt is not None:
        require(updated_txt != txt and 1 <= len(updated_txt.encode()) <= 255)
    if updated_port is not None:
        require(type(updated_port) is int and 1 <= updated_port <= 65535 and updated_port != port,
                "invalid updated port")
    service = (b"_demo", b"_udp", b"local")
    name = (label(instance),) + service
    target = (label(host), b"local")
    wanted = {(service, PTR): name, (name, SRV): (port, target),
              (name, TXT): (txt.encode(),), (target, AAAA): address}
    edits = {}
    if updated_port is not None:
        edits[SRV] = (updated_port, target)
    if updated_txt is not None:
        edits[TXT] = (updated_txt.encode(),)

    end, senders = link_senders(stream, (old, new))
    require(end > fault_ns, "missing post-fault capture")
    require(not require_survivor or echo_log is not None, "missing echo log")
    pairs = []
    if echo_log is not None:
        gateway = None
        if require_survivor:
            require(len(senders) == 2, "missing publisher MAC")
            gateway = senders[new.packed]
        echo_peer, pairs = exchanges(stream, echo_log, gateway=gateway, previous=senders.get(old.packed))
        require(echo_peer == successor and (updated_port or port) == 5540, "wrong echo endpoint")
        require(pairs[0][0] > fault_ns, "need post-fault exchanges only")

    initial = {}
    replacement = {}
    complete = updated = mixed = None
    interruption = None
    seen_edits = set()
    checked = 0

    def check_requests_before(limit):
        nonlocal checked
        while checked < len(pairs) and pairs[checked][0] < limit:
            request = pairs[checked][0] - fault_ns
            require(len(replacement) == 4 and all(expiry > request for expiry, _ in replacement.values()),
                    "missing live survivor records at request")
            require(all(replacement[kind][1] == value for kind, value in edits.items()),
                    "request before complete edit")
            checked += 1

    # Apply every change at a tap timestamp before testing for live overlap.
    # A goodbye may share the last missing record's timestamp in another frame.
    for stamp, batch in groupby(packets(stream), key=itemgetter(0)):
        check_requests_before(stamp)
        offset = stamp - fault_ns
        positive = {}
        withdrawn = set()
        for src, (owner, kind, ttl, value) in multicast_records(batch):
            key = owner, kind
            if key not in wanted or (kind == PTR and value != name):
                continue
            require(offset != 0, "publication tied with fault")
            require(checked == len(pairs) or pairs[checked][0] != stamp, "record tied with request")
            if kind == SRV:
                require(value[:2] == (0, 0), "unexpected SRV priority or weight")
                value = value[2:]
            # A goodbye can retire a different value at the very same tick.
            # Two positive versions, or incompatible TTLs for one value,
            # would require an ordering the capture cannot establish.
            slot = src, kind
            if ttl:
                require(positive.setdefault(slot, (ttl, value)) == (ttl, value) and
                        (slot, value) not in withdrawn, "conflicting records at same timestamp")
            else:
                require(slot not in positive or positive[slot][1] != value,
                        "conflicting records at same timestamp")
                withdrawn.add((slot, value))
            changed = kind in edits and value == edits[kind]
            # A goodbye from the departing router still describes the old
            # address. Never let the survivor complete a set with that AAAA.
            expected = successor if kind == AAAA and src == new else wanted[key]
            require(value == expected or (changed and offset > 0 and src == new),
                    "unexpected record value")
            if offset < 0:
                require(src == old, "multiple pre-fault publishers")
                if ttl:
                    initial[kind] = dict(last_refresh_ns=offset, ttl_s=ttl,
                                         natural_expiry_ns=offset + ttl * SECOND,
                                         old_goodbye_ns=None, first_replacement_ns=None)
                else:
                    initial.pop(kind, None)
                continue
            require(kind in initial, "missing initial record")
            info = initial[kind]
            if src == old and not ttl:
                if info["old_goodbye_ns"] is None:
                    info["old_goodbye_ns"] = offset
                continue
            require(src == new, "unexpected post-fault publisher")
            if ttl:
                # A withdrawal or expiry must not erase the edit history.
                require(changed or kind not in seen_edits, f"stale live {KINDS[kind]} after update")
                if changed:
                    seen_edits.add(kind)
                if info["first_replacement_ns"] is None:
                    info["first_replacement_ns"] = offset
                replacement[kind] = (offset + ttl * SECOND, value)
            elif kind in replacement and replacement[kind][1] == value:
                del replacement[kind]
        live = len(replacement) == 4 and all(expiry > offset for expiry, _ in replacement.values())
        if live:
            applied = sum(replacement[kind][1] == value for kind, value in edits.items())
            if 0 < applied < len(edits):
                if mixed is None:
                    mixed = offset
                live = False
            else:
                if complete is None:
                    complete = offset
                if updated is None and applied:
                    updated = offset
        if track_interruption and complete is not None and (interruption is None or offset < interruption):
            # Keep the earliest pending expiry until a strictly earlier batch
            # refreshes it or breaks the set. A refresh at expiry is too late.
            interruption = min(expiry for expiry, _ in replacement.values()) if live else offset

    check_requests_before(end + 1)
    require(checked == len(pairs), "incomplete echo replay")
    require(len(initial) == 4 and all(row["natural_expiry_ns"] > 0 for row in initial.values()),
            "need a live pre-fault record set")
    service_end = max(initial[kind]["natural_expiry_ns"] for kind in (PTR, SRV, TXT))
    host_end = initial[AAAA]["natural_expiry_ns"]
    result = dict(scope="multicast observations relative to fault", capture_end_ns=end - fault_ns,
                expect_prefix_change=successor != address,
                records={kind: initial[key] for key, kind in KINDS.items()},
                first_natural_expiry_ns=min(row["natural_expiry_ns"] for row in initial.values()),
                old_service_records_expire_ns=service_end,
                old_host_only_tail_ns=max(0, host_end - service_end),
                first_mixed_replacement_ns=mixed,
                first_complete_replacement_ns=complete, first_complete_updated_ns=updated)
    if track_interruption:
        result["first_replacement_interruption_ns"] = (
            interruption if interruption is not None and interruption <= end - fault_ns else None)
    if pairs:
        request, reply = pairs[0]
        publication = updated if edits else complete
        require(publication is not None and publication < request - fault_ns)
        result["scope"] = "multicast and matched UDP exchanges relative to fault"
        result["echo"] = dict(count=len(pairs), survivor_mac_checked=require_survivor,
                              first_request_ns=request - fault_ns,
                              first_reply_ns=reply - fault_ns, first_rtt_ns=reply - request,
                              publication_to_request_ns=request - fault_ns - publication)
    return result


def main():
    parser = PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("capture")
    parser.add_argument("fault_ns", type=int)
    for field in ("old_router", "new_router", "instance", "host", "txt", "peer"):
        parser.add_argument(field)
    parser.add_argument("--port", type=int, default=5540)
    parser.add_argument("--updated-port", type=int)
    parser.add_argument("--updated-txt")
    parser.add_argument("--new-peer")
    parser.add_argument("--echo-log")
    parser.add_argument("--require-survivor", action="store_true")
    args = vars(parser.parse_args())
    try:
        log = args.pop("echo_log")
        with open(args.pop("capture"), "rb") as stream, (open(log) if log is not None else nullcontext()) as echo:
            result = report(stream, echo_log=echo, **args)
    except (ValueError, OSError, TypeError, KeyError, OverflowError):
        parser.exit(2, "Check fault time, single-VLAN capture, publishers and optional echo evidence.\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
