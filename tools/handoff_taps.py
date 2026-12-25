"""Replay synchronized Ethernet taps for each handoff and restoration.

Read-only. The controller and tap must share a clock. No address, raw
capture, absolute timestamp or filesystem path belongs in the report.
"""
from ipaddress import IPv6Address
import json
from pathlib import Path
from zoneinfo import ZoneInfoNotFoundError

from handoff_preflight import endpoints, scan
from handoff_rotation import MODES, RESTORE_FILES, require, review_campaign, schedule
from handoff_wire import (analyze, subsecond, check_path_traces, compare_admissions, compare_drops,
                          compare_peer, compare_returns)
from matter_ports import PrivateParser, _mac
from planned_handoff import analyze as analyze_polls
from qualify_fleet import regular
from soak_report import unique_fields


def inventory(path):
    data = json.loads(path.read_text(), object_pairs_hook=unique_fields)
    require(type(data) is dict and data.keys() == {"host", "routers"}, "invalid inventory")
    routers = data["routers"]
    require(type(routers) is dict and routers.keys() == set("swmp"), "expected four routers")
    macs = {_mac(data["host"])}
    addresses = set()
    for router in routers.values():
        require(type(router) is dict and router.keys() == {"mac", "link_local"}
                and isinstance(router["link_local"], str), "invalid router")
        macs.add(_mac(router["mac"]))
        addresses.add(IPv6Address(router["link_local"]))
    require(len(macs) == 5 and len(addresses) == 4 and
            all(a.is_link_local and not a.scope_id for a in addresses), "invalid gateway identities")
    return data


def low_through_stop(advertisements, steer, first, command):
    """Require a fresh low /64 before both trains and continuous coverage until stop."""
    previous = expiry = None
    for stamp, lifetime, preference in advertisements:
        if stamp <= steer:
            continue
        if stamp >= command:
            break
        # Two different preferences at one capture tick have no reliable order.
        if previous is not None and stamp == previous[0] and preference != previous[1]:
            return False
        previous = stamp, preference
        if stamp < first:
            expiry = stamp + lifetime * 10**9 if preference == 0x18 else None
        elif expiry is None or stamp >= expiry or preference != 0x18:
            return False
        else:
            expiry = stamp + lifetime * 10**9
    return expiry is not None and expiry > command


def concurrent_secondary(primary, primary_start, secondary, secondary_start):
    """Secondary sequences in flight with a timely survivor exchange on the same tap."""
    def intervals(probes, origin):
        for p in probes:
            if p["request"] == p["reply"] == "new" and subsecond(p):
                start = origin + p["sent_ns"]
                yield p["seq"], start, start + p["rtt_ns"]

    first = list(intervals(primary, primary_start))
    # Count each secondary at most once. A shared boundary has no positive overlap.
    return [seq for seq, start, end in intervals(secondary, secondary_start)
            if any(max(start, left) < min(end, right) for _, left, right in first)]


def survivor_window(probes, withdrawal_ns, ack_ns):
    """Use primary sends after both withdrawal and the stop ACK clock margin."""
    boundary = max(withdrawal_ns, ack_ns + 100_000_000)
    eligible = [p for p in probes if p["sent_ns"] > boundary]
    first = None
    tail = 0
    failures = []
    for p in eligible:
        if p["request"] == p["reply"] == "new" and subsecond(p):
            if first is None:
                first = p["seq"]
            tail += 1
        else:
            failures.append(p["seq"])
            tail = 0
    start = eligible[-tail] if tail else None
    return dict(requests=len(eligible), first_timely_seq=first, exceptions=failures,
                final_streak=tail, final_start_seq=start["seq"] if start else None,
                final_first_reply_after_ra_ns=(start["sent_ns"] + start["rtt_ns"] - withdrawal_ns
                                               if start else None))


def inspect_edge(stem, capture, data, mode, old, new, zone, *, secondary=False):
    large = stem.with_suffix(".large").read_text()
    ping = stem.with_suffix(".ping").read_text()
    host, peer = endpoints(large)
    log = stem.with_suffix(".log").read_text().splitlines()
    polls = analyze_polls(log, ping)
    require(polls["direction"] == f"{old}->{new}" and (polls["steer_s"] is None) == (mode == "immediate"),
            "wrong handoff trial")
    times = json.loads(regular(stem.parent, stem.name + ".stop").read_text(), object_pairs_hook=unique_fields)
    require(type(times) is dict and times.keys() == {"launch_ns", "command_ns", "ack_ns"}
            and all(type(t) is int and t > 0 for t in times.values()), "invalid stop timing")
    launch, command, ack = (times[k] for k in ("launch_ns", "command_ns", "ack_ns"))
    # The stop command follows its monotonic log marker. The next poll
    # completes after the reply. Allow 10 ms for logging and clock reads.
    cut = next(i for i, line in enumerate(log) if line.split()[1] == "withdraw")
    next_poll = float(log[cut + 1].split()[0])
    require(launch < command <= ack and
            abs(command - launch - round(polls["withdraw_s"] * 1e9)) <= 10_000_000 and
            ack - launch <= round(next_poll * 1e9) + 10_000_000, "stop clocks disagree")

    routers = data["routers"]
    macs = [data["host"], routers[old]["mac"], routers[new]["mac"]]
    pre, window = {}, {}
    with capture.open("rb") as stream:
        full = analyze(stream, host, peer, macs, 3, 1232, ping=large, zone=zone, campaign_window=pre, mixed_sizes=True)
        stream.seek(0)
        small = analyze(stream, host, peer, macs, MODES[mode], 8, ping=ping, zone=zone,
                        withdraw_ns=command, withdraw_router=IPv6Address(routers[old]["link_local"]),
                        campaign_window=window, include_host_rtt=True, mixed_sizes=True)
        secondary_replies = post_stop_replies = 0
        other_stream = None
        last = window["last"]
        if secondary:
            other = regular(stem.parent, stem.name + ".other").read_text()
            source, target = scan(other, 8).pair
            require(mode == "staged" and source == host and target != peer, "wrong secondary endpoints")
            observed = {}
            stream.seek(0)
            extra = analyze(stream, host, target, macs, 4, 8, ping=other, zone=zone,
                            campaign_window=observed, include_host_rtt=True, mixed_sizes=True)
            require(observed["vlan"] == window["vlan"], "secondary VLAN mismatch")
            require(extra["paths"] == {"new->new": 4}, "secondary probes must use the survivor")
            for p in extra["probes"]:
                expected = launch + (14 + p["seq"]) * 10**9
                stamp = observed["first"] + p["sent_ns"]
                require(expected - 100_000_000 <= stamp < expected + 1_100_000_000 and subsecond(p),
                        "secondary probe outside staged window")
            require(observed["last"] < window["first"] + small["probes"][18]["sent_ns"],
                    "secondary probes overlap the primary guard")
            secondary_replies = extra["replies"]
            other_stream = observed["identifier"], extra["probes"]

            after = regular(stem.parent, stem.name + ".after").read_text()
            require(endpoints(after) == (host, target), "wrong post-stop endpoints")
            post = {}
            stream.seek(0)
            mtu = analyze(stream, host, target, macs, 3, 1232, ping=after, zone=zone,
                          campaign_window=post, include_host_rtt=True, mixed_sizes=True)
            require(post["vlan"] == window["vlan"], "post-stop VLAN mismatch")
            require(mtu["paths"] == {"new->new": 3}, "post-stop probes must use the survivor")
            require(all(subsecond(p) for p in mtu["probes"]), "late post-stop reply")
            require(0 < post["first"] - last <= 10 * 10**9 and post["first"] > ack,
                    "post-stop probes outside restoration window")
            last = post["last"]
            post_stop_replies = mtu["replies"]
    require(0 < window["first"] - pre["last"] <= 5_250_000_000
            and pre["last"] <= launch + 100_000_000
            and all(p["request"] == "old" for p in full["probes"]),
            "unexpected preflight path or timing")
    # The host log only has time of day. Bound the tap's date too.
    require(launch - 100_000_000 <= window["first"] < launch + 1_000_000_000,
            "tap outside ping launch window")
    ra = small["withdrawal_ra"]
    probes = small["probes"]
    admission = {}
    rejected = []
    trace = None
    if stem.with_suffix(".peer").exists():
        primary, second, drops, trace, elapsed_us = check_path_traces(stem, MODES[mode], secondary)
        admission["peer_trace"] = compare_peer(primary, window["identifier"], 8, probes)
        admission["drop_trace"] = compare_drops(drops, window["identifier"], 8, probes)
        rejected = admission["drop_trace"]["rejected"]
        if rejected:
            # The stop happens between command and ACK. A's first rejection
            # follows its own request and precedes B closing the outer trace.
            # Allow the campaign's 100 ms clock tolerance at each bound.
            first = admission["drop_trace"]["first_seq"]
            delay = admission["drop_trace"]["first_us"] * 1000
            request = window["first"] + probes[first]["sent_ns"]
            require(request <= ack + delay + 100_000_000 and
                    command - launch + delay <= elapsed_us * 1000 + 100_000_000,
                    "rejection outside request and trace window")
        if secondary:
            compare_peer(second, other_stream[0], 8, other_stream[1])
        admission["peer_outputs"] = secondary_replies + sum(
            p["peer_stage"] == "output_accepted_locally" for p in probes)
    elif stem.with_suffix(".admit").exists():
        trace = regular(stem.parent, stem.name + ".admit").read_bytes().decode("ascii")
    if trace is not None:
        admission["admit_trace"] = compare_admissions(
            trace, window["identifier"], 8, probes, rejected, secondary=other_stream)
    returning = stem.with_suffix(".return")
    if returning.exists() or returning.is_symlink():
        require("peer_trace" in admission and not returning.is_symlink() and returning.is_file()
                and returning.stat().st_nlink == 1, "unexpected or linked survivor return evidence")
        admission["return_trace"] = compare_returns(
            returning.read_bytes().decode("ascii"), "new", window["identifier"], 8,
            dict(probes=probes, **admission))
    if "peer_trace" in admission:
        # The tap can show a survivor-bound request without that gateway
        # admitting it. Keep that distinct from an admitted request that
        # was not observed at the peer, even with identical host logs.
        unconfirmed = admission["admit_trace"]["unconfirmed"]
        admission["missing_paths"] = [
            dict(seq=p["seq"], ingress=p["request"], peer=p["peer_stage"],
                 survivor_admitted=None if p["request"] == "old" else p["seq"] not in unconfirmed,
                 departing_rejected=p["seq"] in rejected,
                 **({"return_stage": p["return_stage"]} if "return_stage" in p else {}))
            for p in probes if p["reply"] is None]
    stale = [p["seq"] for p in probes if window["first"] + p["sent_ns"] > ack + 100_000_000
             and p["reply"] is not None and "old" in (p["request"], p["reply"])]
    guard = overlap = low = concurrent = None
    if mode == "staged":
        if secondary:
            first = min(observed["first"], window["first"] + probes[14]["sent_ns"])
            steer = launch + round(polls["steer_s"] * 10**9)
            low = low_through_stop(window["advertisements"], steer, first, command)
            overlap = all(p["request"] == p["reply"] == "new" and subsecond(p)
                          for p in probes[14:19])
            concurrent = concurrent_secondary(probes[14:19], window["first"], extra["probes"], observed["first"])
        guard = all(p["request"] == p["reply"] == "new" and subsecond(p) and
                    window["first"] + p["sent_ns"] + p["rtt_ns"] < command for p in probes[18:22])
    final = all(p["sent_ns"] > ra["observed_ns"] and p["request"] == p["reply"] == "new"
                and (mode != "staged" or subsecond(p)) for p in probes[-2:])
    return dict(survivor_window=survivor_window(probes, ra["observed_ns"], ack - window["first"]),
                stale_forwarding=stale, overlap_on_survivor=overlap, low_rio_before_overlap=low,
                concurrent_secondary_seqs=concurrent,
                first_new_request=small["first_new_request"], changes=small["changes"],
                secondary_replies=secondary_replies, post_stop_replies=post_stop_replies,
                sustained=small["sustained"], guard_on_survivor=guard, final_on_survivor=final,
                missing_old=small["missing_old"], missing_new=small["missing_new"],
                paths=small["paths"], preflight_paths=full["paths"], withdrawal_ra=ra,
                ra_minus_ack_ns=ra["command_to_ra_ns"] - (ack - command), **admission), pre["first"], last


def withdrawal_counts(rows):
    """Count sequences relative to the wire advertisement, independent of the stop ACK."""
    adverts = [row["withdrawal_ra"] for row in rows]
    counts = {key: sum(len(ra[key]) for ra in adverts) for key in
              ("old_requests_after", "old_replies_after", "replies_crossing",
               "missing_old_after", "missing_new_after")}
    for path in ("old", "new"):
        counts[f"missing_{path}_before"] = sum(len(ra["unanswered_before"][path]) for ra in adverts)
    return dict(trials=len(adverts), **counts)


def inspect_restoration(directory, capture, data, zone, expected, last):
    """Reconcile both post-pass trains with the route and both routers' deltas."""
    macs = [data["host"], data["routers"]["m"]["mac"], data["routers"]["p"]["mac"]]
    gateways = {"old": "m", "new": "p"}
    paths = {}
    vlan = None
    with capture.open("rb") as stream:
        for peer, filename in RESTORE_FILES.items():
            ping = regular(directory, filename).read_text()
            host, target = endpoints(ping)
            window = {}
            stream.seek(0)
            result = analyze(stream, host, target, macs, 3, 1232, ping=ping, zone=zone,
                             campaign_window=window, include_host_rtt=True)
            require(0 < window["first"] - last < 86400 * 10**9, "unordered or stale restoration tap")
            require(vlan is None or vlan == window["vlan"], "mixed restoration VLANs")
            vlan = window["vlan"]
            last = window["last"]
            row = expected[peer]
            replies = dict(m=0, p=0)
            for probe in result["probes"]:
                require(gateways[probe["request"]] == row["gateway"], "restored request path mismatch")
                require(probe["reply"] in gateways, "missing restored reply")
                require(subsecond(probe), "late restored reply")
                replies[gateways[probe["reply"]]] += 1
            require(replies == row["replies"], "restored reply paths disagree with counters")
            paths[peer] = dict(gateway=row["gateway"], replies=replies)
    return paths, last


def review_taps(campaign, taps, builds, *, zone, btmf=False, report_sha256=None):
    campaign, taps = campaign.resolve(), taps.resolve()
    data = inventory(regular(taps, "inventory.json"))
    local = review_campaign(campaign, builds, btmf=btmf, report_sha256=report_sha256)
    seen, events, restored = set(), {}, {}

    def unique_capture(directory, filename):
        capture = regular(directory, filename)
        info = capture.stat()
        key = info.st_dev, info.st_ino
        require(key not in seen, "reused tap")
        seen.add(key)
        return capture

    start = last = 0
    for mode in MODES:
        for alternate in (False, True):
            session = mode + ("-alternate" if alternate else "-first")
            for old, new, peer in schedule(alternate):
                name = "session-" + old + new
                capture = unique_capture(taps / session, name + ".pcap")
                result, first, end = inspect_edge(campaign / session / name, capture, data, mode, old, new, zone,
                                                  secondary=mode == "staged")
                require(first > last, "overlapping or unordered echo trains")
                start = start or first
                last = end
                events[f"{mode}/{old}->{new}@{peer}"] = result
            capture = unique_capture(taps / session, "restored.pcap")
            restored[session], last = inspect_restoration(
                campaign / session, capture, data, zone, local["restored_transit"][session], last)
    # Board uptime truncates to seconds. Allow one additional second for
    # differences between the tap and controller clocks.
    span = min(row["uptime_span_s"] for row in local["radio_health"].values())
    require(last - start <= (span + 2) * 10**9, "tap campaign exceeds board uptime")
    small = sum(MODES[key.split("/")[0]] for key in events)
    missed = sum(len(e["missing_old"]) + len(e["missing_new"]) for e in events.values())
    traced = [e for e in events.values() if "admit_trace" in e]
    require(len(traced) == local["admission_trials"], "admission coverage changed during replay")
    paths = [e for e in events.values() if "peer_trace" in e]
    require(len(paths) == local["path_trials"], "path coverage changed during replay")
    return_trials = sum("return_trace" in e for e in events.values())
    require(return_trials == local["return_trials"], "return coverage changed during replay")
    report = dict(
        trials=len(events),
        admission_trials=len(traced),
        path_trials=len(paths),
        return_trials=return_trials,
        peer_outputs=sum(e["peer_outputs"] for e in paths),
        rejected_replies=sum(len(e["drop_trace"]["rejected"]) for e in paths),
        admitted_primary=sum(len(e["admit_trace"]["admitted"]) for e in traced),
        admitted_secondary=sum(e["secondary_replies"] for e in traced),
        restored_transit=restored,
        preflight_replies=sum(sum(e["preflight_paths"].values()) for e in events.values()),
        small_requests=small, small_replies=small - missed,
        secondary_replies=sum(e["secondary_replies"] for e in events.values()),
        post_stop_replies=sum(e["post_stop_replies"] for e in events.values()),
        sustained=sum(e["sustained"] for e in events.values()),
        uninterrupted_after_stop=sum(e["survivor_window"]["final_streak"] ==
                                     e["survivor_window"]["requests"] >= 2 for e in events.values()),
        final_on_survivor=sum(e["final_on_survivor"] for e in events.values()),
        stale_forwarding=sum(len(e["stale_forwarding"]) for e in events.values()),
        staged_overlap_on_survivor=sum(e["overlap_on_survivor"] is True for e in events.values()),
        concurrent_secondary_replies=sum(len(e["concurrent_secondary_seqs"] or []) for e in events.values()),
        staged_low_rio_before_overlap=sum(e["low_rio_before_overlap"] is True for e in events.values()),
        staged_guard_on_survivor=sum(e["guard_on_survivor"] is True for e in events.values()),
        withdrawal_counts={mode: withdrawal_counts(row for key, row in events.items() if key.startswith(mode + "/"))
                           for mode in MODES},
        radio_health=local["radio_health"], events=events)
    if "candidate" in local:
        report["candidate"] = local["candidate"]
    return report


if __name__ == "__main__":
    parser = PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("campaign", type=Path)
    parser.add_argument("taps", type=Path)
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--report-sha256", help="independent qualification report digest for --btmf")
    parser.add_argument("--zone", required=True)
    args = parser.parse_args()
    try:
        result = review_taps(args.campaign, args.taps, args.build_root, zone=args.zone,
                             btmf=args.btmf, report_sha256=args.report_sha256)
    except (OSError, ValueError, RecursionError, OverflowError, ZoneInfoNotFoundError):
        parser.exit(2, "Cannot verify campaign and synchronized tap evidence\n")
    print(json.dumps(result, indent=2, sort_keys=True))
