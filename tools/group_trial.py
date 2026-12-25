#!/usr/bin/env python3
"""Send one isolated Ethernet multicast trial or replay its saved observations."""
import argparse
from contextlib import ExitStack
from ipaddress import AddressValueError, IPv6Address
import json
from pathlib import Path
import re
import secrets
import socket
import time

from group_receipts import verify_receipts
from group_wire import wire_window

PORT = 49170
SOURCE = 49172


def probes(host, other, group, run):
    host, other, group = map(IPv6Address, (host, other, group))
    if any(a.scope_id or a.packed[0] != 0xfd for a in (host, other)):
        raise ValueError("use unscoped lab ULA sources")
    if host == other or host.packed[:8] != other.packed[:8] or any(a.packed[8:] == bytes(8) for a in (host, other)):
        raise ValueError("need two distinct sources on the same wired /64")
    if (group.scope_id or group.packed[:5] != bytes.fromhex("ff350040fd") or
            group.packed[-4:] == bytes(4) or not re.fullmatch("[0-9a-f]{16}", run)):
        raise ValueError("expected prefix-based ff35 ULA /64 group, nonzero group ID and run identifier")
    local = IPv6Address(bytes.fromhex("ff12") + bytes(10) + group.packed[-4:])
    cases = [(host, group, PORT, 8), (other, group, PORT, 8), (host, group, PORT + 1, 8),
             (host, group, PORT, 1), (host, local, PORT, 8), (host, group, PORT, 8)]
    return [(src, dst, SOURCE, port, ttl, f"OBR1-{run}-{i}".encode())
            for i, (src, dst, port, ttl) in enumerate(cases)]


def send(interface, packets):
    index = socket.if_nametoindex(interface)
    with ExitStack() as stack:
        sockets = {}
        # Bind both addresses before transmitting. Never choose a source automatically.
        for src, _, sport, *_ in packets:
            if src not in sockets:
                sock = stack.enter_context(socket.socket(socket.AF_INET6, socket.SOCK_DGRAM))
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, index)
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_LOOP, 0)
                sock.bind((str(src), sport))
                sockets[src] = sock
        for i, (src, dst, _, port, hops, payload) in enumerate(packets):
            if i:
                time.sleep(2)
            sock = sockets[src]
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, hops)
            if sock.sendto(payload, (str(dst), port, 0, index)) != len(payload):
                raise ValueError("incomplete UDP send")


def check_router(lines, group, *, identify=False):
    pattern = (rf"group active=1 joined=1 port={PORT} "
               r"queued=([0-9]{1,10}) sent=([0-9]{1,10}) dropped=([0-9]{1,10}) "
               r"ethernet=([0-9]{1,10}) errors=([0-9]{1,10}) rejected=([0-9]{1,10}) pending=0")
    rows = []
    transport = []
    # Keep the listener evidence adjacent to each group snapshot. The
    # router counters alone carry neither the group address nor the role.
    rows_in = [line.strip() for line in lines if line.strip() not in ("", "open-br>")]
    if rows_in and rows_in[0] in ("ot extaddr", "open-br> ot extaddr"):
        identify = True
    records = iter(rows_in)

    def expect(regex):
        if not re.fullmatch(regex, next(records, "")):
            raise ValueError("missing router command or unexpected role or transport")

    def identity():
        expect(r"(?:open-br> )?ot extaddr")
        value = next(records, "")
        if not re.fullmatch("[0-9a-f]{16}", value):
            raise ValueError("missing primary identity")
        expect("Done")
        return value

    primary = identity() if identify else None
    for _ in range(2):
        expect(r"(?:open-br> )?lab btmf status")
        counters = re.fullmatch(r"btmf requested=1 prepared=1 owned=1 subscribed=1 "
                                r"tx=([0-9]{1,10}) rx=([0-9]{1,10}) drops=([0-9]{1,10})", next(records, ""))
        if not counters or any(int(n) > 0xffffffff for n in counters.groups()):
            raise ValueError("invalid Backbone TMF status")
        transport.append(tuple(map(int, counters.groups())))
        expect(r"(?:open-br> )?ot bbr state")
        expect("Primary")
        expect("Done")
        expect(r"(?:open-br> )?ot bbr mgmt mlr listener")
        seen = set()
        for line in records:
            if line == "Done":
                break
            entry = re.fullmatch(r"([A-Fa-f0-9:]+) ([1-9][0-9]{0,9})", line)
            if not entry or int(entry[2]) > 0xffffffff:
                raise ValueError("invalid listener entry or expired registration")
            address = IPv6Address(entry[1])
            if not address.is_multicast or address in seen:
                raise ValueError("ambiguous listener table")
            seen.add(address)
        if group not in seen:
            raise ValueError("trial group is missing from listener table")
        expect(r"(?:open-br> )?lab group status")
        line = next(records, "")
        match = re.fullmatch(pattern, line.strip(), re.ASCII)
        if not match or any(int(n) > 0xffffffff for n in match.groups()):
            raise ValueError("invalid or inactive router grant")
        rows.append(tuple(map(int, match.groups())))
    if identify and identity() != primary:
        raise ValueError("primary changed during trial")
    if any(a > b for a, b in zip(*transport)) or transport[0][2] != transport[1][2]:
        raise ValueError("Backbone TMF counter reset or new drop")
    if next(records, None) is not None or tuple(b - a for a, b in zip(*rows)) != (2, 2, 0, 0, 0, 3):
        raise ValueError("expected two forwarded packets and three same-group rejections")
    return primary


def data_polls(counters):
    values = [int(m[1]) for line in counters if (m := re.fullmatch(r"TxDataPoll: ([0-9]{1,10})", line))]
    if len(values) != 1 or values[0] > 0xffffffff:
        raise ValueError("missing or invalid data poll counter")
    return values[0]


def check_receiver(lines, name, group, allowed, *, require_drain=False, poll_bounds=None):
    """Check each socket and membership on both sides of the delivery window."""
    identity = verify_receipts(lines, [] if name == "control" else allowed)
    commands = ["state", "mode", "ipmaddr", "netstat", "counters mac"]
    drain = name == "sleepy" and require_drain
    expected = commands + ["extaddr"] + (["counters mac"] * 2 if drain else []) + ["extaddr"] + commands
    blocks = []
    current = None
    for line in lines:
        line = line.strip()
        if current is not None:
            if "OBR1-" in line:
                raise ValueError("receipt inside a receiver snapshot")
            if line == "Done":
                blocks.append(current)
                current = None
            else:
                current.append(line)
        elif len(blocks) < len(expected) and re.fullmatch(
                rf"(?:open-br> |> )?(?:ot )?{expected[len(blocks)]}", line):
            current = []
        elif line not in ("", ">", "open-br>") and not (len(blocks) == 6 and "OBR1-" in line):
            raise ValueError("unexpected receiver output outside commands")
    if len(blocks) != len(expected):
        raise ValueError("incomplete receiver snapshots")
    polls = []
    for state, mode, memberships, sockets, counters in (blocks[:5], blocks[-5:]):
        if name == "sleepy":
            if state != ["child"] or mode != ["-"]:
                raise ValueError("expected sleepy child")
        elif state not in (["child"], ["router"], ["leader"]) or mode not in (["r"], ["rn"], ["rd"], ["rdn"]):
            raise ValueError("expected attached always-on receiver")
        addresses = [IPv6Address(a) for a in memberships]
        if (not addresses or not all(a.is_multicast and not a.scope_id for a in addresses)
                or addresses.count(group) != int(name != "control")):
            raise ValueError("unexpected receiver multicast membership")
        bound = [m for line in sockets if (m := re.fullmatch(
            rf"\|\s*\[([a-fA-F0-9:]+)\]:{PORT}\s*\|\s*\[([:0]+)\]:0\s*\|", line))]
        if len(bound) != 1 or IPv6Address(bound[0][1]) != group or not IPv6Address(bound[0][2]).is_unspecified:
            raise ValueError("expected one unconnected UDP socket bound to the trial group")
        polls.append(data_polls(counters))
    if drain:
        # Both receipts precede these commands, still inside the identity bracket.
        start, end = map(data_polls, blocks[6:8])
        if not polls[0] <= start <= end - 4 or end > polls[1]:
            raise ValueError("need four sleepy polls after the last receipt")
    if polls[1] - polls[0] < (4 if name == "sleepy" else 0):
        raise ValueError("discontinuous counter or insufficient sleepy polls")
    if poll_bounds is not None:
        poll_bounds[name] = tuple(polls)
    return identity


def replay(directory, packets, *, paired=False, require_drain=False, poll_bounds=None):
    with (directory / "wired.pcap").open("rb") as stream:
        _, sender, first, last = wire_window(stream, packets)
    with (directory / "router.log").open() as stream:
        primary = check_router(stream, packets[0][1], identify=paired)
    allowed = [(src, sport, data) for src, _, sport, _, _, data in (packets[0], packets[-1])]
    devices = []
    for name in ("awake", "sleepy", "control"):
        with (directory / f"{name}.log").open() as stream:
            devices.append(check_receiver(stream.readlines(), name, packets[0][1], allowed,
                                          require_drain=require_drain, poll_bounds=poll_bounds))
    if len(set(devices)) != 3 or primary in devices:
        raise ValueError("expected three distinct Thread receivers")
    result = dict(wired_packets=6, router_sent=2, router_rejected=3, awake=2, sleepy=2, control=0)
    if require_drain:
        result["sleepy_drain_verified"] = True
    if paired:
        return result, sender, first, last, devices, primary
    return result


def manifest(directory):
    def unique(items):
        if len(items) != len(dict(items)):
            raise ValueError("duplicate run parameter")
        return dict(items)
    params = json.loads((directory / "trial.json").read_text(), object_pairs_hook=unique)
    if (not isinstance(params, dict) or set(params) != {"host", "other", "group", "run"} or
            not all(isinstance(s, str) for s in params.values())):
        raise ValueError("invalid run parameters")
    return probes(**params)


def compare(before, after, *, require_drain=False):
    a, b = manifest(before), manifest(after)
    if a[0][-1] == b[0][-1] or any(x[:-1] != y[:-1] for x, y in zip(a, b)):
        raise ValueError("expected fresh markers on identical trial paths")
    prior, current = {}, {}
    left, source, _, last, devices, primary = replay(
        before, a, paired=True, require_drain=require_drain, poll_bounds=prior)
    right, second, first, _, peers, survivor = replay(
        after, b, paired=True, require_drain=require_drain, poll_bounds=current)
    if source != second or first <= last or devices != peers or primary == survivor:
        raise ValueError("inconsistent trial order, sender, receivers or primary change")
    if any(current[name][0] < prior[name][1] for name in prior):
        raise ValueError("receiver data poll counter decreased across handoff")
    return dict(before=left, after=right, primary_changed=True, marker_gap_ns=first - last)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("send", "check"):
        sub = modes.add_parser(mode, allow_abbrev=False)
        sub.add_argument("directory", type=Path)
        if mode == "send":
            for name in ("interface", "host", "other", "group"):
                sub.add_argument("--" + name, required=True)
        else:
            sub.add_argument("--after", type=Path, help="second trial with a different primary")
            sub.add_argument("--require-drain", action="store_true",
                             help="verify four sleepy polls after both receipts in each trial")
    args = parser.parse_args()
    path = args.directory / "trial.json"
    try:
        if args.mode == "send":
            params = dict(host=args.host, other=args.other, group=args.group, run=secrets.token_hex(8))
            packets = probes(**params)
            with path.open("x") as out:
                json.dump(params, out)
            send(args.interface, packets)
            print("Six datagrams submitted. Check captures after draining the receivers.")
        else:
            result = (compare(args.directory, args.after, require_drain=args.require_drain) if args.after is not None
                      else replay(args.directory, manifest(args.directory), require_drain=args.require_drain))
            print(json.dumps(result, sort_keys=True))
    except (OSError, UnicodeError, json.JSONDecodeError, AddressValueError):
        parser.error("check trial paths, interface, assigned addresses and input formats")
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
