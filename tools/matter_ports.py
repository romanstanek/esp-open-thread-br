"""Offline UDP socket preflight for an isolated two-device Matter trial.

python3 tools/matter_ports.py CAPTURE CONTROLLER ALWAYS_ON SLEEPY [--require-return]

Supply a full classic Ethernet pcap from an independent tap (after checksum
offload), then the wired controller IPv6 address and two Thread OMR addresses.
Both peers must share one /64 distinct from the controller's /64. All observed
traffic to or from the peers' UDP port 5540 must share one controller port.
Each peer needs outbound traffic and, with --require-return, inbound traffic.
IPv6 extension headers between these endpoints are refused, including fragments
whose ports cannot be inspected. Counts are datagrams, including retransmissions.
This does not decode Matter, prove commissioning or predict future socket reuse.
"""
import argparse
from ipaddress import IPv6Address
import json
import struct

from mdns_pcap import _frames


def _udp(frame, controller, peers):
    offset = 14
    while frame[offset - 2:offset] in (b"\x81\x00", b"\x88\xa8"):
        offset += 4
        if offset > 22 or offset > len(frame):
            raise ValueError("unsupported VLAN header")
    if frame[offset - 2:offset] != b"\x86\xdd":
        return
    ip = frame[offset:]
    if len(ip) < 40 or ip[0] >> 4 != 6:
        raise ValueError("invalid IPv6 header")
    src, dst = ip[8:24], ip[24:40]
    if src == controller and dst in peers:
        peer, direction = peers[dst], "outbound"
    elif dst == controller and src in peers:
        peer, direction = peers[src], "inbound"
    else:
        return
    length, protocol, hops = struct.unpack_from("!HBB", ip, 4)
    if protocol in (6, 58, 59):  # TCP, ICMPv6, no next header
        return
    if protocol != 17:
        raise ValueError("unsupported protocol or IPv6 extension header")
    udp = ip[40:]
    if len(udp) < 8 or length != len(udp):
        raise ValueError("invalid IPv6 payload length")
    sport, dport, size, checksum = struct.unpack_from("!4H", udp)
    client, service = (sport, dport) if direction == "outbound" else (dport, sport)
    if service != 5540:
        return
    if not client or len(ip) > 1280 or size != length or not hops or (direction == "outbound" and hops == 1):
        raise ValueError("invalid UDP tuple, size or hop limit")
    pseudo = ip[8:40] + struct.pack("!II", size, 17)
    padded = udp + (b"\0" if size % 2 else b"")
    if not checksum or sum(word for word, in struct.iter_unpack("!H", pseudo + padded)) % 65535:
        raise ValueError("invalid UDP checksum")
    return peer, direction, client, udp[8:]


def verify(stream, controller, always_on, sleepy, *, require_return=False):
    """Return anonymous counts for three IPv6Address inputs, or raise ValueError."""
    for addr in (controller, always_on, sleepy):
        data = addr.packed
        if (addr.scope_id is not None or not any(data[8:]) or
                not (data[0] & 0xfe == 0xfc or data[0] & 0xe0 == 0x20)):
            raise ValueError("expected unicast IPv6 endpoints")
    if (always_on == sleepy or always_on.packed[:8] != sleepy.packed[:8] or
            controller.packed[:8] == always_on.packed[:8]):
        raise ValueError("expected distinct peers on a separate Thread prefix")
    peers = {always_on.packed: "always_on", sleepy.packed: "sleepy"}
    counts = {name: dict(outbound=0, inbound=0) for name in peers.values()}
    port = None
    for _, frame in _frames(stream):
        observed = _udp(frame, controller.packed, peers)
        if observed is None:
            continue
        peer, direction, client, _ = observed
        if port is not None and client != port:
            raise ValueError("controller UDP port changed")
        port = client
        counts[peer][direction] += 1
    for values in counts.values():
        if not values["outbound"] or (require_return and not values["inbound"]):
            raise ValueError("missing required traffic for a peer")
    return dict(controller_port=port, peer_port=5540, **counts)


class PrivateParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes unexpected arguments, including addresses.
        super().error("check arguments or use --help")


def main():
    parser = PrivateParser(description="Check a shared controller UDP port offline.")
    parser.add_argument("capture")
    parser.add_argument("controller")
    parser.add_argument("always_on")
    parser.add_argument("sleepy")
    parser.add_argument("--require-return", action="store_true")
    args = parser.parse_args()
    try:
        endpoints = [IPv6Address(value) for value in (args.controller, args.always_on, args.sleepy)]
    except ValueError:
        parser.exit(2, "Invalid IPv6 endpoint\n")
    try:
        with open(args.capture, "rb") as stream:
            result = verify(stream, *endpoints, require_return=args.require_return)
    except OSError:
        parser.exit(2, "Cannot read capture\n")
    except ValueError as error:
        # Only fixed messages from verify() and the classic pcap reader.
        parser.exit(2, f"Preflight failed: {error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
