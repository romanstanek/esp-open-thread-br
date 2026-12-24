"""Replay one Ethernet unplug and reconnect from synchronized private records.

Use one uninterrupted 1 Hz ping6 --apple-time train and a full Ethernet tap.
Supply Unix nanoseconds for both independently measured carrier edges and
an upper bound on their uncertainty relative to the tap. MAC order is host,
disconnected gateway, survivor. Router order is disconnected, survivor.
This checks wire evidence only. Check console continuity separately.
"""
from ipaddress import IPv6Address
import json
from pathlib import Path
from zoneinfo import ZoneInfoNotFoundError

from cable_routes import verify_routes
from handoff_wire import analyze
from matter_ports import PrivateParser
from mdns_wire import require


def delivery(probes, down, up, fresh, uncertainty):
    """Use offsets from the first request. Keep receipt order separate from send order."""
    receipts, survivor, returned = [], [], []
    baseline, timely = [], 0
    final, previous = 0, None
    phases = {key: dict(requests=0, missing=[], late=[], crossing=[])
              for key in ("baseline", "disconnected", "reconnected")}
    for probe in probes:
        seq, sent, rtt = probe["seq"], probe["sent_ns"], probe["rtt_ns"]
        arrival = None if rtt is None else sent + rtt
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
                group["late"].append(seq)
            if sent < down < arrival or sent < up < arrival:
                group["crossing"].append(seq)
        if sent < down:
            require(probe["request"] == "old", "gateway changed before disconnect")
            baseline.append(arrival is not None and arrival < down and rtt < 1_000_000_000)
        elif sent < up:
            # Even a later reply cannot have followed a request sent into
            # the disconnected port. Check destination and reply MACs separately.
            if arrival is not None:
                require(probe["request"] == "new", "reply to disconnected ingress")
                if arrival < up:
                    survivor.append((arrival, seq))
                    if rtt < 1_000_000_000:
                        timely += 1
        elif sent > fresh and arrival is not None and probe["request"] == probe["reply"] == "old":
            returned.append((arrival, seq))
        if sent > fresh and arrival is not None and rtt < 1_000_000_000:
            final = final + 1 if previous is None or previous < arrival else 1
            previous = arrival
        else:
            final, previous = 0, None

    # Allow one request already in flight across the edge when its
    # matching reply is present. An unanswered tail cannot establish health.
    end = len(baseline) - int(len(baseline) - 1 in phases["baseline"]["crossing"])
    require(end >= 6 and baseline[0] and all(baseline[end-6:end]), "need a healthy baseline at disconnect")
    require(survivor, "no survivor round trip completed while disconnected")
    require(timely, "only late replies from survivor")
    require(final >= 6, "need six timely ordered final replies after fresh advertisement")
    receipts.sort()
    first, seq = min(survivor)
    pre = phases["baseline"]
    return dict(by_send_phase=phases, max_reply_gap_ns=max(b-a for a, b in zip(receipts, receipts[1:])),
                baseline_replies=pre["requests"] - len(pre["missing"]) - len(pre["crossing"]),
                survivor_replies=len(survivor), timely_survivor_replies=timely, first_survivor_seq=seq,
                first_survivor_after_down_ns=first-down, final_successes=final,
                restored_round_trips=len(returned),
                first_restored_after_up_ns=min(returned)[0]-up if returned else None)


def verify(stream, host, peer, macs, routers, count, size, down_ns, up_ns, *, ping, zone, uncertainty_ns,
           require_return=False):
    require(all(type(n) is int for n in (down_ns, up_ns, uncertainty_ns)) and
            0 <= uncertainty_ns < down_ns and down_ns + 2 * uncertainty_ns < up_ns,
            "invalid carrier windows")
    require(isinstance(ping, str) and ping.strip(), "missing host log")
    start = stream.tell()
    train = analyze(stream, host, peer, macs, count, size, ping=ping, zone=zone)
    stream.seek(start)
    origin, fresh, routes = verify_routes(stream, host, peer, macs, routers, down_ns, up_ns, uncertainty_ns)
    require(fresh > up_ns + uncertainty_ns, "ambiguous returning advertisement")
    result = delivery(train["probes"], down_ns-origin, up_ns-origin, fresh-origin, uncertainty_ns)
    require(not require_return or result["restored_round_trips"], "no restored round trip")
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
    args = parser.parse_args()
    try:
        with args.capture.open("rb") as stream:
            result = verify(stream, args.host, args.peer, args.macs, args.routers, args.count, args.size,
                            args.down_ns, args.up_ns, ping=args.ping.read_text(), zone=args.zone,
                            uncertainty_ns=args.uncertainty_ns, require_return=args.require_return)
    except (OSError, ValueError, OverflowError, ZoneInfoNotFoundError):
        parser.exit(2, "Cannot verify carrier edges, routes and synchronized echo evidence\n")
    print(json.dumps(result, sort_keys=True))
