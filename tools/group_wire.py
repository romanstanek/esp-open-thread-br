"""Compare marked multicast datagrams with a full independent Ethernet tap capture.

Accept classic pcap as in mdns_pcap, with up to two VLAN tags. Every frame
containing the trial marker must be plain IPv6 UDP and match the next tuple.
Capture on the receiving side so UDP checksums are present.
"""
from ipaddress import IPv6Address
import struct

from mdns_pcap import _frames, ipv6_vlan


_MARKER = b"OBR1-"


def _datagram(frame, tags):
    offset = 14 + 4 * len(tags)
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


def wire_window(stream, expected):
    """Match trial tuples and retain the sender and tap bounds for paired replay."""
    count = 0
    seen = set()
    sender = first = last = None
    for stamp, frame in _frames(stream):
        if _MARKER not in frame:
            continue
        tags = ipv6_vlan(frame)
        if tags is None or not any(frame[6:12]) or frame[6] & 1:
            raise ValueError("invalid trial sender or frame type")
        current = frame[6:12], tags
        if sender is not None and sender != current:
            raise ValueError("trial sender or VLAN changed")
        sender = current
        if first is None:
            first = stamp
        # group_trial.send sleeps two seconds between sends. Allow 100 ms
        # of early tap jitter and no upper bound on scheduling delays.
        elif stamp - last < 1_900_000_000:
            raise ValueError("trial marker spacing below 1.9 seconds")
        last = stamp
        item = _datagram(frame, tags)
        if count >= len(expected) or item != expected[count] or item in seen:
            raise ValueError("unexpected trial frame")
        seen.add(item)
        count += 1
    if count != len(expected):
        raise ValueError("missing trial frame")
    return count, sender, first, last


def verify_wire(stream, expected):
    return wire_window(stream, expected)[0]
