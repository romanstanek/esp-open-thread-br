"""Read offline Ethernet mDNS evidence, without decoding DNS or opening a socket.

Requires full classic pcap 2.4 frames (Ethernet II, optionally one or two
802.1Q/802.1ad tags). Capture on the receiving side to avoid checksum offload.
No pcapng, FCS trailers, fragments, jumbograms or extension-wrapped mDNS.
Only IPv6 UDP 5353-to-5353 is evidence. Legacy queries and IPv4 are ignored.
Require an individual sender and the mapped Ethernet group for multicast.
Timestamps must be nondecreasing across the entire capture, including skipped
traffic. Exhaust the iterator before accepting evidence. An empty result says
nothing about whether the capture included the expected traffic.
"""
from ipaddress import IPv6Address
import struct
from typing import BinaryIO, Iterator, Tuple


_FORMATS = {
    bytes.fromhex("d4c3b2a1"): ("<", 1000),
    bytes.fromhex("a1b2c3d4"): (">", 1000),
    bytes.fromhex("4d3cb2a1"): ("<", 1),
    bytes.fromhex("a1b23c4d"): (">", 1),
}
_GROUP = IPv6Address("ff02::fb")


def _frames(stream):
    header = stream.read(24)
    if len(header) != 24 or header[:4] not in _FORMATS:
        raise ValueError("expected classic pcap header")
    endian, unit_ns = _FORMATS[header[:4]]
    major, minor, snaplen, link = struct.unpack_from(endian + "HH8xII", header, 4)
    if (major, minor) != (2, 4) or snaplen < 14 or link != 1:
        raise ValueError("expected pcap 2.4 Ethernet without FCS")
    previous = -1
    while record := stream.read(16):
        if len(record) != 16:
            raise ValueError("partial pcap record header")
        seconds, fraction, size, original = struct.unpack(endian + "4I", record)
        stamp = seconds * 1_000_000_000 + fraction * unit_ns
        if fraction * unit_ns >= 1_000_000_000 or stamp < previous:
            raise ValueError("invalid or decreasing capture timestamp")
        previous = stamp
        if not 14 <= size <= min(snaplen, 1 << 20) or size != original:
            raise ValueError("invalid or truncated Ethernet frame")
        frame = stream.read(size)
        if len(frame) != size:
            raise ValueError("partial pcap record body")
        yield stamp, frame


def ipv6_vlan(frame):
    # Match TPID and VLAN ID at each layer. Priority and drop eligibility
    # can legitimately differ between multicast and unicast packets.
    tags = []
    offset = 12
    while frame[offset:offset+2] in (b"\x81\x00", b"\x88\xa8"):
        if len(tags) >= 2 or len(frame) < offset + 6:
            raise ValueError("unsupported VLAN header")
        vid = int.from_bytes(frame[offset+2:offset+4], "big") & 0xfff
        if vid == 0xfff:
            raise ValueError("reserved VLAN ID")
        tags.append((frame[offset:offset+2], vid))
        offset += 4
    return tags if frame[offset:offset+2] == b"\x86\xdd" else None


def packets(stream: BinaryIO) -> Iterator[Tuple[int, IPv6Address, IPv6Address, bytes]]:
    """Yield (timestamp_ns, source, destination, DNS bytes), or raise ValueError."""
    for stamp, src, dst, payload, _ in packets_with_mac(stream):
        yield stamp, src, dst, payload


def packets_with_mac(stream: BinaryIO) -> Iterator[Tuple[int, IPv6Address, IPv6Address, bytes, bytes]]:
    """Keep the Ethernet sender with each validated mDNS datagram."""
    for stamp, frame in _frames(stream):
        tags = ipv6_vlan(frame)
        if tags is None:
            continue
        offset = 14 + 4 * len(tags)
        ip = frame[offset:]
        if len(ip) < 40 or ip[0] >> 4 != 6:
            raise ValueError("invalid IPv6 header")
        length, protocol, hops = struct.unpack_from("!HBB", ip, 4)
        # Short unrelated frames may contain Ethernet minimum-frame padding.
        if len(ip) < 40 + length or len(ip) > max(40 + length, 60 - offset):
            raise ValueError("invalid IPv6 payload length")
        end = 40 + length
        start = 40
        # Ordinary MLD traffic has a Hop-by-Hop header. Distinguish it from
        # unsupported UDP encapsulation instead of silently losing evidence.
        while protocol in (0, 43, 60, 51):
            if start + 2 > end:
                raise ValueError("partial IPv6 extension header")
            following, size = ip[start:start + 2]
            start += (size + 2) * 4 if protocol == 51 else (size + 1) * 8
            if start > end:
                raise ValueError("invalid IPv6 extension length")
            protocol = following
        if protocol == 44:
            raise ValueError("fragmented IPv6 capture unsupported")
        if protocol != 17:
            continue
        udp = ip[start:end]
        if len(udp) < 8:
            raise ValueError("short UDP header")
        source, dest, size, checksum = struct.unpack_from("!4H", udp)
        if size != len(udp):
            raise ValueError("invalid UDP length")
        if source != 5353 or dest != 5353:
            continue
        if start != 40:
            raise ValueError("mDNS with IPv6 extension headers unsupported")
        src, dst = IPv6Address(ip[8:24]), IPv6Address(ip[24:40])
        if hops != 255 or not src.is_link_local:
            raise ValueError("invalid mDNS hop limit or source scope")
        if dst.is_unspecified or dst.is_loopback or (dst.is_multicast and dst != _GROUP):
            raise ValueError("invalid mDNS destination")
        # Validate before discarding the Ethernet header. Every mDNS
        # consumer must be able to trust a multicast update or goodbye.
        if not any(frame[6:12]) or frame[6] & 1:
            raise ValueError("invalid mDNS Ethernet source")
        if dst == _GROUP and frame[:6] != b"\x33\x33" + _GROUP.packed[-4:]:
            raise ValueError("wrong mDNS Ethernet multicast destination")
        pseudo = ip[8:40] + struct.pack("!II", size, 17)
        padded = udp + (b"\0" if size % 2 else b"")
        if not checksum or sum(word for word, in struct.iter_unpack("!H", pseudo + padded)) % 65535:
            raise ValueError("invalid mDNS UDP checksum")
        yield stamp, src, dst, udp[8:], frame[6:12]
