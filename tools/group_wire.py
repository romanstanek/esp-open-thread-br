"""Compare marked multicast datagrams with a full independent Ethernet tap capture.

Accept classic pcap as in mdns_pcap, with up to two VLAN tags. Every frame
containing the trial marker must be plain IPv6 UDP and match the next tuple.
Capture on the receiving side so UDP checksums are present.
"""
from ipaddress import IPv6Address
import struct

from mdns_pcap import _frames


_MARKER = b"OBR1-"


def _datagram(frame):
    offset = 14
    while frame[offset - 2:offset] in (b"\x81\x00", b"\x88\xa8"):
        offset += 4
        if offset > 22 or offset > len(frame):
            raise ValueError("invalid trial VLAN header")
    ip = frame[offset:]
    if frame[offset - 2:offset] != b"\x86\xdd" or len(ip) < 48 or ip[0] >> 4 != 6:
        raise ValueError("expected trial IPv6 frame")
    length, protocol, hops = struct.unpack_from("!HBB", ip, 4)
    udp = ip[40:]
    if protocol != 17 or length != len(udp):
        raise ValueError("expected direct IPv6 UDP payload")
    src, dst = IPv6Address(ip[8:24]), IPv6Address(ip[24:40])
    if not dst.is_multicast or frame[:6] != b"\x33\x33" + dst.packed[-4:]:
        raise ValueError("invalid multicast destination")
    sport, dport, size, checksum = struct.unpack_from("!4H", udp)
    if size != length or not checksum or _MARKER not in udp[8:]:
        raise ValueError("invalid trial UDP datagram")
    pseudo = ip[8:40] + struct.pack("!II", size, 17)
    padded = udp + (b"\0" if size % 2 else b"")
    if sum(word for word, in struct.iter_unpack("!H", pseudo + padded)) % 65535:
        raise ValueError("invalid trial UDP checksum")
    return src, dst, sport, dport, hops, udp[8:]


def verify_wire(stream, expected):
    """Match (src, dst, sport, dport, hops, payload) in order and return the count."""
    count = 0
    seen = set()
    for _, frame in _frames(stream):
        if _MARKER not in frame:
            continue
        item = _datagram(frame)
        if count >= len(expected) or item != expected[count] or item in seen:
            raise ValueError("unexpected trial frame")
        seen.add(item)
        count += 1
    if count != len(expected):
        raise ValueError("missing trial frame")
    return count
