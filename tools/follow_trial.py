"""Correlate survivor SRP follow status with an isolated OMR-change mDNS capture.

See docs/follow-trial.md for the six-field status JSONL format. Times are
Unix nanoseconds on the tap clock. This checks observations, not causality,
uninterrupted availability or the firmware's internal poll cadence.
"""
from ipaddress import IPv6Address
import json
import re

from discovery_gap import report
from discovery_trial import GROUP, SECOND
from matter_ports import PrivateParser, _mac
from mdns_pcap import _frames, ipv6_vlan
from mdns_wire import require

MS = 10**6
UINT = r"(0|[1-9][0-9]{0,9})"


def numbers(row, fields):
    match = re.fullmatch(" ".join(key + "=" + UINT for key in fields.split()), row)
    require(match, "invalid status fields")
    values = tuple(map(int, match.groups()))
    require(max(values) < 2**32, "invalid counter")
    return values


def status(text):
    """Decode the complete six rows of an armed lab srp status reply."""
    require(isinstance(text, str), "missing reply")
    rows = text.splitlines()
    require(len(rows) == 6, "incomplete or disarmed follow status")
    match = re.fullmatch(r"srp state=(disabled|stopped|running) owned=([01]) port=" + UINT +
                         r" mode=unicast hosts=([01]) services=([01])", rows[0])
    require(match, "unexpected SRP state")
    state, owned, port, hosts, services = match.groups()
    port = int(port)
    dns = numbers(rows[1], "dnssd_success dnssd_srp dnssd_name_error dnssd_failure")
    require(rows[2].startswith("mdns ") and rows[3].startswith("mdns_lwip "), "missing mDNS rows")
    mdns = numbers(rows[2][5:], "enabled owned bound listening tx_multicast tx_unicast tx_dropped rx rx_dropped open_failed")
    backend = numbers(rows[3][10:], "bound open socket opened open_failed tx tx_dropped rx rx_dropped stale "
                      "stops released")
    lwip, released = backend[:-1], backend[-1]
    required, = numbers(rows[4], "mdns_required")
    follow, pending = numbers(rows[5], "mdns_follow pending")
    require(follow == 1 and pending in (0, 1), "expected armed follow")
    active = 1 - pending
    require(released <= pending, "unexpected socket release")
    require(int(owned) == required == active and (state == "disabled") == bool(pending)
            and mdns[:4] == (active, active, 1, active) and lwip[:2] == (1, active)
            and lwip[2] <= active, "unexpected ownership or socket")
    # The pinned OT unicast server exposes port zero until running.
    require((53535 <= port <= 53554 if state == "running" else port == 0)
            and hosts == services and (not port or active) and (port or hosts == "0"),
            "inconsistent server or registration")
    return dict(pending=pending, released=released, port=port, live=int(hosts), socket=lwip[2], opened=lwip[3],
                counters=dns + mdns[4:] + lwip[3:], faults=(mdns[-1], lwip[4], lwip[-1]),
                tx=(mdns[4], lwip[5]))


def verify(stream, lines, fault_ns, old_router, new_router, instance, host, txt, peer, new_peer, *,
           port=5540, through_final_poll=False):
    gap = report(stream, fault_ns, old_router, new_router, instance, host, txt, peer, port=port, new_peer=new_peer,
                 track_interruption=through_final_poll)
    complete = gap["first_complete_replacement_ns"]
    require(complete is not None, "missing complete replacement")
    first_packet = fault_ns + min(r["first_replacement_ns"] for r in gap["records"].values())
    # discovery_gap has checked a single VLAN and stable source MACs.
    survivor = IPv6Address(new_router)
    stream.seek(0)
    mac = None
    for _, frame in _frames(stream):
        tags = ipv6_vlan(frame)
        if tags is not None:
            ip = frame[14 + 4 * len(tags):]
            if ip[8:40] == survivor.packed + GROUP.packed:
                mac = frame[6:12]
                break

    previous = initial = None
    pending = []
    restarted = []
    count = 0
    for line in lines:
        row = json.loads(line)
        require(isinstance(row, list) and len(row) == 6, "invalid status record")
        start, end, source, ethernet, command, body = row
        require(type(start) is type(end) is int and 0 < start < end <= start + SECOND
                and isinstance(source, str) and IPv6Address(source) == survivor and _mac(ethernet) == mac
                and command == "lab srp status", "unexpected poll identity, command or duration")
        current = status(body)
        current.update(start=start, end=end)
        if not current["port"] or not current["socket"]:
            require(start < first_packet, "publication before server and socket became usable")
        if previous is None:
            require(end < fault_ns and current["opened"] > 0, "missing pre-fault socket")
            initial = current
        else:
            require(previous["end"] < start <= previous["start"] + SECOND, "overlap or gap in status polls")
            require(all(a <= b for a, b in zip(previous["counters"], current["counters"]))
                    and current["faults"] == initial["faults"], "counter reset, failed open or forced stop")
        opened = current["opened"] - initial["opened"]
        if current["pending"]:
            require(previous and not restarted and not opened and end > fault_ns, "unexpected pending interval")
            require(previous["released"] <= current["released"], "socket release reversed while pending")
            if not pending:
                last_armed = previous
            pending.append(current)
        elif not pending:
            require(not opened and current["socket"] and current["port"] == initial["port"]
                    and current["port"] and not current["live"], "expected empty armed survivor")
        else:
            require(pending[-1]["released"], "missing completed socket release before rearm")
            # mDNS may be opening while the SRP server is still stopped.
            # SelectPort increments once per fresh enable, wrapping at 53554.
            expected = 53535 if initial["port"] == 53554 else initial["port"] + 1
            require(opened == current["socket"] and current["port"] in (0, expected)
                    and previous["port"] <= current["port"] and previous["live"] <= current["live"],
                    "unexpected rearm, port or registration change")
            # Rearm requested the socket by the first reply's end. A
            # later negative sample proves it was still closed at least
            # until that command began. A late positive sample alone
            # cannot tell us when the socket became usable.
            if restarted and not current["socket"]:
                require(start - restarted[0]["end"] < 3 * SECOND, "socket setup exceeded deadline")
            restarted.append(current)
        previous = current
        count += 1
    require(restarted and previous["live"] and previous["socket"] and previous["start"] > fault_ns + complete
            and all(a < b for a, b in zip(pending[-1]["tx"], previous["tx"])),
            "missing final registration or multicast transmit progress")

    # Commands bracket the sample instant. The 3000 ms delay plus a final
    # worker interval of at most 1000 ms uses integer milliseconds.
    earliest = max(last_armed["start"], fault_ns)
    latest = pending[0]["end"]
    lower = pending[-1]["start"] - latest
    upper = min(restarted[0]["end"], first_packet) - earliest
    require(first_packet > pending[-1]["start"] and lower < 4 * SECOND and upper > 2999 * MS,
            "inconsistent follow timing")
    if through_final_poll:
        require(fault_ns + gap["capture_end_ns"] >= previous["end"], "tap ends before final poll completion")
        interruption = gap["first_replacement_interruption_ns"]
        require(interruption is None or interruption > previous["end"] - fault_ns,
                "replacement withdrawn or expired through final poll")
        gap["live_through_final_poll_ns"] = previous["end"] - fault_ns
    return dict(scope="sampled survivor status and multicast replacement only", polls=count,
                pending_polls=len(pending), pending_start_bounds_ns=[earliest-fault_ns, latest-fault_ns],
                restart_bounds_ns=[pending[-1]["start"]-fault_ns, restarted[0]["end"]-fault_ns],
                socket_opens=previous["opened"]-initial["opened"], discovery=gap)


def main():
    parser = PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("capture")
    parser.add_argument("status")
    parser.add_argument("fault_ns", type=int)
    for field in ("old_router", "new_router", "instance", "host", "txt", "peer", "new_peer"):
        parser.add_argument(field)
    parser.add_argument("--port", type=int, default=5540)
    parser.add_argument("--through-final-poll", action="store_true",
                        help="require uninterrupted replacement TTL coverage through the last status reply")
    args = vars(parser.parse_args())
    try:
        with open(args.pop("capture"), "rb") as stream, open(args.pop("status"), encoding="utf-8") as lines:
            result = verify(stream, lines, **args)
    except (ValueError, OSError, RecursionError):
        parser.exit(2, "Cannot verify follow status and capture evidence\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
