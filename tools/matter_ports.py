"""Offline UDP socket preflight for an isolated two-device Matter trial.

python3 tools/matter_ports.py CAPTURE CONTROLLER ALWAYS_ON SLEEPY [--require-return]
    [--macs CONTROLLER_MAC GATEWAY_A_MAC GATEWAY_B_MAC] [--expect-path a b]

Supply a full classic Ethernet pcap from an independent tap (after checksum
offload), then the wired controller IPv6 address and two Thread OMR addresses.
Both peers must share one /64 distinct from the controller's /64. All observed
traffic to or from the peers' UDP port 5540 must share one controller port.
Each peer needs outbound traffic and, with --require-return, inbound traffic.
For a tap on the controller's Ethernet segment, supply three independently
identified unicast MACs in colon notation. This adds per-gateway counts for
each peer on one VLAN stack. Outbound uses the destination MAC and inbound
uses the source MAC. Without --expect-path either gateway may carry traffic.
Use --expect-path a b to require all requests via A and returns via B for
both peers, or b b for a separate survivor phase. Either implies --require-return.
MAC attribution identifies wired hops only and cannot prove forwarding.
IPv6 extension headers between these endpoints are refused, including fragments
whose ports cannot be inspected. Counts are datagrams, including retransmissions.
This does not decode Matter, prove commissioning or predict future socket reuse.
"""
import argparse
from ipaddress import IPv6Address
import json
import re
import struct

from mdns_pcap import _frames, ipv6_vlan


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


def _mac(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", value):
        raise ValueError("invalid Ethernet address")
    data = bytes.fromhex(value.replace(":", ""))
    if not any(data) or data[0] & 1:
        raise ValueError("expected unicast Ethernet address")
    return data


def verify(stream, controller, always_on, sleepy, *, require_return=False, macs=None, expect_path=None,
           observe=None, observe_frame=None):
    """Return anonymous counts for three IPv6Address inputs, or raise ValueError.

    An optional observer receives each validated datagram in capture order.
    A frame observer can also correlate multicast with unicast in capture
    order, including timestamp ties. Discard observations on any failure.
    """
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
    if expect_path is not None:
        if macs is None or len(expect_path) != 2 or any(g not in ("a", "b") for g in expect_path):
            raise ValueError("expected outbound and inbound gateway choices with MAC addresses")
        require_return = True
    if macs is not None:
        if len(macs) != 3:
            raise ValueError("expected controller and two gateway MAC addresses")
        host, first, second = map(_mac, macs)
        if len({host, first, second}) != 3:
            raise ValueError("expected distinct Ethernet addresses")
        gateways = {first: "a", second: "b"}
        paths = {g: {name: dict(outbound=0, inbound=0) for name in peers.values()} for g in gateways.values()}
        vlan = None
    port = None
    for stamp, frame in _frames(stream):
        observed = _udp(frame, controller.packed, peers)
        if observe_frame is not None:
            observe_frame(stamp, frame, observed)
        if observed is None:
            continue
        peer, direction, client, data = observed
        if port is not None and client != port:
            raise ValueError("controller UDP port changed")
        gateway = None
        if macs is not None:
            tags = ipv6_vlan(frame)
            if vlan is not None and tags != vlan:
                raise ValueError("mixed VLANs in trial traffic")
            vlan = tags
            dst, src = frame[:6], frame[6:12]
            outbound = direction == "outbound"
            controller_mac, gateway_mac = (src, dst) if outbound else (dst, src)
            if controller_mac != host or gateway_mac not in gateways:
                raise ValueError("unexpected controller or gateway Ethernet address")
            gateway = gateways[gateway_mac]
            if expect_path is not None and gateway != expect_path[0 if outbound else 1]:
                raise ValueError("unexpected gateway path")
            paths[gateway][peer][direction] += 1
        port = client
        counts[peer][direction] += 1
        if observe is not None:
            observe(stamp, peer, direction, gateway, data)
    for values in counts.values():
        if not values["outbound"] or (require_return and not values["inbound"]):
            raise ValueError("missing required traffic for a peer")
    result = dict(controller_port=port, peer_port=5540, **counts)
    if macs is not None:
        result["gateways"] = paths
    return result


class PrivateParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes unexpected arguments, including addresses.
        super().error("check arguments or use --help")


def main():
    parser = PrivateParser(description="Check a shared controller UDP port and wired gateways offline.",
                           allow_abbrev=False)
    parser.add_argument("capture")
    parser.add_argument("controller")
    parser.add_argument("always_on")
    parser.add_argument("sleepy")
    parser.add_argument("--require-return", action="store_true")
    parser.add_argument("--macs", nargs=3, metavar=("CONTROLLER_MAC", "GATEWAY_A_MAC", "GATEWAY_B_MAC"))
    parser.add_argument("--expect-path", nargs=2, choices=("a", "b"), metavar=("OUTBOUND", "INBOUND"),
                        help="require both peers to use these gateways in each direction (needs --macs)")
    args = parser.parse_args()
    try:
        endpoints = [IPv6Address(value) for value in (args.controller, args.always_on, args.sleepy)]
    except ValueError:
        parser.exit(2, "Invalid IPv6 endpoint\n")
    try:
        with open(args.capture, "rb") as stream:
            result = verify(stream, *endpoints, require_return=args.require_return,
                            macs=args.macs, expect_path=args.expect_path)
    except OSError:
        parser.exit(2, "Cannot read capture\n")
    except ValueError as error:
        # Only fixed messages from verify() and the classic pcap reader.
        parser.exit(2, f"Preflight failed: {error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
