"""Read an isolated replacement-leader echo trial on the Mac's Ethernet segment.

Use a full classic pcap from an independent tap after checksum offload.
Supply the host and Thread peer IPv6Address objects and MAC strings in
(host, B, A) order. Only direct ICMPv6 echo is allowed between this pair,
on one VLAN stack and using one identifier for at most 65536 requests.
Unanswered requests and reordered replies are permitted. Exhaust the
iterator before trusting results. Timing and phase checks belong to the
caller. The observed MACs identify wired paths, not radio acknowledgments.
"""
from ipaddress import IPv6Address
import struct

from echo_endpoints import require_routed_pair
from matter_ports import _mac
from mdns_pcap import _frames, ipv6_vlan


def packets(stream, host, peer, macs):
    """Yield (timestamp_ns, 'request' or reply gateway 'B'/'A', id, seq, payload)."""
    for stamp, request, gateway, echo_id, seq, payload in switched_packets(stream, host, peer, macs):
        if request and gateway != "B":
            raise ValueError("request did not use fixed ingress B")
        yield stamp, "request" if request else gateway, echo_id, seq, payload


def switched_packets(stream, host, peer, macs, *, allow_gaps=False, train_size=None, hop_limits=None,
                     capture_info=None):
    """Yield (timestamp_ns, is_request, gateway 'B'/'A', id, seq, payload) for either ingress.

    Only the diagnostic handoff reader permits skipped request numbers.
    That reader uses increasing sequences without wrap and checks both
    boundaries, timing and the host log. Replies still require a request.
    """
    require_routed_pair(host, peer)
    if not isinstance(macs, (tuple, list)) or len(macs) != 3:
        raise ValueError("expected host and two gateway MAC addresses")
    client, b, a = map(_mac, macs)
    if len({client, b, a}) != 3:
        raise ValueError("expected distinct MAC addresses")

    vlan = identifier = next_seq = None
    outstanding = {}
    count = 0
    for stamp, frame in _frames(stream):
        tags = ipv6_vlan(frame)
        if tags is None:
            continue
        ip = frame[14 + 4 * len(tags):]
        if len(ip) < 40 or ip[0] >> 4 != 6:
            raise ValueError("invalid IPv6 header")
        src, dst = ip[8:24], ip[24:40]
        if src == host.packed and dst == peer.packed:
            request = True
            if frame[:6] not in (b, a) or frame[6:12] != client:
                raise ValueError("unexpected request Ethernet path")
            gateway = "B" if frame[:6] == b else "A"
        elif src == peer.packed and dst == host.packed:
            request = False
            if frame[:6] != client or frame[6:12] not in (b, a):
                raise ValueError("unexpected reply Ethernet path")
            gateway = "B" if frame[6:12] == b else "A"
        else:
            continue
        if vlan is not None and tags != vlan:
            raise ValueError("mixed VLAN stacks in echo traffic")
        if vlan is None and capture_info is not None:
            capture_info["vlan"] = tags
        vlan = tags
        echo_id, seq, payload = decode_echo(ip, request)
        if train_size is not None:
            # Campaign replay scans both trains separately in the same
            # capture. Validate every frame and the common VLAN first.
            if train_size not in (8, 1232) or len(payload) not in (8, 1232):
                raise ValueError("unexpected campaign echo size")
            if len(payload) != train_size:
                continue
        if not request and hop_limits is not None:
            hop_limits[seq] = ip[7]
        if identifier is not None and identifier != echo_id:
            raise ValueError("echo identifier changed")
        identifier = echo_id
        if request:
            if count >= 65536 or (next_seq is not None and seq != next_seq and
                                  (not allow_gaps or seq < next_seq)):
                raise ValueError("missing or repeated echo request")
            count += 1
            next_seq = seq + 1 if allow_gaps else (seq + 1) % 65536
            outstanding[seq] = (stamp, payload)
        else:
            original = outstanding.pop(seq, None)
            if original is None or original[0] >= stamp or original[1] != payload:
                raise ValueError("unmatched, duplicate or ambiguous echo reply")
        yield stamp, request, gateway, echo_id, seq, payload
    if not count:
        raise ValueError("no echo requests observed")


def decode_echo(ip, request):
    """Validate a complete routed ICMPv6 echo, excluding Ethernet headers."""
    if len(ip) < 40 or ip[0] >> 4 != 6:
        raise ValueError("invalid IPv6 header")
    src, dst = ip[8:24], ip[24:40]
    length, protocol, hops = struct.unpack_from("!HBB", ip, 4)
    if protocol != 58 or not 8 <= length <= 1240 or len(ip) != 40 + length:
        raise ValueError("expected direct ICMPv6 echo within Thread MTU")
    if hops < (2 if request else 1):
        raise ValueError("invalid echo hop limit")
    icmp = ip[40:]
    typ, code, _, echo_id, seq = struct.unpack_from("!BBHHH", icmp)
    if typ != (128 if request else 129) or code:
        raise ValueError("unexpected ICMPv6 type or code")
    pseudo = src + dst + struct.pack("!II", length, protocol)
    padded = icmp + (b"\0" if length % 2 else b"")
    if sum(word for word, in struct.iter_unpack("!H", pseudo + padded)) % 65535:
        raise ValueError("invalid ICMPv6 checksum")
    return echo_id, seq, icmp[8:]
