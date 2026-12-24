"""Compare per-router OLD route deadlines with a paired Mac renumbering trial.

MACs and unscoped link-local addresses are ordered A (power cut), B
(survivor). Supply the original Mac pcap, paired tables and events.txt.
All offsets use nanoseconds from the beginning of the cut window.
"""
from bisect import bisect_right
from ipaddress import IPv6Address, IPv6Network
import json

from matter_ports import PrivateParser, _mac
from echo_endpoints import require_routed_pair
from mdns_pcap import _frames, ipv6_vlan
from renumber_wire import ns, require, sampler
from withdrawal_wire import ALL_NODES, ALL_NODES_MAC, direct_ra

SECOND = 10**9


def event_window(events, expected):
    # date +%s truncates. Even two identical stamps span a whole second.
    marks = []
    for line in events.splitlines():
        stamp, name = line.split()
        require(stamp.isascii() and stamp.isdecimal(), "invalid event timestamp")
        marks.append((int(stamp) * SECOND, name))
    names = [name for _, name in marks]
    require(names == expected and
            all(a[0] <= b[0] for a, b in zip(marks, marks[1:])), "invalid event sequence")
    return marks[1][0], marks[2][0] + SECOND, marks[-1][0]


def cut_window(events):
    return event_window(events, ["baseline", "cut-begin", "cut-end", "new-preferred", "final-check"])


def route_frames(stream, old_prefix, new_prefix, macs, routers, start_ns, silent, host_mac):
    """Yield IPv6 frame times and validated OMR RIOs from a single LAN."""
    require(len(macs) == len(routers) == 2 and len(set(routers)) == 2 and
            all(r.is_link_local and not r.scope_id for r in routers), "invalid routers")
    a, b = map(_mac, macs)
    host = _mac(host_mac) if host_mac is not None else None
    require(len({a, b, host}) == 3, "ambiguous Ethernet identity")
    owners = dict(zip(routers, (a, b)))
    vlan = None
    for stamp, frame in _frames(stream):
        source = frame[6:12]
        if silent(stamp):
            require(source != a, "A still transmitting")
        tags = ipv6_vlan(frame)
        if tags is None or stamp < start_ns:
            continue
        ip = frame[14 + 4 * len(tags):]
        require(len(ip) >= 40 and ip[0] >> 4 == 6, "invalid IPv6 frame")
        src = IPv6Address(ip[8:24])
        if silent(stamp):
            require(src != routers[0], "A still present")
        require(vlan is None or vlan == tags, "mixed VLANs")
        yield stamp, None, None, None
        vlan = tags
        if not direct_ra(ip):
            continue
        if src in owners or source in (a, b):
            require(owners.get(src) == source, "router identity changed")
        for key, prefix in (("old", old_prefix), ("new", new_prefix)):
            matches = list(sampler["routes"](frame, prefix, check_source=True))
            if not matches:
                continue
            require(len(matches) == 1 and owners.get(src) == source, "unexpected advertiser")
            dst = IPv6Address(ip[24:40])
            require((dst.packed == ALL_NODES and frame[:6] == ALL_NODES_MAC) or
                    (not dst.is_multicast and frame[:6] == host), "wrong RA destination")
            lifetime = matches[0][1]
            require(lifetime != 0xffffffff, "infinite lifetime")
            yield stamp, "A" if source == a else "B", key, lifetime


def advertisements(stream, old_prefix, new_prefix, macs, routers, start_ns, cut_begin_ns,
                   cut_end_ns, end_ns, host_mac=None):
    records = {"A": [], "B": [], "new": []}
    last = None
    for stamp, owner, prefix, lifetime in route_frames(
            stream, old_prefix, new_prefix, macs, routers, start_ns, lambda t: t >= cut_end_ns, host_mac):
        last = stamp
        if owner is None:
            continue
        key = owner if prefix == "old" else "new"
        history = records[key]
        # A trailing packet can establish capture coverage, but cannot
        # supply a missing transition after route sampling has ended.
        if stamp > end_ns:
            require((key == "new" and lifetime) or (key == "B" and not lifetime),
                    "contradictory advertisement after final snapshot")
            continue
        if key == "new":
            require(owner == "B" and stamp >= cut_end_ns and lifetime, "unexpected NEW RIO")
        elif not lifetime:
            require(key == "B" and stamp >= cut_end_ns, "unexpected OLD withdrawal")
        elif stamp < cut_end_ns:
            require(stamp + lifetime * SECOND > cut_end_ns or stamp < cut_begin_ns,
                    "ambiguous lifetime inside cut window")
        elif history:
            require(history[-1][1], "OLD reappeared")
        require(not history or history[-1][0] != stamp or history[-1][1] == lifetime,
                "conflicting simultaneous lifetimes")
        history.append((stamp, lifetime))
    for key in ("A", "B"):
        baseline = [(t, life) for t, life in records[key] if start_ns < t < cut_begin_ns]
        require(baseline and baseline[-1][0] + baseline[-1][1] * SECOND > cut_end_ns,
                "missing live pre-cut RIO")
    require(records["new"] and not records["B"][-1][1], "incomplete survivor transition")
    zero = next(t for t, life in records["B"] if not life)
    require(zero >= records["new"][0][0], "survivor withdrew before replacement")
    return dict(records, last_frame_ns=last)


def check_peer_routes(stream, prefixes, old_peer, new_peer, host_mac, start_ns):
    """Exclude more-specific RIOs that could override a measured /64."""
    if old_peer is None and new_peer is None:
        return False
    require_routed_pair(old_peer, new_peer)
    pairs = tuple(zip(prefixes, (old_peer, new_peer)))
    require(all(peer in prefix for prefix, peer in pairs), "peer outside sampled prefix")
    host = _mac(host_mac) if host_mac is not None else None
    # Before sampling, a withdrawal supersedes only the same advertiser's
    # route of the same length. Once sampling starts even a brief override
    # can change forwarding between polls.
    prior = {}
    for stamp, frame in _frames(stream):
        tags = ipv6_vlan(frame)
        if tags is None:
            continue
        ip = frame[14 + 4 * len(tags):]
        if not direct_ra(ip):
            continue
        dst = IPv6Address(ip[24:40])
        if not dst.is_multicast and host is not None and frame[:6] != host:
            continue
        for prefix, peer in pairs:
            specific = []
            list(sampler["routes"](frame, prefix, check_source=True, more_specific=specific))
            for route, lifetime in specific:
                if peer not in route:
                    continue
                require((dst.is_multicast and frame[:6] == ALL_NODES_MAC) or
                        (not dst.is_multicast and frame[:6] == host), "ambiguous peer RIO destination")
                if stamp >= start_ns:
                    require(not lifetime, "more-specific RIO covers measured peer")
                    continue
                key = (tuple(tags), frame[6:12], ip[8:24], route)
                require(key not in prior or prior[key][0] != stamp or prior[key][1] == lifetime,
                        "ambiguous more-specific route")
                # A matching Ethernet destination alone cannot establish
                # that the host accepted a unicast IPv6 update.
                if not dst.is_multicast and key in prior:
                    previous, life = prior[key]
                    if stamp + lifetime * SECOND < previous + life * SECOND:
                        continue
                prior[key] = stamp, lifetime
    require(all(t + life * SECOND <= start_ns for t, life in prior.values()),
            "more-specific RIO covers measured peer at baseline")
    stream.seek(0)
    return True


def analyze(stream, old, new, events, macs, routers, host_mac=None, *, old_peer=None, new_peer=None):
    lost, gained = sampler["paired_bounds"](old, new)
    times = list(map(ns, old))
    begin, end, final_check = cut_window(events)
    require(times[0] < begin and end < min(times[lost], times[gained]) and
            times[lost] < final_check + SECOND <= times[-1] + SECOND, "unbracketed transition")
    prefixes = [IPv6Network(side[0]["prefix"]) for side in (old, new)]
    checked = check_peer_routes(stream, prefixes, old_peer, new_peer, host_mac, times[0])
    data = advertisements(stream, *prefixes, macs, routers, times[0], begin, end, times[-1], host_mac)
    ready = max(max(t for t, _ in data[key] if t < begin) for key in ("A", "B"))
    require(any(ready < t < begin for t in times), "no table baseline after both RIOs")
    new_at = data["new"][0][0]
    require(new_at < times[gained], "NEW route predates advertisement")
    a_time, lifetime = data["A"][-1]
    deadline = a_time + lifetime * SECOND
    zero = next(t for t, life in data["B"] if not life)
    # The first zero cannot revive a lifetime that already expired.
    b_time, b_life = next(pair for pair in reversed(data["B"]) if pair[1])
    b_deadline = min(zero, b_time + b_life * SECOND)
    limit = max(deadline, zero) + 10 * SECOND
    require(min(times[-1], data["last_frame_ns"]) >= limit, "insufficient observation after retirement")

    # Check against the latest RIO available at each sample. A later refresh
    # cannot erase a stale observation. Repeated zeros never extend a deadline.
    hops = dict(zip(map(str, routers), ("A", "B")))
    stale = {}
    selected = {}
    for i, stamp in enumerate(times):
        require(all(h in hops for h in old[i]["gateways"]) and
                all(h == str(routers[1]) for h in new[i]["gateways"]), "unexpected next hop")
        keys = [hops[h] for h in old[i]["gateways"]]
        if new[i]["gateways"]:
            keys.append("new")
        for key in keys:
            if key != "new":
                selected[key] = i
            j = bisect_right(data[key], (stamp, 0xffffffff))
            if not j:
                continue  # OLD table rows can predate both fresh advertisements.
            received, life = data[key][j-1]
            expiry = received + life * SECOND
            if not life:
                expiry = b_deadline
            if stamp > expiry + 3 * SECOND:
                stale.setdefault(key, dict(sample_ns=stamp - begin, deadline_ns=expiry - begin))

    brackets = {}
    for key, last in selected.items():
        brackets[key] = [times[last] - begin, times[last+1] - begin]
    return dict(stale=bool(stale), peer_routes_checked=checked, first_stale=stale, cut_window_ns=end - begin,
                a_deadline_ns=deadline - begin, b_withdrawal_ns=zero - begin, b_deadline_ns=b_deadline - begin,
                b_first_new_ns=new_at - begin, a_remaining_at_b_zero_ns=max(0, deadline - zero),
                last_old_by_gateway_ns=brackets,
                old_disappearance_ns=[times[lost-1] - begin, times[lost] - begin],
                new_appearance_ns=[times[gained-1] - begin, times[gained] - begin],
                observed_past_deadlines_ns=min(times[-1], data["last_frame_ns"]) - max(deadline, zero))


def run_cli(analyzer, description):
    parser = PrivateParser(description=description, allow_abbrev=False)
    for name in ("capture", "old", "new", "events"):
        parser.add_argument(name)
    parser.add_argument("--macs", nargs=2, required=True)
    parser.add_argument("--routers", nargs=2, type=IPv6Address, required=True)
    parser.add_argument("--host-mac", required=True)
    parser.add_argument("--old-peer", type=IPv6Address)
    parser.add_argument("--new-peer", type=IPv6Address)
    args = parser.parse_args()
    try:
        with open(args.capture, "rb") as tap, open(args.old) as old, open(args.new) as new, open(args.events) as events:
            result = analyzer(tap, sampler["read_samples"](old), sampler["read_samples"](new),
                             events.read(), args.macs, args.routers, args.host_mac,
                             old_peer=args.old_peer, new_peer=args.new_peer)
    except (ValueError, KeyError, TypeError, OSError, OverflowError):
        parser.exit(2, "Cannot verify renumbering evidence\n")
    print(json.dumps(result, sort_keys=True))
    return int(result["stale"])


def main():
    return run_cli(analyze, __doc__)


if __name__ == "__main__":
    raise SystemExit(main())
