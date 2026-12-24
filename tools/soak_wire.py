"""Read complete sequential ping6 pairs from an independent mixed-traffic tap.

Exhaust the iterator before accepting evidence. The caller checks the
workload schedule, host timestamps and total number of pairs. The observed
Ethernet MAC addresses identify wired hops only.
"""
from echo_endpoints import require_routed_pair
from leader_wire import decode_echo
from matter_ports import _mac
from mdns_pcap import _frames, ipv6_vlan


def pairs(stream, host, peers, macs):
    """Yield (peer, payload size, two sequence-ordered probe dictionaries)."""
    if not isinstance(peers, (tuple, list)) or len(peers) != 2:
        raise ValueError("expected two Thread peers")
    for peer in peers:
        require_routed_pair(host, peer)
    targets = {peer.packed: peer for peer in peers}
    if len(targets) != 2 or peers[0].packed[:8] != peers[1].packed[:8]:
        raise ValueError("expected distinct Thread peers on one prefix")
    if not isinstance(macs, (tuple, list)) or len(macs) != 3:
        raise ValueError("expected host, MP10 and P4 MAC addresses")
    client, mp10, p4 = map(_mac, macs)
    if len({client, mp10, p4}) != 3:
        raise ValueError("expected distinct MAC addresses")
    gateways = {mp10: "mp10", p4: "p4"}

    vlan = previous = None
    probes, pending = [], {}
    for stamp, frame in _frames(stream):
        tags = ipv6_vlan(frame)
        if tags is None:
            continue
        ip = frame[14 + 4 * len(tags):]
        if len(ip) < 40 or ip[0] >> 4 != 6:
            raise ValueError("invalid IPv6 header")
        src, dst = ip[8:24], ip[24:40]
        if src == host.packed and dst in targets:
            request, peer = True, targets[dst]
            local, gateway = frame[6:12], frame[:6]
        elif dst == host.packed and src in targets:
            request, peer = False, targets[src]
            local, gateway = frame[:6], frame[6:12]
        else:
            continue
        if local != client or gateway not in gateways:
            raise ValueError("unexpected echo Ethernet path")
        if vlan is not None and tags != vlan:
            raise ValueError("mixed VLAN stacks in echo traffic")
        if previous is not None and stamp <= previous:
            raise ValueError("ambiguous echo timing")
        vlan, previous = tags, stamp
        ident, seq, data = decode_echo(ip, request)
        if not probes:
            if not request or seq != 0 or len(data) not in (8, 1232):
                raise ValueError("expected first soak echo request")
            target, identifier, size = peer, ident, len(data)
        if (peer, ident, len(data)) != (target, identifier, size):
            raise ValueError("changed peer, identifier or size within echo pair")
        if request:
            if seq != len(probes) or seq > 1:
                raise ValueError("missing or extra echo request")
            probes.append(dict(sent_ns=stamp, ingress=gateways[gateway]))
            pending[seq] = data
        else:
            if pending.pop(seq, None) != data:
                raise ValueError("unmatched or duplicate echo reply")
            probes[seq].update(received_ns=stamp, egress=gateways[gateway], hlim=ip[7])
            if len(probes) == 2 and not pending:
                yield target, size, tuple(probes)
                probes = []
    if previous is None or probes:
        raise ValueError("missing or incomplete echo pair")
