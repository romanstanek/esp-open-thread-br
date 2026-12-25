"""Locate a departing gateway's multicast OMR withdrawal on an Ethernet tap.

Only direct ICMPv6 RAs to all nodes count. The first matching zero-lifetime
RIO must follow an unexpired positive RIO from the same MAC and link-local
address. Do not include a later restart in this capture. This establishes
wire timing only, not host receipt or route removal. Validate the echo
stream separately with handoff_wire on the same capture.
"""
from ipaddress import IPv6Address, IPv6Network
import struct

from echo_endpoints import require_routed_pair
from matter_ports import _mac
from mdns_pcap import _frames, ipv6_vlan


ALL_NODES = IPv6Address("ff02::1").packed
ALL_NODES_MAC = bytes.fromhex("333300000001")


def require(condition):
    if not condition:
        raise ValueError("invalid or inconsistent gateway withdrawal evidence")


def _lifetimes(ip, mac, peer):
    lifetime, longer, _ = route_info(ip, mac, peer)
    return lifetime, longer


def route_info(ip, mac, peer):
    """Validate a direct RA and return /64 lifetime, longer routes and preference bits."""
    preference = None
    size = int.from_bytes(ip[4:6], "big")
    ra = ip[40:]
    require(ip[7] == 255 and size == len(ra) and size >= 16 and size % 8 == 0 and ra[1] == 0)
    pseudo = ip[8:40] + struct.pack("!II", size, 58)
    require(sum(word for word, in struct.iter_unpack("!H", pseudo + ra)) % 65535 == 0)
    match = None
    longer = {}
    positive = False
    saw_mac = False
    pos = 16
    while pos < size:
        kind, units = ra[pos:pos+2]
        end = pos + units * 8
        require(units and end <= size)
        option = ra[pos:end]
        pos = end
        if kind == 1:  # If present, the source link-layer address must agree.
            require(not saw_mac and units == 1 and option[2:] == mac)
            saw_mac = True
        elif kind == 24:
            bits, flags, lifetime = struct.unpack_from("!BBI", option, 2)
            require(units <= 3 and bits <= (units - 1) * 64 and flags & 0x18 != 0x10)
            positive |= lifetime > 0
            # RFC 4191 permits a 24-byte /64 RIO with unused trailing bits.
            if bits == 64 and option[8:16] == peer.packed[:8]:
                require(match is None)
                match = lifetime
                preference = flags & 0x18
            elif bits > 64 and peer in IPv6Network((option[8:24], bits), strict=False):
                # At most one prefix of each length can cover this peer.
                require(bits not in longer)
                longer[bits] = lifetime
    # Match the firmware's invalidating_ra rule for ALL RIOs in this RA.
    require(match != 0 or not positive)
    return match, longer, preference


def direct_ra(ip, *, neighbor_targets=()):
    """Skip other traffic but reject fragments and extension-wrapped RAs."""
    require(len(ip) >= 40 and ip[0] >> 4 == 6)
    protocol, offset = ip[6], 40
    while protocol in (0, 43, 60, 51):
        require(offset + 2 <= len(ip))
        following, length = ip[offset:offset+2]
        offset += (length + 2) * 4 if protocol == 51 else (length + 1) * 8
        require(offset <= len(ip))
        protocol = following
    require(protocol != 44)
    if protocol != 58:
        return False
    require(offset < len(ip))
    if ip[offset] == 136 and offset != 40 and ip[offset+8:offset+24] in neighbor_targets:
        raise ValueError("extension-wrapped gateway neighbor advertisement")
    if ip[offset] != 134:
        return False
    require(offset == 40)
    return True


def withdrawal_ns(stream, host, peer, macs, link_local, *, first_request_ns=None, advertisements=None):
    """Return the first matching withdrawal time in Unix nanoseconds.

    Use unscoped IPv6Address objects and Ethernet MAC strings ordered
    host, departing gateway, survivor. Exhausts the classic pcap stream.
    When first_request_ns is supplied, the last matching advertisement
    strictly before that request must still be live at launch. Optional
    advertisements collects validated positive /64s in capture order.
    """
    require_routed_pair(host, peer)
    require(isinstance(macs, (list, tuple)) and len(macs) == 3)
    client, old, new = map(_mac, macs)
    require(len({client, old, new}) == 3)
    require(isinstance(link_local, IPv6Address) and link_local.scope_id is None and
            link_local.packed[:8] == IPv6Address("fe80::").packed[:8] and any(link_local.packed[8:]))
    live_at_start = False
    specific = {}
    vlan = last = expiry = withdrawal = None
    for stamp, frame in _frames(stream):
        tags = ipv6_vlan(frame)
        if tags is None:
            continue
        ip = frame[14 + 4 * len(tags):]
        require(len(ip) >= 40 and ip[0] >> 4 == 6)
        src, dst = ip[8:24], ip[24:40]
        if (src, dst) in ((host.packed, peer.packed), (peer.packed, host.packed)):
            require(vlan is None or tags == vlan)
            vlan = tags
            continue
        if frame[6:12] != old and src != link_local.packed:
            continue
        if not direct_ra(ip):
            continue
        require(src == link_local.packed and frame[6:12] == old)
        require(dst == ALL_NODES and frame[:6] == ALL_NODES_MAC)
        require(vlan is None or tags == vlan)
        vlan = tags
        lifetime, longer, preference = route_info(ip, old, peer)
        for bits, seconds in longer.items():
            require(not seconds or withdrawal is None)
            deadline = stamp + seconds * 1_000_000_000
            require(bits not in specific or specific[bits][0] != stamp or specific[bits][1] == deadline)
            specific[bits] = stamp, deadline
        if lifetime is None:
            continue
        if lifetime:
            require(withdrawal is None)
            if advertisements is not None:
                advertisements.append((stamp, lifetime, preference))
            # Tied refreshes cannot establish which lifetime superseded
            # the other. Identical repeated observations are harmless.
            deadline = stamp + lifetime * 1_000_000_000
            require(last != stamp or expiry == deadline)
            last = stamp
            expiry = deadline
            if first_request_ns is not None and stamp < first_request_ns:
                live_at_start = first_request_ns < expiry
        elif withdrawal is None:
            require(last is not None and last < stamp < expiry)
            # Withdrawing the /64 does not remove a previously observed
            # more-specific route. Include zeros from this very RA.
            require(all(deadline <= stamp for _, deadline in specific.values()))
            withdrawal = stamp
    require(withdrawal is not None)
    if first_request_ns is not None:
        require(live_at_start and first_request_ns < withdrawal)
    return withdrawal
