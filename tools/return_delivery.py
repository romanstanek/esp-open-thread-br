"""Verify the loaded automatic return trial against an independent tap and two Mac ping6 logs.

Router identities are ordered returning A, survivor B. Use the Mac's time zone.
Exit 1 reports loss, inconsistent routes or repeated gateway reversals. Exit 2 means invalid evidence.
"""
from bisect import bisect_right
from ipaddress import IPv6Address, IPv6Network
import json
from pathlib import Path

from handoff_wire import compare_host
from matter_ports import PrivateParser, _mac
from mdns_pcap import _frames, ipv6_vlan
from renumber_cut import SECOND
from renumber_return import analyze as routes, power_window
from renumber_wire import echo_streams, ns, require, sampler, summarize


def match_receipts(lan, peer, streams, times):
    # The Mac capture also contains probes outside the sampled interval.
    # Only compare inbound frames. Outbound checksums may be offloaded.
    expected = {}
    for rows in streams.values():
        for row in rows:
            if "received" in row:
                expected[row["frame"]] = row["received"]
    require(len(expected) == sum("received" in row for rows in streams.values() for row in rows),
            "ambiguous replies")
    for stamp, frame in _frames(lan):
        if not times[0] <= stamp <= times[-1]:
            continue
        tags = ipv6_vlan(frame)
        if tags is None:
            continue
        ip = frame[14 + 4*len(tags):]
        if ip[8:24] != peer.packed or ip[6] != 58 or ip[40:41] != b"\x81":
            continue
        received = expected.pop(frame, None)
        require(received is not None and abs(received - stamp) <= SECOND // 10,
                "unexpected or mistimed Mac reply")
    require(not expected, "tap replies missing from Mac capture")


def path_changes(rows, direction, begin):
    # Compare paths in probe sequence order so a delayed reply cannot
    # manufacture a switch. A missing reply breaks the observed run.
    changes = []
    previous = None
    for seq, row in enumerate(rows):
        current = row.get(direction)
        if previous and current and previous != current:
            stamp = row["sent" if direction == "out" else "received"]
            changes.append(dict(seq=seq, gateway=current, offset_ns=stamp - begin))
        previous = current
    return changes


def analyze(lan, tap, old, new, events, macs, routers, host_mac, peer, ping, final_ping, zone):
    route = routes(lan, old, new, events, macs, routers, host_mac)
    begin, end, final = power_window(events)
    times = [ns(row) for row in new]
    prefixes = [IPv6Network(side[0]["prefix"]) for side in (old, new)]
    require(peer in prefixes[1] and not peer.scope_id, "expected NEW peer")
    addresses = tuple(map(_mac, (host_mac, *macs)))
    streams, _ = echo_streams(tap, {peer.packed: "new"}, prefixes, addresses, keep_replies=True)
    require(len(streams) == 2, "expected two probe streams")
    lan.seek(0)
    match_receipts(lan, peer, streams, times)
    hops = dict(zip(("A", "B"), map(str, routers)))
    reports = {}
    last_request = {}
    passed = not route["stale"]
    for (_, host, _), rows in streams.items():
        size = rows[0]["size"]
        key = "continuous" if size == 8 else "full"
        require(key not in reports, "duplicate probe stream")
        require(times[0] < rows[0]["sent"] and
                all(row.get("received", row["sent"]) < times[-1] for row in rows),
                "probe outside sampled interval")
        require(all(900_000_000 <= b["sent"] - a["sent"] <= 1_100_000_000
                    for a, b in zip(rows, rows[1:])), "expected 1 Hz probes")
        if size == 8:
            require(sum(row.get("received", begin) < begin and row["out"] == row["back"] == "B"
                        for row in rows) >= 3, "missing baseline")
            require(rows[-3]["sent"] >= final + SECOND, "incomplete return coverage")
        else:
            require(len(rows) == 5 and rows[0]["sent"] >= final + SECOND, "invalid full-size trial")
        last_request[key] = rows[-1]["sent"]
        sent = [(r["sent"], r["out"]) for r in rows]
        replies = {i: (r["received"], r["back"]) for i, r in enumerate(rows) if "received" in r}
        require(replies, "no replies to align")
        comparison = compare_host(ping if size == 8 else final_ping, IPv6Address(host), peer,
                                  sent, replies, size, zone, hop_limits={i: rows[i]["hops"] for i in replies})
        unsupported = []
        for i, (stamp, gateway) in enumerate(sent):
            j = bisect_right(times, stamp)
            require(times[j-1] < stamp, "request tied with snapshot")
            if not all(hops[gateway] in new[k]["gateways"] for k in (j-1, j)):
                unsupported.append(i)
        result = summarize(rows)
        for field in ("first_request_ns", "first_reply_ns", "last_reply_ns"):
            result[field] -= begin
        # One switch and one return can occur while the router settles.
        # A further switch is the second reversal in a two-router trial.
        outbound = path_changes(rows, "out", begin)
        inbound = path_changes(rows, "back", begin)
        unstable = max(len(outbound), len(inbound)) >= 3
        result.update(host_comparison=comparison, unsupported_requests=unsupported,
                      outbound_changes=outbound, reply_changes=inbound, repeated_reversal=unstable,
                      first_post_window_reply_ns=min((r["received"] - begin for r in rows
                                                      if r["sent"] >= end and "received" in r), default=None))
        reports[key] = result
        passed = passed and not unstable and not unsupported and not result["unanswered"]
    require(last_request["continuous"] + 1_100_000_000 >= last_request["full"], "small stream ended too early")
    return dict(passed=passed, route=route, **reports)


def main():
    parser = PrivateParser(description=__doc__, allow_abbrev=False)
    for field in ("lan", "tap", "old", "new", "events", "peer", "ping", "final_ping"):
        parser.add_argument(field, type=IPv6Address if field == "peer" else Path)
    parser.add_argument("--macs", nargs=2, required=True)
    parser.add_argument("--routers", type=IPv6Address, nargs=2, required=True)
    parser.add_argument("--host-mac", required=True)
    parser.add_argument("--zone", required=True)
    args = vars(parser.parse_args())
    try:
        require(not args["lan"].samefile(args["tap"]), "separate captures required")
        for field in ("old", "new"):
            with args[field].open() as stream:
                args[field] = sampler["read_samples"](stream)
        for field in ("events", "ping", "final_ping"):
            args[field] = args[field].read_text()
        with args.pop("lan").open("rb") as lan, args.pop("tap").open("rb") as tap:
            report = analyze(lan, tap, **args)
    except (OSError, TypeError, ValueError, KeyError, OverflowError, RecursionError):
        parser.error("invalid delivery evidence")
    print(json.dumps(report, sort_keys=True))
    return int(not report["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
