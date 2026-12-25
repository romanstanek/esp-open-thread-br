"""Replay a guarded leader cut and a subsequent cold return on two synchronized Ethernet captures.

Keep host, A (returning) and B (survivor) identities in that order for both
captures. Preserve independent power, console ownership and tap drop records.
No hardware access. The interval between captures is unobserved.
"""
from ipaddress import IPv6Address
import json
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfoNotFoundError

from handoff_peers import BOARDS
from handoff_wire import analyze
from matter_ports import PrivateParser, _mac
from mdns_pcap import _frames, ipv6_vlan
from mdns_wire import require
from power_cut import verify as verify_cut
from return_routes import verify_routes

SECOND = 10**9


class CaptureBounds(NamedTuple):
    start: int
    end: int
    vlan: tuple
    first_echo: int
    first_tx: int | None


def bounds(stream, host, peer, *, source=None):
    """Get the complete capture bounds and the already verified echo VLAN."""
    stream.seek(0)
    start = end = first = tags = first_tx = None
    for stamp, frame in _frames(stream):
        if start is None:
            start = stamp
        end = stamp
        # Include link-layer traffic before any IP routing is ready.
        if first_tx is None and source is not None and frame[6:12] == source:
            first_tx = stamp
        if tags is None:
            stack = ipv6_vlan(frame)
            if stack is not None:
                offset = 14 + 4 * len(stack)
                if frame[offset+8:offset+40] == host.packed + peer.packed:
                    tags, first = stack, stamp
    require(tags is not None, "missing echo VLAN")
    return CaptureBounds(start, end, tuple(tags), first, first_tx)


def recovery(traffic, origin, return_ns, positive, console, require_round_trip):
    """Check availability independently of selection of the returning router."""
    probes = traffic["probes"]
    baseline = []
    receipts = []
    tail = None
    first_a = first_request = None
    labels = {"old": "returning", "new": "survivor"}
    early = dict(requests=[], replies=[])
    for p in probes:
        sent = origin + p["sent_ns"]
        received = None if p["reply"] is None else sent + p["rtt_ns"]
        require(sent != return_ns and received != return_ns, "ambiguous return edge")
        if sent < return_ns:
            require(received is not None and received < return_ns and p["request"] == p["reply"] == "new",
                    "missing survivor-only baseline")
            baseline.append(sent)
        if received is not None:
            receipts.append(received)
        if sent <= positive or received is None:
            tail = None
        elif tail is None:
            tail = sent
        # Receipt can follow the advertisement even for a request that
        # preceded it. Report each direction by its own tap timestamp.
        if p["request"] == "old" and sent <= positive:
            early["requests"].append(p["seq"])
        if p["reply"] == "old" and received <= positive:
            early["replies"].append(p["seq"])
        if sent > positive and p["request"] == "old":
            if first_request is None:
                first_request = dict(seq=p["seq"], after_positive_ns=sent - positive,
                                     reply=labels.get(p["reply"]), rtt_ns=p["rtt_ns"])
            if p["reply"] == "old" and first_a is None:
                first_a = sent - return_ns
    require(baseline and baseline[-1] - origin >= 30 * SECOND, "need 30 s baseline before return")
    require(tail is not None and sent - tail >= 60 * SECOND, "need 60 s recovered after advertisement")
    require(not require_round_trip or first_a is not None, "no complete round trip via returning gateway")

    # The returning board's counters start at boot, the survivor's at its
    # opening poll. Admission precedes output, including for a lost probe.
    a, b = console["returned_forwarding"], console["forwarding"]
    for path, counters, ip in (("old", a, console["returned_ip"]), ("new", b, console["survivor_ip"])):
        requests = sum(p["request"] == path for p in probes)
        answered = sum(p["request"] == path and p["reply"] is not None for p in probes)
        replies = sum(p["reply"] == path for p in probes)
        require(answered <= counters["requests"] <= requests and replies <= counters["replies"],
                "gateway counters contradict return tap")
        require(answered <= ip["ip_tx_ok"] + ip["ip_tx_err"] and replies <= ip["ip_rx_ok"],
                "insufficient return Thread traffic")
    require(a["replies"] + b["replies"] <= a["requests"] + b["requests"],
            "excess isolated replies")
    receipts.sort()
    paths = {"->".join(labels[name] for name in key.split("->")): n for key, n in traffic["paths"].items()}
    return dict(requests=len(probes), replies=len(receipts), paths=paths,
                missing=[p["seq"] for p in probes if p["reply"] is None],
                baseline_span_ns=baseline[-1] - origin, final_success_span_ns=sent-tail,
                max_reply_gap_ns=max(y-x for x, y in zip(receipts, receipts[1:])),
                returning_before_or_at_first_positive=early,
                first_returning_request_after_positive=first_request,
                first_returning_round_trip_sent_after_power_ns=first_a,
                host_comparison=traffic["host_comparison"])


def verify(cut_capture, capture, host, peer, macs, boards, routers, size, cut_count, count,
           cut_ns, return_ns, cut_ping, ping, cut_polls, polls, *, build_root=None, btmf=False,
           zone="UTC", require_round_trip=False, report_sha256=None, discovery_edit=None):
    from return_routers import review
    require(type(return_ns) is int and type(cut_ns) is int and 0 < cut_ns < return_ns,
            "invalid power edge order")
    require(isinstance(ping, str) and isinstance(cut_ping, str), "both host logs required")
    root = build_root or Path(__file__).resolve().parents[1]
    cut_polls = list(cut_polls)
    cut_capture.seek(0)
    cut = verify_cut(cut_capture, host, peer, macs, cut_count, size, cut_ns, ping=cut_ping, zone=zone,
                     routers=routers, polls=cut_polls, boards=boards, build_root=root, btmf=btmf,
                     report_sha256=report_sha256)
    if report_sha256 is not None:
        cut_polls = cut_polls[2:]  # The opening status and profile check were verified by verify_cut.
    original = bounds(cut_capture, host, peer)
    capture.seek(0)
    traffic = analyze(capture, host, peer, macs, count, size, ping=ping, zone=zone)
    current = bounds(capture, host, peer, source=_mac(macs[1]))
    first = current.first_echo
    require(original.end < current.start and original.vlan == current.vlan, "overlapping captures or changed VLAN")
    capture.seek(0)
    positive, routes = verify_routes(capture, host, peer, macs, routers, return_ns)
    require(current.first_tx is not None, "missing returning gateway traffic")
    opened, closed, console = review(polls, boards, root, btmf, host, peer, return_ns, cut_polls,
                                     first_positive_ns=positive, first_tx_ns=current.first_tx)
    last = first + max(p["sent_ns"] + (p["rtt_ns"] or 0) for p in traffic["probes"])
    require(opened < first and last < closed, "console does not bracket return probes")
    outcome = recovery(traffic, first, return_ns, positive, console, require_round_trip or discovery_edit is not None)
    outcome["first_transmission_after_power_ns"] = current.first_tx - return_ns
    result = dict(cut=cut, capture_gap_ns=current.start-original.end, power_off_ns=return_ns-cut_ns,
                  recovery=outcome, route_coverage=routes, console=console)
    if discovery_edit is not None:
        from power_discovery import correlate
        require(btmf and report_sha256 is not None, "discovery replay requires a pinned candidate")
        result["discovery"] = correlate(cut_capture, result, host, peer, macs, routers,
                                        cut_ns, return_ns, cut_polls, boards[1], *discovery_edit)
    return result


def main():
    parser = PrivateParser(description=__doc__, allow_abbrev=False)
    for name in ("cut_capture", "capture"):
        parser.add_argument(name, type=Path)
    for name in ("host", "peer"):
        parser.add_argument(name, type=IPv6Address)
    parser.add_argument("--macs", nargs=3, required=True, metavar=("HOST", "A", "B"))
    parser.add_argument("--routers", nargs=2, type=IPv6Address, required=True)
    parser.add_argument("--boards", nargs=2, choices=tuple(BOARDS.values()), required=True)
    parser.add_argument("--size", type=int, choices=(8, 1232), required=True)
    for name in ("cut-ns", "return-ns", "cut-count", "count"):
        parser.add_argument("--" + name, type=int, required=True)
    for name in ("cut-ping", "ping", "cut-polls", "polls"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--zone", default="UTC")
    parser.add_argument("--build-root", type=Path)
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--report-sha256", help="pin candidate and require the pre-cut boot check")
    parser.add_argument("--require-round-trip", action="store_true",
                        help="require a request and its reply to traverse A")
    parser.add_argument("--discovery-edit", nargs=6,
                        metavar=("ECHO_LOG", "INSTANCE", "HOSTNAME", "OLD_PORT", "OLD_TXT", "NEW_TXT"),
                        help="require staggered SRV/TXT edits, a survivor UDP 5540 echo and a returning round trip")
    args = vars(parser.parse_args())
    try:
        if args["discovery_edit"] is not None:
            log, instance, hostname, port, old, new = args["discovery_edit"]
            args["discovery_edit"] = (Path(log).read_text(), instance, hostname, int(port), old, new)
        for name in ("cut_ping", "ping", "cut_polls", "polls"):
            data = args[name].read_text()
            args[name] = data.splitlines() if name.endswith("polls") else data
        with args.pop("cut_capture").open("rb") as cut, args.pop("capture").open("rb") as wire:
            report = verify(cut, wire, **args)
    except (ValueError, OSError, RecursionError, ZoneInfoNotFoundError, OverflowError, KeyError, TypeError):
        parser.exit(2, "Cannot verify paired power-cut and return evidence\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
