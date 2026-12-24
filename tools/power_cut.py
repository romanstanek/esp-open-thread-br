"""Replay abrupt loss of selected gateway A through the promotion of B.

Supply an independent Ethernet tap capture, synchronized power edge and
promotion bounds in Unix ns or timed --polls with --boards and --routers.
The output measures observed paths and times.
Power, console identity, roles, clock accuracy and capture drops need
independent evidence. Do not include restoration in the capture.
"""
from ipaddress import IPv6Address
import json
from pathlib import Path
from zoneinfo import ZoneInfoNotFoundError

from handoff_wire import analyze
from matter_ports import PrivateParser, _mac
from mdns_pcap import _frames, ipv6_vlan
from power_routes import verify_routes
from withdrawal_wire import _lifetimes, direct_ra


def launch(stream, host, peer, old, cut):
    """Locate the first request and check the entire tap for contradictory traffic."""
    first = None
    for stamp, frame in _frames(stream):
        if frame[6:12] == old and stamp >= cut:
            raise ValueError("departing gateway transmitted at or after power loss")
        tags = ipv6_vlan(frame)
        if tags is None:
            continue
        ip = frame[14 + 4 * len(tags):]
        if first is None and ip[8:40] == host.packed + peer.packed:
            first = stamp
        if frame[6:12] == old and direct_ra(ip):
            lifetime, longer = _lifetimes(ip, old, peer)
            if lifetime == 0 or 0 in longer.values():
                raise ValueError("departing gateway withdrew the route before power loss")
    return first


def verify(stream, host, peer, macs, count, size, cut_ns, promotion_start_ns=None, promotion_end_ns=None,
           *, ping=None, zone="UTC", require_windows=False, routers=None, polls=None,
           boards=None, build_root=None, btmf=False, report_sha256=None):
    candidate = None
    if polls is not None:
        from power_survivor import review
        if (not boards or not routers or promotion_start_ns is not None or promotion_end_ns is not None):
            raise ValueError("poll replay requires both boards and routers instead of manual markers")
        root = build_root or Path(__file__).resolve().parents[1]
        if report_sha256 is not None:
            from power_survivor import check_opening, selected, unique_fields
            if not btmf:
                raise ValueError("qualification digest requires --btmf")
            candidate = selected(root, boards, report_sha256)
            polls = list(polls)
            check_opening([json.loads(line, object_pairs_hook=unique_fields) for line in polls[:5]],
                          boards, candidate, root)
            polls = polls[2:]
        promotion_start_ns, promotion_end_ns, opened, closed, survivor, deadlines = review(
            polls, boards, root, btmf, host, peer, cut_ns)
        require_windows = True
    elif boards or build_root or btmf or report_sha256 is not None:
        raise ValueError("board options require console polls")
    markers = cut_ns, promotion_start_ns, promotion_end_ns
    if not all(type(n) is int for n in markers) or not 0 < cut_ns < promotion_start_ns < promotion_end_ns:
        raise ValueError("invalid power or promotion markers")
    start = stream.tell()
    result = analyze(stream, host, peer, macs, count, size, ping=ping, zone=zone)
    stream.seek(start)
    origin = launch(stream, host, peer, _mac(macs[1]), cut_ns)
    if routers is not None:
        stream.seek(start)
        result["route_coverage"] = verify_routes(stream, host, peer, macs, routers, cut_ns)
    probes = result.pop("probes")
    # The planned handoff's single-switch rule does not apply to a power cut.
    del result["sustained"]
    transitions = set(result["changes"])
    before, late, runs, changes = 0, 0, [], []
    missing_before = []
    last_before = None
    baseline_end = -1
    phases = {phase: dict(requests=0, missing_old=0, missing_new=0, max_rtt_ns=None)
              for phase in ("before", "uncertain", "after")}
    arrivals = []
    streak = 0
    first_six = None
    for p in probes:
        seq = p["seq"]
        sent = origin + p["sent_ns"]
        arrival = None if p["rtt_ns"] is None else sent + p["rtt_ns"]
        if sent == cut_ns or arrival == cut_ns:
            raise ValueError("packet coincides with power loss")
        if sent < cut_ns:
            if p["request"] != "old":
                raise ValueError("ingress changed before power loss")
            if arrival is not None and arrival < cut_ns:
                before += 1
                last_before = max(last_before or 0, arrival)
                if seq == baseline_end + 1:
                    baseline_end = seq
            else:
                if arrival is None:
                    missing_before.append(seq)
                else:
                    late += 1
            if seq < 6 and before != seq + 1:
                raise ValueError("missing baseline response")
            continue
        phase = ("before" if sent < promotion_start_ns else
                 "after" if sent > promotion_end_ns else "uncertain")
        bucket = phases[phase]
        bucket["requests"] += 1
        if arrival is None:
            bucket["missing_" + p["request"]] += 1
        else:
            bucket["max_rtt_ns"] = max(bucket["max_rtt_ns"] or 0, p["rtt_ns"])
        if seq in transitions:
            changes.append(dict(seq=seq, ingress=p["request"], after_cut_ns=sent - cut_ns,
                                promotion=phase))
        if arrival is None:
            streak = 0
            if not runs or runs[-1]["last"] != seq - 1:
                runs.append(dict(first=seq, old=0, new=0, first_after_cut_ns=sent - cut_ns))
            runs[-1]["last"] = seq
            runs[-1][p["request"]] += 1
            runs[-1]["last_after_cut_ns"] = sent - cut_ns
        else:
            if p["request"] != "new" or p["reply"] != "new":
                raise ValueError("reply for request through powered-off gateway")
            arrivals.append(arrival)
            streak += 1
            if streak == 6 and first_six is None:
                first_six = seq - 5
    if before < 6 or streak < 6 or origin + probes[-6]["sent_ns"] <= promotion_end_ns:
        raise ValueError("need six baseline and six final post-promotion successes")
    final = count - streak
    # Measure spans between actual successful sends. The first request
    # in the final streak can predate the entire promotion bracket.
    baseline_span = probes[baseline_end]["sent_ns"]
    post = next(p for p in probes[final:] if origin + p["sent_ns"] > promotion_end_ns)
    recovered_span = probes[-1]["sent_ns"] - post["sent_ns"]
    if require_windows and (ping is None or baseline_span < 30_000_000_000 or recovered_span < 60_000_000_000):
        raise ValueError("need host evidence, 30 s baseline and 60 s recovered after promotion")
    # A slow return can bridge a long run of misses. Preserve the largest
    # observed gap separately from losses grouped by request sequence.
    receipts = sorted(origin + p["sent_ns"] + p["rtt_ns"] for p in probes if p["rtt_ns"] is not None)
    if polls is not None:
        if not opened < origin or receipts[-1] >= closed:
            raise ValueError("survivor health does not bracket tap")
        from bisect import bisect_right
        possible = sorted(origin + p["sent_ns"] for p in probes if p["request"] == "new"
                          and origin + p["sent_ns"] >= promotion_start_ns)
        if any(bisect_right(possible, deadline) < attempted for deadline, attempted in deadlines):
            raise ValueError("election queue attempts exceed observed survivor requests by poll time")
        # A gateway counts admissions before output. Requests without
        # replies can have been lost on either side of the forwarding hook.
        forwarded = survivor["forwarding"]
        sent_b = sum(p["request"] == "new" for p in probes)
        received_b = sum(p["reply"] == "new" for p in probes)
        answered_b = sum(p["request"] == "new" and p["reply"] is not None for p in probes)
        if not (answered_b <= forwarded["requests"] <= sent_b and received_b <= forwarded["replies"] <= count):
            raise ValueError("survivor counters contradict isolated tap")
        health = survivor["health"]
        if answered_b > health["ip_tx_ok"] + health["ip_tx_errors"] or received_b > health["ip_rx_ok"]:
            raise ValueError("insufficient survivor Thread traffic")
        result["survivor"] = survivor
        if candidate:
            result.update(candidate=candidate, departing=boards[0], surviving=boards[1], boot_profile_checked=True)
    gap = max(b - a for a, b in zip(receipts, receipts[1:]) if a >= last_before)
    result.update(baseline_span_ns=baseline_span, recovered_span_ns=recovered_span,
                  max_reply_gap_ns=gap, late_pre_cut_replies=late, missing_pre_cut=missing_before,
                  first_b_after_cut_ns=min(arrivals) - cut_ns,
                  first_six_start=first_six, sustained_start=final,
                  sustained_after_cut_ns=arrivals[-streak] - cut_ns,
                  promotion_window_after_cut_ns=[n - cut_ns for n in markers[1:]],
                  path_changes=changes, post_cut_loss_runs=runs, by_send_phase=phases,
                  max_recovered_rtt_ns=max(p["rtt_ns"] for p in probes[final:]))
    return result


def main():
    parser = PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("capture")
    parser.add_argument("host", type=IPv6Address)
    parser.add_argument("peer", type=IPv6Address)
    parser.add_argument("--macs", nargs=3, required=True, metavar=("HOST", "A", "B"))
    parser.add_argument("--routers", nargs=2, type=IPv6Address, metavar=("A_LINK_LOCAL", "B_LINK_LOCAL"))
    parser.add_argument("--polls", type=Path, help="derive promotion bounds from timed console observations")
    parser.add_argument("--boards", nargs=2, choices=("s3", "waveshare", "mp10", "p4"))
    parser.add_argument("--build-root", type=Path)
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--report-sha256", help="pin candidate and require the pre-cut boot check")
    parser.add_argument("--promotion-start-ns", type=int)
    parser.add_argument("--promotion-end-ns", type=int)
    for name in ("count", "cut-ns"):
        parser.add_argument("--" + name, required=True, type=int)
    parser.add_argument("--size", type=int, choices=(8, 1232), required=True)
    parser.add_argument("--require-windows", action="store_true",
                        help="require host log, 30 s baseline and 60 s recovered after promotion")
    parser.add_argument("--ping", help="complete numeric ping6 --apple-time transcript")
    parser.add_argument("--zone", default="UTC")
    args = vars(parser.parse_args())
    try:
        if args["polls"] is not None:
            args["polls"] = args["polls"].read_text().splitlines()
        if args["ping"] is not None:
            with open(args["ping"]) as log:
                args["ping"] = log.read()
        with open(args.pop("capture"), "rb") as stream:
            result = verify(stream, **args)
    except (ValueError, OSError, RecursionError, ZoneInfoNotFoundError):
        parser.exit(2, "Cannot verify power-cut capture or arguments\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
