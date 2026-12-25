"""Replay one Ethernet unplug and reconnect from synchronized private records.

Use one uninterrupted 1 Hz ping6 --apple-time train and a full Ethernet tap.
Supply Unix nanoseconds for both independently measured carrier edges and
an upper bound on their uncertainty relative to the tap. MAC order is host,
disconnected gateway, survivor. Router order is disconnected, survivor.
Use --polls with both boards and the selected fleet to verify console
continuity. Omitting these options checks wire evidence alone.
Use --require-return-trace to require the survivor's active echo trace.
This is separate from --require-return, which checks the reconnected path.
"""
from ipaddress import IPv6Address
import json
from pathlib import Path

from cable_routes import verify_routes
from handoff_wire import analyze, subsecond
from matter_ports import PrivateParser
from mdns_wire import require


def delivery(probes, down, up, fresh, uncertainty):
    """Use offsets from the first request. Keep receipt order separate from send order."""
    receipts, survivor, returned = [], [], []
    baseline, timely = [], 0
    final, latest = [], -1
    phases = {key: dict(requests=0, missing=[], late=[], host_late=[], tap_late=[], crossing=[])
              for key in ("baseline", "disconnected", "reconnected")}
    for probe in probes:
        seq, sent, rtt = probe["seq"], probe["sent_ns"], probe["rtt_ns"]
        arrival = None if rtt is None else sent + rtt
        on_time = subsecond(probe)
        for stamp in (sent, arrival):
            if stamp is not None:
                require(min(abs(stamp - down), abs(stamp - up)) > uncertainty,
                        "echo inside carrier uncertainty window")
        phase = "baseline" if sent < down else "disconnected" if sent < up else "reconnected"
        group = phases[phase]
        group["requests"] += 1
        if arrival is None:
            group["missing"].append(seq)
        else:
            if down < arrival < up:
                require(probe["reply"] == "new", "reply from disconnected router")
            receipts.append(arrival)
            if rtt >= 1_000_000_000:
                group["tap_late"].append(seq)
            if probe["host_rtt_us"] >= 1_000_000:
                group["host_late"].append(seq)
            if not on_time:
                group["late"].append(seq)
            if sent < down < arrival or sent < up < arrival:
                group["crossing"].append(seq)
        if sent < down:
            require(probe["request"] == "old", "gateway changed before disconnect")
            baseline.append(arrival is not None and arrival < down and on_time)
        elif sent < up:
            # Even a later reply cannot have followed a request sent into
            # the disconnected port. Check destination and reply MACs separately.
            if arrival is not None:
                require(probe["request"] == "new", "reply to disconnected ingress")
                if arrival < up:
                    survivor.append((arrival, seq))
                    if on_time:
                        timely += 1
        elif sent > fresh and arrival is not None and on_time and probe["request"] == probe["reply"] == "old":
            returned.append((arrival, seq))
        # Even an earlier, late probe must arrive before the final streak.
        if sent > fresh and arrival is not None and on_time and arrival > latest:
            final.append(probe["request"] == probe["reply"] == "old")
        else:
            final.clear()
        if arrival is not None:
            latest = max(latest, arrival)

    # Allow one request already in flight across the edge when its
    # matching reply is present. An unanswered tail cannot establish health.
    end = len(baseline) - int(len(baseline) - 1 in phases["baseline"]["crossing"])
    require(end >= 6 and baseline[0] and all(baseline[end-6:end]), "need a healthy baseline at disconnect")
    require(survivor, "no survivor round trip completed while disconnected")
    require(timely, "only late replies from survivor")
    require(len(final) >= 6, "need six timely ordered final replies after fresh advertisement")
    receipts.sort()
    first, seq = min(survivor)
    pre = phases["baseline"]
    return dict(by_send_phase=phases, max_reply_gap_ns=max(b-a for a, b in zip(receipts, receipts[1:])),
                baseline_replies=pre["requests"] - len(pre["missing"]) - len(pre["crossing"]),
                survivor_replies=len(survivor), timely_survivor_replies=timely, first_survivor_seq=seq,
                first_survivor_after_down_ns=first-down, final_successes=len(final),
                restored_in_final_six=sum(final[-6:]),
                restored_round_trips=len(returned),
                first_restored_after_up_ns=min(returned)[0]-up if returned else None)


def verify(stream, host, peer, macs, routers, count, size, down_ns, up_ns, *, ping, zone, uncertainty_ns,
           require_return=False, polls=None, boards=None, builds=None, report_sha256=None,
           require_return_trace=False):
    options = polls, boards, builds, report_sha256
    require(all(opt is not None for opt in options) or all(opt is None for opt in options),
            "console review requires both boards and pinned builds")
    require(not require_return_trace or polls is not None, "return trace requires console review")
    require(all(type(n) is int for n in (down_ns, up_ns, uncertainty_ns)) and
            0 <= uncertainty_ns < down_ns and down_ns + 2 * uncertainty_ns < up_ns,
            "invalid carrier windows")
    require(isinstance(ping, str) and ping.strip(), "missing host log")
    start = stream.tell()
    window = {}
    train = analyze(stream, host, peer, macs, count, size, ping=ping, zone=zone, campaign_window=window,
                    include_host_rtt=True)
    stream.seek(start)
    origin, fresh, routes = verify_routes(stream, host, peer, macs, routers, down_ns, up_ns, uncertainty_ns)
    require(fresh > up_ns + uncertainty_ns, "ambiguous returning advertisement")
    result = delivery(train["probes"], down_ns-origin, up_ns-origin, fresh-origin, uncertainty_ns)
    require(not require_return or result["restored_in_final_six"], "no restored round trip in final six")
    if polls is not None:
        from cable_console import review
        result["console"] = review(polls, boards, builds, report_sha256, host, peer, origin,
                                   train["probes"], down_ns, up_ns, uncertainty_ns,
                                   fresh=fresh, identifier=window["identifier"], size=size,
                                   require_return_trace=require_return_trace)
    # A survivor cannot observe a reply to a request sent into the
    # disconnected port. Keep that ingress distinct from a later loss.
    result["missing_paths"] = [
        dict(seq=seq, phase=phase, ingress=train["probes"][seq]["request"],
             ingress_disconnected=phase == "disconnected" and train["probes"][seq]["request"] == "old",
             survivor_return_stage=train["probes"][seq].get("return_stage"))
        for phase, events in result["by_send_phase"].items() for seq in events["missing"]
    ]
    return dict(result, requests=count, replies=train["replies"], payload_bytes=size,
                paths=train["paths"], ingress_changes=train["changes"], routes=routes,
                outage_ns=up_ns-down_ns, uncertainty_ns=uncertainty_ns,
                first_advertisement_after_up_ns=fresh-up_ns, host_comparison=train["host_comparison"])


if __name__ == "__main__":
    parser = PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("capture", type=Path)
    parser.add_argument("host", type=IPv6Address)
    parser.add_argument("peer", type=IPv6Address)
    parser.add_argument("--macs", nargs=3, required=True)
    parser.add_argument("--routers", nargs=2, type=IPv6Address, required=True)
    parser.add_argument("--ping", type=Path, required=True)
    parser.add_argument("--zone", required=True)
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--size", type=int, choices=(8, 1232), required=True)
    parser.add_argument("--down-ns", type=int, required=True)
    parser.add_argument("--up-ns", type=int, required=True)
    parser.add_argument("--uncertainty-ns", type=int, required=True)
    parser.add_argument("--require-return", action="store_true")
    parser.add_argument("--require-return-trace", action="store_true",
                        help="require timed survivor return evidence in --polls")
    parser.add_argument("--polls", type=Path)
    parser.add_argument("--boards", nargs=2, metavar=("PULLED", "SURVIVOR"))
    parser.add_argument("--build-root", type=Path)
    parser.add_argument("--report-sha256")
    args = parser.parse_args()
    try:
        with args.capture.open("rb") as stream:
            result = verify(stream, args.host, args.peer, args.macs, args.routers, args.count, args.size,
                            args.down_ns, args.up_ns, ping=args.ping.read_text(), zone=args.zone,
                            uncertainty_ns=args.uncertainty_ns, require_return=args.require_return,
                            polls=args.polls.read_text().splitlines() if args.polls else None,
                            boards=args.boards, builds=args.build_root, report_sha256=args.report_sha256,
                            require_return_trace=args.require_return_trace)
    except (OSError, ValueError, OverflowError, RecursionError, KeyError, TypeError):
        parser.exit(2, "Cannot verify cable trial evidence\n")
    print(json.dumps(result, sort_keys=True))
