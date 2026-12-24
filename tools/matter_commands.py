#!/usr/bin/env python3
"""Match direct Matter commands to one passive controller-side Ethernet capture.

python3 tools/matter_commands.py CAPTURE CONTROLLER ALWAYS_ON SLEEPY
    --macs CONTROLLER_MAC A_MAC B_MAC --expect-path a b --commands LOG
    [--retained-from PAIRED_LOG [--paired-capture PCAP --paired-path a b]]
    [--paired-peers OLD_ALWAYS_ON OLD_SLEEPY] [--grants WINDOW [WINDOW ...]]
    [--paired-grants INITIAL_WINDOW [INITIAL_WINDOW ...]]
    [--build-root ROOT --report-sha256 PIN --gateways BOARD_A BOARD_B]
    [--child-observations BEFORE AFTER [--paired-child-observations BEFORE AFTER]]

Save one JSON result per command in capture order. Both lights start off.
Each executes pair, on and off, with no overlapping command windows. Use
the same clock for the controller and tap. Each direction includes every
UDP payload in order, including repeats. Every command needs fresh encrypted
unicast traffic outbound then inbound in capture order. For pairing this
must follow a PBKDF parameter exchange, matched by public Matter headers.
Identical setup datagrams may repeat only within one pairing command.
Matching bytes do not authenticate devices or establish which datagram
caused an observed state change.

With --retained-from, supply the six earlier pair/on/off results separately.
Supply --paired-capture and --paired-path to recheck the six commands,
require the same VLAN stack on both captures and exclude earlier
encrypted payloads from the four retained exchanges.
Otherwise only the earlier log and its direction digests are compared.

After a Thread /64 change, give the current peer addresses positionally
and both earlier addresses in role order with --paired-peers. Both logs
and captures are mandatory. The controller, port, fabric and endpoint
numbers must be unchanged. A new IPv6 address need not retain the old
interface identifier. Verify device identities independently.
"""
from argparse import RawDescriptionHelpFormatter
from hashlib import sha256
from ipaddress import IPv6Address
import json
import re

from matter_ports import PrivateParser, _udp, verify as verify_ports
from mdns_pcap import ipv6_vlan


ROLES = ("always_on", "sleepy")
ACTIONS = ("pair", "on", "off")
DIRECTIONS = ("outbound", "inbound")
FIELDS = {"transport", "role", "action", "subscribed", "before", "on", "fabric", "binding",
          "port", "endpoint", "started_ms", "completed_ms", *DIRECTIONS}


def require(condition):
    if not condition:
        raise ValueError("invalid or inconsistent command evidence")


def _unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def _header(data, direction):
    """Return encrypted status and optional PBKDF evidence from public headers only."""
    require(len(data) >= 8)
    flags, security = data[0], data[3]
    require(flags & ~0x05 == 0 and security & ~0x20 == 0)
    offset = 8 + 8 * flags.bit_count()  # optional source and destination node IDs

    def skip_extension(pos):
        require(pos + 2 <= len(data))
        return pos + 2 + int.from_bytes(data[pos:pos+2], "little")

    if security & 0x20:
        offset = skip_extension(offset)
    require(offset + 6 <= len(data))
    if data[1:3] != b"\0\0":
        # The ciphertext must cover at least the six-byte exchange header,
        # followed by the 16-byte MIC. Neither contents nor tag are verified.
        require(offset + 6 + 16 <= len(data))
        return True, None

    # Unsecured unicast carries exactly one node ID, the initiator's.
    require(flags in (1, 4))
    exchange_flags, opcode = data[offset:offset+2]
    require(exchange_flags & ~0x1f == 0)
    exchange = data[offset+2:offset+4]
    protocol = offset + 4
    end = protocol + (4 if exchange_flags & 0x10 else 2)  # optional vendor ID
    require(end <= len(data))
    secure_channel = not any(data[protocol:end])
    if exchange_flags & 2:
        end += 4  # acknowledged message counter
    if exchange_flags & 8:
        end = skip_extension(end)
    require(end <= len(data))
    if not secure_channel or opcode not in (0x20, 0x21):
        return False, None
    request = opcode == 0x20
    require(end < len(data) and request == (direction == "outbound") and
            request == bool(exchange_flags & 1) and request == (flags == 4))
    return False, (request, (data[8:16], exchange))


def _commands(text, endpoints, transport, prior=None):
    actions = ACTIONS if prior is None else ACTIONS[1:]
    return _validate_commands(text, endpoints, transport, dict.fromkeys(ROLES, actions), prior)


def handoff_commands(text, endpoints, watch, initial=None):
    """Toggle both lights on the survivor and return them to their watched states."""
    plans = {s["role"]: ("off", "on") if s["on"] else ("on", "off") for s in watch["states"]}
    rows = _validate_commands(text, endpoints, watch["transport"], plans, initial, watch)
    require({row["role"] for row in rows[:2]} == set(ROLES))
    return rows


def _validate_commands(text, endpoints, transport, plans, prior, watch=None):
    require(isinstance(text, str) and transport in ("node-udp6", "ipc"))
    lines = text.removesuffix("\n").split("\n")
    require(len(lines) == sum(map(len, plans.values())))
    try:
        rows = [json.loads(line, object_pairs_hook=_unique) for line in lines]
    except (ValueError, RecursionError):
        raise ValueError("invalid command JSON records") from None

    progress = dict.fromkeys(ROLES, 0)
    lights = {} if prior is None else {row["role"]: row["endpoint"] for row in prior}
    # Across separate captures only the whole direction digests survive.
    seen = {r[direction]["sha256"] for r in (prior or ()) for direction in DIRECTIONS}
    previous = 0 if prior is None else prior[-1]["completed_ms"]
    reference = rows[0] if prior is None else prior[0]
    if watch is not None:
        previous = watch["completed_ms"]
        lights = {s["role"]: s["endpoint"] for s in watch["states"]}
        reference = watch
    for row in rows:
        require(isinstance(row, dict) and row.get("role") in ROLES)
        role = row["role"]
        actions = plans[role]
        require(progress[role] < len(actions))
        action = actions[progress[role]]
        progress[role] += 1
        require(row.keys() == (FIELDS if action == "pair" else FIELDS | {"transitioned"}))
        require(row["action"] == action and row["transport"] == transport and row["subscribed"] is True)
        require(row["before"] is (action == "off") and row["on"] is (action == "on"))
        require(action == "pair" or row["transitioned"] is True)
        require(type(row["endpoint"]) is int and 1 <= row["endpoint"] <= 65534)
        require(lights.setdefault(role, row["endpoint"]) == row["endpoint"])
        require(isinstance(row["fabric"], str) and re.fullmatch("[0-9a-f]{16}", row["fabric"]))
        require(row["fabric"] == reference["fabric"])
        port = row["port"]
        require(type(port) is int and port == reference["port"] and 1024 <= port <= 65535 and port not in (5353, 5540))
        binding = sha256(b"".join(ip.packed for ip in endpoints) + port.to_bytes(2, "big")).hexdigest()
        require(row["binding"] == binding)
        start, end = row["started_ms"], row["completed_ms"]
        require(type(start) is int and type(end) is int and previous < start < end <= 2**53 - 1)
        require(end - start < 180_000)
        previous = end
        for direction in DIRECTIONS:
            item = row[direction]
            require(isinstance(item, dict) and item.keys() == {"count", "sha256"})
            require(type(item["count"]) is int and item["count"] > 0)
            require(isinstance(item["sha256"], str) and re.fullmatch("[0-9a-f]{64}", item["sha256"]))
            key = item["sha256"]
            require(key not in seen)
            seen.add(key)
    return rows


def verify(stream, controller, always_on, sleepy, macs, expect_path, records, *, expected_transport="node-udp6",
           retained_from=None, paired_capture=None, paired_path=None, paired_peers=None, grants=None,
           paired_grants=None, pair=None, child_observations=None, paired_child_observations=None):
    """Correlate the controller results and every matching datagram without disclosing identifiers."""
    endpoints = (controller, always_on, sleepy)
    require(all(isinstance(ip, IPv6Address) and ip.packed[0] == 0xfd for ip in endpoints))
    require(isinstance(macs, (tuple, list)) and isinstance(expect_path, (tuple, list)))
    require((paired_capture is None) == (paired_path is None))
    require(paired_grants is None or (paired_capture is not None and grants is not None))
    require(pair is None or grants is not None)
    require(child_observations is None or pair is not None)
    require(paired_child_observations is None or (child_observations is not None and paired_grants is not None))
    original = endpoints
    if paired_peers is not None:
        require(retained_from is not None and paired_capture is not None)
        require(isinstance(paired_peers, (list, tuple)) and len(paired_peers) == 2 and
                all(isinstance(ip, IPv6Address) and ip.packed[0] == 0xfd for ip in paired_peers))
        # verify_ports independently checks each pair shares one Thread
        # /64 distinct from the wired host and contains two valid peers.
        require(paired_peers[0].packed[:8] != always_on.packed[:8])
        original = (controller, *paired_peers)
    prior = None if retained_from is None else _commands(retained_from, original, expected_transport)
    rows = _commands(records, endpoints, expected_transport, prior)
    seen = set()
    if paired_capture is not None:
        require(prior is not None and isinstance(paired_path, (list, tuple)))
        _, paired_vlan = _match(paired_capture, original, macs, paired_path, prior, seen,
                                excluded=endpoints[1:] if paired_peers is not None else ())
    summary, vlan = _match(stream, endpoints, macs, expect_path, rows, seen, excluded=paired_peers or ())
    if paired_capture is not None and vlan != paired_vlan:
        raise ValueError("VLAN changed between commissioning and retained controls")
    if grants is not None:
        from matter_grants import review_interval
        try:
            closed = 0
            previous_capture = {}
            identities = {}
            if child_observations is not None:
                from matter_child import review as review_child
            if paired_grants is not None:
                summary["paired_grant_windows"], closed = review_interval(
                    paired_grants, original, prior, paired_path, pair=pair, previous_capture=previous_capture,
                    child_context=identities)
                if paired_child_observations is not None:
                    summary["paired_child"] = review_child(paired_child_observations, pair, previous_capture,
                                                           original, prior, identities)
            summary["grant_windows"], _ = review_interval(
                grants, endpoints, rows, expect_path, after_ns=closed, pair=pair,
                previous_capture=previous_capture, child_context=identities)
            if child_observations is not None:
                summary["child"] = review_child(child_observations, pair, previous_capture,
                                                endpoints, rows, identities)
            if pair is not None:
                summary["gateway_boards"] = pair.boards
                summary["fleet_report_sha256"] = pair.pin
        except (ValueError, RecursionError, KeyError, TypeError):
            raise ValueError("inconsistent gateway grant or child evidence") from None
    if paired_peers is not None:
        summary["thread_prefix_changed"] = True
    return dict(transport=expected_transport, retained_control=prior is not None,
                paired_capture_verified=paired_capture is not None, **summary)


def command_traffic(rows):
    """Check ordered exchanges and exact payloads within validated command windows."""
    counts = [dict.fromkeys(DIRECTIONS, 0) for _ in rows]
    digests = [{direction: sha256() for direction in DIRECTIONS} for _ in rows]
    requests = [set() for _ in rows]
    setup_owner = {}
    paired, sent, ordered = set(), set(), set()
    index = 0

    def observe(stamp, peer, direction, data, pairing, fresh):
        nonlocal index
        # The pcap is ordered. Both boundary milliseconds belong to the
        # command, so even a packet in the last nanosecond must be counted.
        ms = stamp // 1_000_000
        while index < len(rows) and ms > rows[index]["completed_ms"]:
            index += 1
        if index == len(rows) or ms < rows[index]["started_ms"] or peer != rows[index]["role"] or not data:
            raise ValueError("unexpected datagram outside the command or for the wrong peer")
        if fresh and (rows[index]["action"] != "pair" or index in paired):
            if direction == "outbound":
                sent.add(index)
            elif index in sent:
                ordered.add(index)
        if pairing is not None:
            require(rows[index]["action"] == "pair")
            # Retries can repeat either half of this public exchange.
            # Reframing it for a different light cannot establish setup.
            require(setup_owner.setdefault(sha256(data).digest(), index) == index)
            request, key = pairing
            if request:
                requests[index].add(key)
            else:
                require(key in requests[index])
                paired.add(index)
        counts[index][direction] += 1
        digests[index][direction].update(len(data).to_bytes(2, "big"))
        digests[index][direction].update(data)

    def finish():
        commands = []
        for i, (row, count, digest) in enumerate(zip(rows, counts, digests)):
            require(i in ordered and (row["action"] != "pair" or i in paired))
            for direction in DIRECTIONS:
                if count[direction] != row[direction]["count"] or digest[direction].hexdigest() != row[direction]["sha256"]:
                    raise ValueError("command datagram count or digest mismatch")
            commands.append(dict(role=row["role"], action=row["action"],
                                 duration_ms=row["completed_ms"] - row["started_ms"], **count))
        return commands

    return observe, finish


def _match(stream, endpoints, macs, expect_path, rows, encrypted_seen, *, excluded=()):
    add, finish = command_traffic(rows)
    other = {ip.packed: role for ip, role in zip(excluded, ROLES)}
    vlan = None

    def check_frame(stamp, frame, observed):
        nonlocal vlan
        if observed is not None:
            # verify_ports enforces one stack within this capture.
            if vlan is None:
                vlan = ipv6_vlan(frame)
            return
        # An old-address attempt must not silently disappear from the
        # command transcript just because the other /64 also worked.
        if other:
            require(_udp(frame, endpoints[0].packed, other) is None)

    def observe(stamp, peer, direction, gateway, data):
        encrypted, pairing = _header(data, direction)
        fingerprint = sha256(data).digest()
        fresh = encrypted and fingerprint not in encrypted_seen
        if fresh:
            encrypted_seen.add(fingerprint)
        add(stamp, peer, direction, data, pairing, fresh)

    summary = verify_ports(stream, *endpoints, macs=macs, expect_path=expect_path, observe=observe,
                           observe_frame=check_frame)
    require(summary["controller_port"] == rows[0]["port"])
    return dict(commands=finish(), **summary), vlan


def main():
    parser = PrivateParser(description=__doc__, allow_abbrev=False, formatter_class=RawDescriptionHelpFormatter)
    parser.add_argument("capture")
    for role in ("controller", *ROLES):
        parser.add_argument(role, type=IPv6Address)
    parser.add_argument("--macs", nargs=3, required=True, metavar=("CONTROLLER_MAC", "A_MAC", "B_MAC"))
    parser.add_argument("--expect-path", nargs=2, choices=("a", "b"), required=True, metavar=("OUTBOUND", "INBOUND"))
    parser.add_argument("--commands", required=True, metavar="LOG")
    parser.add_argument("--grants", nargs="+", metavar="WINDOW", help="ordered gateway logs for current capture")
    parser.add_argument("--paired-grants", nargs="+", metavar="WINDOW",
                        help="earlier commissioning windows, requires --paired-capture and --grants")
    parser.add_argument("--retained-from", metavar="PAIRED_LOG", help="earlier six-command pairing JSONL")
    parser.add_argument("--paired-capture", metavar="PCAP", help="earlier commissioning and control tap")
    parser.add_argument("--paired-path", nargs=2, choices=("a", "b"), metavar=("OUTBOUND", "INBOUND"))
    parser.add_argument("--paired-peers", nargs=2, type=IPv6Address, metavar=("OLD_ALWAYS_ON", "OLD_SLEEPY"),
                        help="earlier Thread addresses after a /64 change (requires both captures)")
    parser.add_argument("--child-observations", nargs=2, metavar=("BEFORE", "AFTER"))
    parser.add_argument("--paired-child-observations", nargs=2, metavar=("BEFORE", "AFTER"))
    parser.add_argument("--build-root")
    parser.add_argument("--report-sha256")
    parser.add_argument("--gateways", nargs=2, metavar=("BOARD_A", "BOARD_B"))
    args = vars(parser.parse_args())
    selection = [args.pop(key) for key in ("build_root", "report_sha256", "gateways")]
    if any(value is not None for value in selection):
        if not all(selection) or not args["grants"]:
            parser.error("supply --build-root, --report-sha256 and --gateways with --grants")
        from matter_grants import GatewayPair
        try:
            args["pair"] = GatewayPair(*selection)
        except (OSError, ValueError, KeyError, TypeError):
            parser.error("invalid fleet or gateway selection")
    if args["child_observations"] and "pair" not in args:
        parser.error("use --child-observations with a pinned gateway pair and grant windows")
    if args["paired_child_observations"] and not (args["paired_grants"] and args["child_observations"]):
        parser.error("use --paired-child-observations with --paired-grants and --child-observations")
    earlier = args.pop("paired_capture")
    if (earlier is None) != (args["paired_path"] is None) or (earlier and not args["retained_from"]):
        parser.error("use --paired-capture and --paired-path together with --retained-from")
    if args["paired_peers"] is not None and earlier is None:
        parser.error("supply paired capture for a Thread prefix change")
    if args["paired_grants"] is not None and (earlier is None or args["grants"] is None):
        parser.error("use --paired-grants with --paired-capture and --grants")
    try:
        if args["retained_from"] is not None:
            with open(args["retained_from"], encoding="utf-8") as prior:
                args["retained_from"] = prior.read()
        with open(args.pop("commands"), encoding="utf-8") as log, open(args.pop("capture"), "rb") as stream:
            if earlier is None:
                result = verify(stream, records=log.read(), **args)
            else:
                with open(earlier, "rb") as paired:
                    result = verify(stream, records=log.read(), paired_capture=paired, **args)
    except (OSError, UnicodeError):
        parser.exit(2, "Cannot read capture or command log\n")
    except ValueError as error:
        parser.exit(2, f"Command check failed: {error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
