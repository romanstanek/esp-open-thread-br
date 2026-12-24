"""Match a single cold boot to an independent, full classic Ethernet pcap.

Times are UTC nanoseconds. The first advertisement is the first positive
OMR /64 seen on this tap after power return. This does not establish host
route selection, nor exclude a host route retained across the power cut.
"""
from ipaddress import IPv6Address

from echo_endpoints import require_routed_pair
from leader_wire import decode_echo
from matter_ports import _mac
from mdns_pcap import _frames, ipv6_vlan
from power_routes import _check_neighbor, _check_on_link
from withdrawal_wire import ALL_NODES, ALL_NODES_MAC, _lifetimes, direct_ra

MS = 1_000_000
S = 1000 * MS


def require(valid, message):
    if not valid:
        raise ValueError(message)


def inspect(stream, host, peer, client_mac, gateway_mac, router, *, cut_ns, return_ns,
            earliest_ns, latest_ns, ping_start_ns, ping_end_ns, rtts_ns, uncertainty_ns,
            link_up_ns=None, reply_ns=None, reply_order=None, hops=None):
    """RTTs, optional CLI arrival times and hop limits are indexed by sequence."""
    require_routed_pair(host, peer)
    client, gateway = _mac(client_mac), _mac(gateway_mac)
    require(client != gateway and isinstance(router, IPv6Address) and router.scope_id is None
            and router.packed[:8] == IPv6Address("fe80::").packed[:8] and any(router.packed[8:]),
            "invalid cold-start gateway identity")
    require(all(type(t) is int for t in (cut_ns, return_ns, earliest_ns, latest_ns,
                                         ping_start_ns, ping_end_ns, uncertainty_ns))
            and 0 <= uncertainty_ns <= 100 * MS
            and 0 < cut_ns < return_ns <= earliest_ns <= latest_ns <= ping_start_ns < ping_end_ns,
            "invalid cold-start tap timing")
    edge = return_ns if link_up_ns is None else link_up_ns
    require(type(edge) is int and return_ns <= edge <= latest_ns, "invalid carrier edge")
    for values in (rtts_ns, reply_ns, hops):
        if values is not None:
            require(isinstance(values, (list, tuple)) and len(values) == 2 and
                    all(type(v) is int for v in values), "expected two CLI observations")
    require(rtts_ns is not None and min(rtts_ns) >= 0, "invalid CLI RTT")
    if reply_ns is not None:
        require(all(ping_start_ns <= v <= ping_end_ns for v in reply_ns), "CLI reply outside command")

    # One common offset must explain the first RIO and both probes.
    low, high = -uncertainty_ns, uncertainty_ns

    def bracket(stamp, earliest, latest):
        nonlocal low, high
        low, high = max(low, earliest - stamp), min(high, latest - stamp)
        require(low <= high, "tap and console timing disagree")

    baseline, conflicting_clients = set(), set()
    vlan = previous = first = expiry = identifier = None
    count = 0
    sent, replies, errors = [], {}, []
    for stamp, frame in _frames(stream):
        mac = frame[6:12]
        if mac == gateway:
            require(stamp < cut_ns - uncertainty_ns or stamp > edge + uncertainty_ns,
                    "gateway transmitted during power or carrier outage or edge window")
        tags = ipv6_vlan(frame)
        if tags is None:
            continue
        if stamp < cut_ns - uncertainty_ns:
            baseline.add(tuple(tags))
        ip = frame[14 + 4 * len(tags):]
        require(len(ip) >= 40 and ip[0] >> 4 == 6, "invalid IPv6 frame")
        src, dst = ip[8:24], ip[24:40]
        if src == host.packed and mac != client:
            conflicting_clients.add(tuple(tags))
        require(src != router.packed or mac == gateway, "conflicting gateway identity")
        request = (src, dst) == (host.packed, peer.packed)
        if request or (src, dst) == (peer.packed, host.packed):
            require((mac, frame[:6]) == ((client, gateway) if request else (gateway, client)),
                    "wrong echo path")
            require(first is not None and stamp < expiry, "missing or expired OMR route")
            bracket(stamp, ping_start_ns, ping_end_ns)
            ident, seq, data = decode_echo(ip, request)
            if identifier is None:
                identifier = ident
            require(ident == identifier and len(data) == 8 and seq < 2, "unexpected echo")
            if request:
                require(seq == len(sent), "duplicate or missing echo request")
                if seq:
                    require(900*MS <= stamp - sent[0][0] <= 1100*MS, "unexpected echo spacing")
                sent.append((stamp, data))
            else:
                require(seq < len(sent) and seq not in replies and sent[seq][1] == data, "unmatched echo")
                error = abs(stamp - sent[seq][0] - rtts_ns[seq])
                require(error <= 20*MS, "tap and CLI RTT disagree")
                if hops is not None:
                    require(ip[7] == hops[seq], "tap and CLI hop limits disagree")
                if reply_ns is not None:
                    bracket(stamp, reply_ns[seq] - 5*MS, reply_ns[seq] + 5*MS)
                errors.append(error)
                replies[seq] = stamp
        elif direct_ra(ip, neighbor_targets=(router.packed,)):
            require(mac != gateway or src == router.packed, "wrong gateway RA source")
            lifetime, longer = _lifetimes(ip, mac, peer)
            _check_on_link(ip, peer)
            require(not longer, "more-specific route to peer")
            if lifetime is None:
                continue
            require(mac == gateway and dst == ALL_NODES and frame[:6] == ALL_NODES_MAC,
                    "competing or unexpected OMR advertisement")
            require(0 < lifetime < 0xffffffff, "withdrawn or infinite OMR route")
            if stamp > return_ns:
                if first is None:
                    bracket(stamp, earliest_ns, latest_ns)
                    first = stamp
                else:
                    require(stamp < expiry, "expired OMR before refresh")
                expiry = stamp + lifetime*S
                count += 1
        elif ip[6] == 58 and ip[40:41] == b'\x88' and ip[48:64] == router.packed:
            require(mac == gateway, "conflicting neighbor advertisement")
            _check_neighbor(ip, gateway, frame[:6], router.packed)
        else:
            continue
        require(vlan is None or vlan == tags, "inconsistent cold-start VLAN")
        require(previous is None or stamp > previous, "ambiguous packet ordering")
        vlan, previous = tags, stamp

    require(len(replies) == 2 and tuple(vlan) in baseline, "missing pre-cut coverage or echo replies")
    require(tuple(vlan) not in conflicting_clients, "conflicting wired host identity")
    if reply_order is not None:
        require(tuple(replies) == reply_order, "tap and CLI sequence order disagree")
    if reply_ns is not None:
        require(reply_ns[next(iter(replies))] == min(reply_ns), "CLI and tap reply order disagree")
    delta = first - return_ns
    return dict(return_to_first_rio_ns=delta, return_to_first_rio_lower_ns=delta + low,
                return_to_first_rio_upper_ns=delta + high, first_rio_to_request_ns=sent[0][0] - first,
                advertisements=count, replies=len(replies), max_rtt_difference_ns=max(errors))
