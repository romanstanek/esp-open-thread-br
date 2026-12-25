"""Check the advertised OMR routes on the same tap as a power-cut echo trial."""
from ipaddress import IPv6Address, IPv6Network
import struct

from echo_endpoints import require_routed_pair
from leader_wire import decode_echo
from matter_ports import _mac
from mdns_pcap import _frames, ipv6_vlan
from withdrawal_wire import ALL_NODES, ALL_NODES_MAC, _lifetimes, direct_ra


def _check_neighbor(ip, mac, dest_mac, target):
    # Positive RIOs can coexist with a neighbor advertisement that
    # explicitly clears IsRouter. Check direct gateway replies on this tap.
    body = ip[40:]
    length = int.from_bytes(ip[4:6], "big")
    multicast = ip[24] == 0xff
    pseudo = ip[8:40] + struct.pack("!II", length, 58)
    if (ip[8:24] != target or ip[7] != 255 or length != len(body) or length % 8 or body[1]
            or not body[4] & 0x80 or (multicast and (body[4] & 0x40 or ip[24:40] != ALL_NODES
                                                     or dest_mac != ALL_NODES_MAC))
            or sum(word for word, in struct.iter_unpack("!H", pseudo + body)) % 65535):
        raise ValueError("invalid gateway neighbor advertisement or missing Router flag")
    pos = 24
    while pos < length:
        kind, units = body[pos:pos+2]
        if not units or pos + units * 8 > length or (kind == 2 and (units != 1 or body[pos+2:pos+8] != mac)):
            raise ValueError("invalid gateway neighbor advertisement option")
        pos += units * 8


def _check_on_link(ip, peer):
    # _lifetimes has already validated the RA and every option boundary.
    # A Prefix Information Option with L=1 can make the host resolve the
    # peer directly, bypassing both gateways even without a competing RIO.
    pos = 56
    while pos < len(ip):
        kind, units = ip[pos:pos+2]
        if kind == 3:
            bits, flags = ip[pos+2:pos+4]
            if units != 4 or bits > 128:
                raise ValueError("malformed prefix information option")
            valid = int.from_bytes(ip[pos+4:pos+8], "big")
            if flags & 0x80 and valid and peer in IPv6Network((ip[pos+16:pos+32], bits), strict=False):
                raise ValueError("peer advertised on-link")
        pos += units * 8


def _coverage(events, first, cut, end):
    """Follow replacements in wire order. A shorter refresh supersedes the old deadline."""
    expiry = prior = at_cut = None
    count = 0
    for stamp, deadline in events:
        if stamp > end:
            break
        if stamp >= first and (expiry is None or expiry <= stamp):
            raise ValueError("missing or expired OMR route during trial")
        # Return and cable reports use the last counted RIO to compute
        # the lifetime at the final reply. A refresh tied with that reply
        # cannot establish whether its new deadline applied yet.
        if stamp == end and deadline != expiry:
            raise ValueError("ambiguous OMR lifetime at coverage end")
        if stamp == prior and deadline != expiry:
            raise ValueError("ambiguous simultaneous OMR refreshes")
        prior, expiry = stamp, deadline
        if stamp < cut:
            at_cut = expiry - cut
        count += 1
    if not at_cut or at_cut < 0 or expiry <= end:
        raise ValueError("OMR route expired or unavailable")
    return dict(advertisements=count, remaining_at_cut_ns=at_cut)


def route_observations(stream, host, peer, macs, routers, edge_ns, *, returning, reconnect_ns=None, uncertainty_ns=0):
    """A disappears or returns at edge_ns. A cable trial also supplies its reconnect time."""
    require_routed_pair(host, peer)
    if type(edge_ns) is not int or edge_ns <= 0:
        raise ValueError("invalid power edge")
    if reconnect_ns is not None and (returning or type(reconnect_ns) is not int or
                                     type(uncertainty_ns) is not int or uncertainty_ns < 0 or
                                     edge_ns + 2 * uncertainty_ns >= reconnect_ns):
        raise ValueError("invalid cable edges")
    if not isinstance(macs, (list, tuple)) or len(macs) != 3:
        raise ValueError("expected host and two gateway MAC addresses")
    client, a, b = map(_mac, macs)
    if len({client, a, b}) != 3:
        raise ValueError("duplicate MAC addresses")
    if (not isinstance(routers, (list, tuple)) or len(routers) != 2 or routers[0] == routers[1]
            or not all(isinstance(ip, IPv6Address) and ip.scope_id is None and
                       ip.packed[:8] == IPv6Address("fe80::").packed[:8] and any(ip.packed[8:])
                       for ip in routers)):
        raise ValueError("expected two distinct unscoped link-local gateway addresses")
    identities = {a: routers[0].packed, b: routers[1].packed}
    events = {a: [], b: []}
    neighbors = {a: 0, b: 0}
    first = last = vlan = None
    for stamp, frame in _frames(stream):
        mac = frame[6:12]
        if reconnect_ns is not None:
            if mac == a and edge_ns - uncertainty_ns <= stamp <= reconnect_ns + uncertainty_ns:
                raise ValueError("pulled gateway transmitted during cable outage or edge window")
        elif not returning and mac == a and stamp >= edge_ns:
            raise ValueError("old gateway transmitted after power loss")
        if returning and mac == a and stamp <= edge_ns:
            raise ValueError("returning gateway transmitted before or at power return")
        tags = ipv6_vlan(frame)
        if tags is None:
            continue
        ip = frame[14 + 4 * len(tags):]
        if len(ip) < 40 or ip[0] >> 4 != 6:
            raise ValueError("invalid IPv6 header")
        src, dst = ip[8:24], ip[24:40]
        request = (src, dst) == (host.packed, peer.packed)
        if request or (src, dst) == (peer.packed, host.packed):
            host_mac, gateway = (mac, frame[:6]) if request else (frame[:6], mac)
            if host_mac != client or gateway not in identities:
                raise ValueError("unexpected echo path")
            decode_echo(ip, request)
            # A cached route can direct a request to A after power returns
            # but before its first RIO. The return replay reports these
            # probes separately and still requires a survivor-only baseline.
            if returning and gateway == a and stamp <= edge_ns:
                raise ValueError("echo used returning gateway before or at power return")
            if request and first is None:
                first = stamp
            if not request:
                last = stamp
        elif direct_ra(ip, neighbor_targets=identities.values()):
            if (mac in identities or src in identities.values()) and identities.get(mac) != src:
                raise ValueError("conflicting gateway identity")
            lifetime, longer = _lifetimes(ip, mac, peer)
            _check_on_link(ip, peer)
            if longer:
                raise ValueError("more-specific route covers the peer")
            if lifetime is None:
                continue
            if mac not in identities or dst != ALL_NODES or frame[:6] != ALL_NODES_MAC:
                raise ValueError("unexpected OMR advertiser or destination")
            if reconnect_ns is not None and min(abs(stamp-edge_ns), abs(stamp-reconnect_ns)) <= uncertainty_ns:
                raise ValueError("ambiguous cable advertisement")
            if lifetime in (0, 0xffffffff) or stamp == edge_ns:
                raise ValueError("withdrawn, infinite or ambiguous OMR route")
            events[mac].append((stamp, stamp + lifetime * 1_000_000_000))
        elif ip[6] == 58 and len(ip) > 40 and ip[40] == 136 and ip[48:64] in identities.values():
            if identities.get(mac) != ip[48:64]:
                raise ValueError("conflicting gateway neighbor advertisement")
            _check_neighbor(ip, mac, frame[:6], identities[mac])
            neighbors[mac] += 1
        else:
            continue
        if vlan is not None and vlan != tags:
            raise ValueError("different VLANs for advertisements or probes")
        vlan = tags

    if first is None or last is None or not first < edge_ns < last:
        raise ValueError("missing echo bounds around power edge")
    return first, last, events[a], events[b], neighbors[a], neighbors[b]


def verify_routes(stream, host, peer, macs, routers, cut_ns):
    """Require continuous advertisements from both gateways through loss of the old one.

    MAC order is host, old, new. Router addresses are old, new. The caller
    separately validates the complete ping train and physical power edge.
    """
    first, last, old, new, old_na, new_na = route_observations(
        stream, host, peer, macs, routers, cut_ns, returning=False)
    return dict(old=_coverage(old, first, cut_ns, cut_ns),
                new=_coverage(new, first, cut_ns, last),
                neighbor_advertisements=dict(old=old_na, new=new_na))
