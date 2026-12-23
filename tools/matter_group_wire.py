"""Match one direct two-light group command to a controller-side Ethernet tap.

Use a complete, isolated classic pcap and one JSON command result. Supply
the wired, always-on and sleepy IPv6 addresses and the MACs of the host and
two routers. The tap and controller must use synchronized clocks. Packet
matches cannot prove physical actuation, membership or Thread delivery.
With --after CAPTURE COMMAND --survivor {a,b}, compare a second invocation
after gateway removal. Keep gateway labels fixed. If both lights changed
Thread /64, supply their new addresses in role order with --after-peers.
"""
from hashlib import sha256
from ipaddress import IPv6Address
import json
import re

from matter_commands import ROLES, DIRECTIONS, _header, _unique, require
from matter_ports import PrivateParser, _mac, _udp, verify as verify_ports
from mdns_pcap import ipv6_vlan


def verify(stream, host, always, sleepy, macs, text, *, expected_transport="node-udp6"):
    row = json.loads(text, object_pairs_hook=_unique)
    return _verify_row(stream, host, always, sleepy, macs, row, expected_transport)


def _verify_row(stream, host, always, sleepy, macs, row, expected_transport, *, excluded=(), seen=None):
    if seen is None:
        seen = set()
    other = {ip.packed: role for ip, role in zip(excluded, ROLES)}
    require(macs is not None)
    require(isinstance(row, dict) and row.keys() == {
        "transport", "role", "action", "group", "states", "subscribed", "fabric", "binding",
        "started_ms", "invoked_ms", "changed_ms", "completed_ms", "port", "group_sha256", "unicast"})
    require(row["transport"] == expected_transport and expected_transport in ("node-udp6", "ipc"))
    require(row["role"] == "both" and row["action"] in ("group-on", "group-off") and row["subscribed"] is True)
    require(isinstance(row["fabric"], str) and re.fullmatch("[0-9a-f]{16}", row["fabric"]))
    port = row["port"]
    require(type(port) is int and 1024 <= port <= 65535 and port not in (5353, 5540))
    binding = sha256(host.packed + always.packed + sleepy.packed + port.to_bytes(2, "big")).hexdigest()
    require(binding == row["binding"])
    require(isinstance(row["group"], str))
    group = IPv6Address(row["group"])
    require(group.scope_id is None and group.packed[:5] == bytes.fromhex("ff350040fd")
            and any(group.packed[5:13]) and group.packed[13:] == bytes.fromhex("001234"))
    start, invoked, end = (row[key] for key in ("started_ms", "invoked_ms", "completed_ms"))
    for key in ("states", "changed_ms", "unicast"):
        require(isinstance(row[key], list) and len(row[key]) == 2)
    require(all(type(v) is int for v in [start, invoked, end, *row["changed_ms"]]))
    require(0 < start <= invoked <= end <= start + 180000)
    target = row["action"] == "group-on"
    for state, role, changed in zip(row["states"], ROLES, row["changed_ms"]):
        require(isinstance(state, dict) and state.keys() == {"role", "endpoint", "before", "on"} and
                type(state["endpoint"]) is int and 1 <= state["endpoint"] <= 65534 and
                state["role"] == role and state["before"] is (not target) and state["on"] is target)
        require(invoked <= changed <= min(end, invoked + 30000))

    vlan = group_ms = None
    before, returns = set(), set()
    digests = {(peer, direction): sha256() for peer in ROLES for direction in DIRECTIONS}

    def inspect(stamp, frame, unicast):
        nonlocal vlan, group_ms
        tags = ipv6_vlan(frame)
        if tags is None:
            return
        ip = frame[14 + len(tags) * 4:]
        ms = stamp // 1000000
        if unicast is None:
            if other:
                require(_udp(frame, host.packed, other) is None)
            if ip[8:24] != host.packed or ip[24] != 0xff:
                return
            # Link-local MLD uses a Hop-by-Hop header followed by ICMPv6.
            if ip[6] == 0 and ip[40:41] == b"\x3a" and ip[25] & 15 == 2:
                return
            dst = ip[24:40]
            packet = _udp(frame, host.packed, {dst: "group"})
            if packet is None:
                return
            _, _, client, payload = packet
            require(group_ms is None and dst == group.packed and client == port and ip[7] == 8)
            require(frame[:12] == b"\x33\x33" + dst[-4:] + _mac(macs[0]))
            # Pinned SDK private group session, source node and group ID.
            # Allow room for packet and exchange headers, command and MIC.
            require(len(payload) > 18 + 6 + 16 and payload[0] == 0x06 and payload[3] == 0x81)
            require(sha256(payload).hexdigest() == row["group_sha256"])
            require(invoked <= ms <= min(row["changed_ms"]) and len(before) == 4)
            group_ms = ms
        else:
            peer, direction, _, payload = unicast
            require(start <= ms <= end and payload)
            digests[peer, direction].update(len(payload).to_bytes(2, "big"))
            digests[peer, direction].update(payload)
            encrypted, pairing = _header(payload, direction)
            require(pairing is None)
            # Count retransmissions in the transcript but never let them
            # stand in for a new exchange or a post-multicast report.
            fingerprint = sha256(payload).digest()
            if encrypted and fingerprint not in seen:
                seen.add(fingerprint)
                if group_ms is None:
                    before.add((peer, direction))
                elif direction == "inbound" and ms <= row["changed_ms"][ROLES.index(peer)]:
                    returns.add(peer)
        require(vlan is None or tags == vlan)
        vlan = tags

    result = verify_ports(stream, host, always, sleepy, macs=macs, require_return=True, observe_frame=inspect)
    require(group_ms is not None and result["controller_port"] == port and returns == set(ROLES))
    for log, peer in zip(row["unicast"], ROLES):
        require(isinstance(log, dict) and log.keys() == {"role", *DIRECTIONS} and log["role"] == peer)
        for direction in DIRECTIONS:
            part = log[direction]
            require(isinstance(part, dict) and type(part.get("count")) is int)
            require(part == dict(count=result[peer][direction], sha256=digests[peer, direction].hexdigest()))
    return dict(action=row["action"], transport=expected_transport, gateways=result["gateways"],
                vlan_sha256=sha256(b"".join(tag + vid.to_bytes(2, "big") for tag, vid in vlan)).hexdigest(),
                change_after_multicast_ms=[t - group_ms for t in row["changed_ms"]])


def verify_handoff(before, after, survivor, *, moved=False):
    """Compare two previously verified trials using the same controller and gateway labels."""
    require(survivor in ("a", "b"))
    first, last = before["row"], after["row"]
    for key in ("fabric", "group", "port", "transport"):
        require(first[key] == last[key])
    require((first["binding"] != last["binding"]) == moved)
    if moved:
        require(first["action"] == "group-on" and last["action"] == "group-off")
    require([s["endpoint"] for s in first["states"]] == [s["endpoint"] for s in last["states"]])
    require(first["completed_ms"] < last["started_ms"])
    require(first["action"] != last["action"] and first["group_sha256"] != last["group_sha256"])
    require(before["result"]["vlan_sha256"] == after["result"]["vlan_sha256"])
    departed = "b" if survivor == "a" else "a"
    previous = before["result"]["gateways"][departed]
    paths = after["result"]["gateways"]
    require(any(previous[role][direction] for role in ROLES for direction in DIRECTIONS))
    for role in ROLES:
        for direction in DIRECTIONS:
            require(paths[departed][role][direction] == 0 and paths[survivor][role][direction] > 0)


def compare(before_stream, before_text, after_stream, after_text, host, peers, macs, survivor,
            *, after_peers=None, expected_transport="node-udp6"):
    """Validate both address bindings and packet histories before comparing gateway use."""
    moved = after_peers is not None
    if moved:
        require(len(after_peers) == 2 and all(ip.packed[0] == 0xfd for ip in (host, *peers, *after_peers)))
        require(peers[0].packed[:8] != after_peers[0].packed[:8])
    seen = set()

    def trial(stream, text, current, excluded):
        row = json.loads(text, object_pairs_hook=_unique)
        result = _verify_row(stream, host, *current, macs, row, expected_transport, excluded=excluded, seen=seen)
        return dict(row=row, result=result)

    before = trial(before_stream, before_text, peers, after_peers or ())
    after = trial(after_stream, after_text, after_peers if moved else peers, peers if moved else ())
    verify_handoff(before, after, survivor, moved=moved)
    return dict(before=public(before["result"]), after=public(after["result"]), survivor=survivor, renumbered=moved)


def public(result):
    return {k: v for k, v in result.items() if k != "vlan_sha256"}


if __name__ == "__main__":
    parser = PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("capture")
    for name in ("host", "always", "sleepy"):
        parser.add_argument(name, type=IPv6Address)
    parser.add_argument("--macs", nargs=3, required=True, metavar=("HOST", "A", "B"))
    parser.add_argument("--command", required=True)
    parser.add_argument("--after", nargs=2, metavar=("CAPTURE", "COMMAND"))
    parser.add_argument("--survivor", choices=("a", "b"))
    parser.add_argument("--after-peers", type=IPv6Address, nargs=2, metavar=("ALWAYS_ON", "SLEEPY"))
    args = parser.parse_args()
    try:
        require(bool(args.after) == bool(args.survivor))
        require(not args.after_peers or args.after)
        with open(args.capture, "rb") as stream, open(args.command) as log:
            if args.after:
                with open(args.after[0], "rb") as later, open(args.after[1]) as second:
                    result = compare(stream, log.read(), later, second.read(), args.host,
                                     (args.always, args.sleepy), args.macs, args.survivor,
                                     after_peers=args.after_peers)
            else:
                result = public(verify(stream, args.host, args.always, args.sleepy, args.macs, log.read()))
    except (OSError, ValueError, RecursionError):
        parser.exit(2, "Cannot verify group evidence\n")
    print(json.dumps(result, sort_keys=True))
