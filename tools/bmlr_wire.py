"""Check an isolated single-group Backbone MLR notification on an Ethernet tap.

Use the Thread mesh-local /64, the registered multicast address, negotiated
timeout in seconds, and independently recorded primary MAC and link-local IP.
Optional --after checks another primary on the same tap after failover.
"""
from contextlib import ExitStack
from ipaddress import IPv6Address, IPv6Network
import json
import struct
import sys

from matter_ports import PrivateParser, _mac
from mdns_pcap import _frames, ipv6_vlan


def require(ok):
    if not ok:
        raise ValueError("unexpected Backbone MLR evidence")


def notification(ip, group, timeout):
    # Pinned OpenThread sends a NON POST, Uri-Path b/bmr, IP6 Addresses
    # and Timeout TLVs. This focused trial registers a single group.
    udp = ip[40:]
    require(len(udp) >= 12 and len(ip) <= 1280 and ip[6:8] == bytes((17, 1)))
    sport, dport, size, checksum = struct.unpack_from("!4H", udp)
    require(sport == dport == 61631 and size == len(udp) == int.from_bytes(ip[4:6], "big") and checksum)
    pseudo = ip[8:40] + struct.pack("!II", size, 17)
    require(sum(w for w, in struct.iter_unpack("!H", pseudo + udp + bytes(size % 2))) % 65535 == 0)
    coap = udp[8:]
    token = coap[0] & 15
    require(coap[0] >> 4 == 5 and token <= 8 and coap[1] == 2)
    expected = (b"\xb1b\x03bmr\xff\x0e\x10" + group.packed +
                b"\x0b\x04" + timeout.to_bytes(4, "big"))
    require(coap[4 + token:] == expected)
    return coap[2:4]


def phase(stream, destination, group, timeout, source):
    mac, local = source
    require(local.is_link_local and local.scope_id is None)
    ids = set()
    vlan = first = last = None
    for stamp, frame in _frames(stream):
        tags = ipv6_vlan(frame)
        if tags is None:
            continue
        ip = frame[14 + 4 * len(tags):]
        require(len(ip) >= 40 and ip[0] >> 4 == 6)
        if ip[24:40] != destination:
            continue
        require(frame[:6] == b"\x33\x33" + destination[-4:])
        require(frame[6:12] == mac and ip[8:24] == local.packed)
        mid = notification(ip, group, timeout)
        require(mid not in ids)
        ids.add(mid)
        if first is None:
            first, vlan = stamp, tags
        require(tags == vlan)
        last = stamp
    require(ids)
    return len(ids), first, last, vlan


def verify(mesh, group, timeout, before, after=None):
    network = IPv6Network(mesh)
    group = IPv6Address(group)
    require(network.prefixlen == 64 and network.network_address.packed[0] == 0xfd and "%" not in mesh)
    require(group.scope_id is None and group.is_multicast and 3 <= (group.packed[1] & 15) <= 14)
    require(not group.packed[1] & 0x80 and any(group.packed[2:]))
    require(0 < timeout < 0xffffffff)
    destination = b"\xff\x32\x00\x40" + network.network_address.packed[:8] + b"\0\0\0\3"

    def read(inputs):
        stream, mac, ip = inputs
        source = _mac(mac), IPv6Address(ip)
        return source, phase(stream, destination, group, timeout, source)

    primary, (count, _, last, tags) = read(before)
    result = dict(notifications=count, timeout_s=timeout)
    if after is not None:
        survivor, (n, first, _, new_tags) = read(after)
        require(primary[0] != survivor[0] and primary[1] != survivor[1])
        require(tags == new_tags and first > last)
        result.update(survivor_notifications=n, notification_gap_ns=first - last)
    return result


def main():
    parser = PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mesh")
    parser.add_argument("group")
    parser.add_argument("timeout", type=int)
    parser.add_argument("capture")
    parser.add_argument("mac")
    parser.add_argument("link_local")
    parser.add_argument("--after", nargs=3, metavar=("CAPTURE", "MAC", "LINK_LOCAL"))
    args = parser.parse_args()
    try:
        with ExitStack() as stack:
            def evidence(path, mac, ip):
                return stack.enter_context(open(path, "rb")), mac, ip
            result = verify(args.mesh, args.group, args.timeout,
                            evidence(args.capture, args.mac, args.link_local),
                            evidence(*args.after) if args.after else None)
    except (OSError, ValueError):
        print("Incomplete or inconsistent single-group BMLR capture", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
