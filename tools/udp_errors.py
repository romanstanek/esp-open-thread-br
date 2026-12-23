"""Verify the two manual UDP boundary probes on a wired Ethernet tap."""
from ipaddress import IPv6Address, IPv6Network
from struct import iter_unpack, pack

from matter_ports import PrivateParser, _mac
from mdns_pcap import _frames, ipv6_vlan

HOST = IPv6Address("fd5a:33b4:1701:1::2").packed
ROUTER = IPv6Address("fd5a:33b4:1701:1::1").packed
THREAD = IPv6Network("fd5a:33b4:1701:2::/64")


def verify(stream, peer, client_mac, router_mac):
    client, router = _mac(client_mac), _mac(router_mac)
    addr = IPv6Address(peer)
    if client == router or addr.scope_id or addr not in THREAD or int(addr) - int(THREAD.network_address) < 2:
        raise ValueError("invalid manual topology")
    step, vlan, previous = 0, None, -1
    for stamp, frame in _frames(stream):
        tags = ipv6_vlan(frame)
        if tags is None:
            continue
        ip = frame[14 + 4 * len(tags):]
        if ip[8:40] == addr.packed + HOST:
            raise ValueError("unexpected peer response")
        outbound = ip[8:40] == HOST + addr.packed
        if not outbound and ip[8:40] != ROUTER + HOST:
            continue
        if not outbound and ip[6] == 58 and ip[40:41] in (b"\x87", b"\x88"):
            continue  # neighbor solicitation or advertisement
        if step >= 4 or outbound != (step % 2 == 0) or stamp <= previous:
            raise ValueError("unexpected order or extra traffic")
        if frame[:12] != (router + client if outbound else client + router) or (step and tags != vlan):
            raise ValueError("wrong Ethernet path")
        if not step:
            start = stamp
        elif stamp - start > 10_000_000_000:
            raise ValueError("trial exceeds ten seconds")
        vlan = tags
        length = len(ip) - 40
        if (length < 8 or ip[0] >> 4 != 6 or int.from_bytes(ip[4:6], "big") != length
                or ip[6] != (17 if outbound else 58) or (not outbound and ip[7] != 255)):
            raise ValueError("invalid direct IPv6 packet")
        data = ip[8:40] + pack("!II", length, ip[6]) + ip[40:] + bytes(length % 2)
        if sum(word for word, in iter_unpack("!H", data)) % 65535:
            raise ValueError("invalid transport checksum")
        small = step < 2
        if outbound:
            if (len(ip) != (64 if small else 1281) or ip[7] != (1 if small else 64)
                    or ip[40:46] != pack("!HHH", 49152, 5683, length) or ip[46:48] == bytes(2)):
                raise ValueError("wrong boundary probe")
            # lwIP checks hop expiry before decrement, then checks the MTU.
            quote = ip if small else ip[:7] + bytes([63]) + ip[8:1232]
        elif (stamp - previous > 2_000_000_000 or ip[40:42] != bytes([3 if small else 2, 0])
              or ip[44:48] != pack("!I", 0 if small else 1280) or ip[48:] != quote):
            raise ValueError("late or mismatched ICMPv6 error")
        previous = stamp
        step += 1
    if step != 4:
        raise ValueError("missing probe or reply")


if __name__ == "__main__":
    parser = PrivateParser(description=__doc__)
    parser.add_argument("capture")
    parser.add_argument("peer")
    parser.add_argument("client_mac")
    parser.add_argument("router_mac")
    args = parser.parse_args()
    try:
        with open(args.capture, "rb") as stream:
            verify(stream, args.peer, args.client_mac, args.router_mac)
    except (OSError, ValueError):
        raise SystemExit("FAIL  invalid manual UDP capture or topology") from None
    print("PASS  manual UDP Time Exceeded and Packet Too Big (MTU 1280) on wired path")
