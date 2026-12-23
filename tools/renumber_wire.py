"""Compare paired route snapshots with OLD and NEW echo streams on an independent tap.

MACs are ordered host, departing A, survivor B. Supply the matching A and B
link-local router addresses. Only direct 8 and 1232 byte echo payloads are
supported. Times are Unix nanoseconds on a shared clock. The report describes
traffic observed on Ethernet, not host delivery or peer address lifetimes.
"""
from collections import Counter
from bisect import bisect_right
from decimal import Decimal
from ipaddress import IPv6Address, IPv6Network
import json
from pathlib import Path
from runpy import run_path

from echo_endpoints import require_routed_pair
from leader_wire import decode_echo
from matter_ports import PrivateParser, _mac
from mdns_pcap import _frames, ipv6_vlan

sampler = run_path(str(Path(__file__).with_name("route-expiry.py")))


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def ns(row):
    return int(Decimal(str(row["at"])) * 10**9)


def summarize(rows):
    # Entries are ordered by request, while responses can be reordered.
    arrivals = sorted(row["received"] for row in rows if "received" in row)
    paths = Counter(row["out"] + row.get("back", "-") for row in rows)
    return dict(requests=len(rows), replies=len(arrivals), paths=dict(paths),
                first_request_ns=rows[0]["sent"], first_reply_ns=arrivals[0] if arrivals else None,
                last_reply_ns=arrivals[-1] if arrivals else None,
                longest_reply_gap_ns=max((b-a for a, b in zip(arrivals, arrivals[1:])), default=None),
                unanswered=[i for i, row in enumerate(rows) if "received" not in row],
                late=[i for i, row in enumerate(rows) if row.get("received", 0) - row["sent"] >= 10**9])


def echo_streams(stream, peers, prefixes, addresses, *, keep_replies=False):
    """Group complete tap requests and matching replies by peer, wired host and identifier."""
    client, a, b = addresses
    tags_seen = None
    streams, pending, sources = {}, {}, {}
    for stamp, frame in _frames(stream):
        tags = ipv6_vlan(frame)
        if tags is None:
            continue
        ip = frame[14 + 4*len(tags):]
        require(len(ip) >= 40 and ip[0] >> 4 == 6, "invalid IPv6 frame")
        src, dst = ip[8:24], ip[24:40]
        if dst in peers:
            request, peer, host, hop = True, dst, src, frame[:6]
            require(frame[6:12] == client, "unexpected wired source")
        elif src in peers:
            request, peer, host, hop = False, src, dst, frame[6:12]
            require(frame[:6] == client, "unexpected wired destination")
        else:
            continue
        require(hop in (a, b) and (tags_seen is None or tags_seen == tags), "unexpected gateway or VLAN")
        tags_seen = tags
        gateway = "A" if hop == a else "B"
        address = IPv6Address(host)
        require_routed_pair(address, IPv6Address(peer))
        require(all(address not in prefix for prefix in prefixes), "wired endpoint in Thread prefix")
        ident, seq, payload = decode_echo(ip, request)
        require(len(payload) in (8, 1232), "unexpected payload size")
        key = peers[peer], host, ident
        if request:
            rows = streams.setdefault(key, [])
            require(seq == len(rows) and (not rows or rows[-1]["size"] == len(payload)),
                    "gap, reused identifier or changed size")
            sources.setdefault(host, len(sources))
            row = dict(sent=stamp, out=gateway, size=len(payload))
            rows.append(row)
            pending[key, seq] = row, payload
        else:
            original = pending.pop((key, seq), None)
            require(original and original[0]["sent"] < stamp and original[1] == payload,
                    "missing, duplicate or mismatched echo")
            original[0].update(received=stamp, back=gateway)
            if keep_replies:
                original[0].update(frame=frame, hops=ip[7])
    return streams, sources


def analyze(stream, old, new, old_peer, new_peer, macs, routers):
    # Reuse the sampler's continuity and single-transition rules.
    lost, gained = sampler["paired_bounds"](old, new)
    prefixes = [IPv6Network(samples[0]["prefix"]) for samples in (old, new)]
    require(old_peer in prefixes[0] and new_peer in prefixes[1], "peer outside sampled prefix")
    require(len(macs) == 3 and len(routers) == 2, "expected three MACs and two routers")
    client, a, b = map(_mac, macs)
    require(len({client, a, b}) == 3 and len(set(routers)) == 2 and
            all(ip.is_link_local and not ip.scope_id for ip in routers), "invalid router identities")
    for row in old + new:
        require(all(IPv6Address(g) in routers for g in row["gateways"]), "unexpected gateway")
    stamps = [ns(row) for row in new]
    require(all(a < b for a, b in zip(stamps, stamps[1:])), "ambiguous sample clock")
    begin, end = stamps[0], stamps[-1]
    first_new, old_absent = stamps[gained], stamps[lost]
    b_present = [routers[1] in map(IPv6Address, row["gateways"]) for row in new]
    require(b_present[-1], "B missing from final route")

    def through_survivor(row):
        # Require the B route on the samples bracketing the request.
        # Forward and return MAC observations are independent evidence.
        if row["sent"] <= first_new or row.get("received", end + 1) > end:
            return False
        i = bisect_right(stamps, row["sent"])
        return (stamps[i-1] < row["sent"] and row["out"] == row["back"] == "B"
                and b_present[i-1] and b_present[i])

    streams, sources = echo_streams(stream, {old_peer.packed: "old", new_peer.packed: "new"},
                                    prefixes, (client, a, b))
    by_side = {side: [] for side in ("old", "new")}
    source_prefixes = {}
    result = []
    for (side, host, _), rows in streams.items():
        by_side[side].extend(rows)
        prefix = source_prefixes.setdefault(host[:8], len(source_prefixes))
        result.append(dict(side=side, source=sources[host], source_prefix=prefix,
                           payload=rows[0]["size"], **summarize(rows)))
    before, after = by_side["old"], by_side["new"]
    require(before and after, "missing peer stream")
    baseline = sum(begin <= r["sent"] and r.get("received", end) < stamps[gained-1] for r in before)
    require(any(begin <= r["sent"] < end for r in before) and
            any(begin <= r["sent"] < end for r in after), "echo streams outside sampled transition")
    require(all(old_absent not in (r["sent"], r.get("received")) for r in before),
            "OLD echo tied with first absent sample")
    sampled_new = [r for r in after if begin <= r["sent"] < end]
    first_send = min(r["sent"] for r in sampled_new)
    first_reply = min((r["received"] for r in sampled_new if r.get("received", end+1) <= end),
                      default=None)
    via_b = [r for r in after if through_survivor(r)]

    def by_size(rows):
        counts = Counter(r["size"] for r in rows)
        return {str(size): counts[size] for size in (8, 1232)}

    return dict(streams=result, source_addresses=len(sources), source_prefixes=len(source_prefixes),
                old_baseline_replies=baseline,
                new_presence_ns=[ns(new[gained-1]), first_new], old_removal_ns=[ns(old[lost-1]), old_absent],
                new_first_send_minus_presence_ns=first_send-first_new,
                new_first_reply_minus_send_ns=None if first_reply is None else first_reply-first_send,
                new_round_trips_via_b=by_size(via_b),
                new_only_round_trips_via_b=by_size(r for r in via_b if r["sent"] > old_absent),
                old_replies_crossing_removal=sum(r["sent"] < old_absent < r.get("received", 0) <= end for r in before),
                old_requests_after_removal=sum(old_absent < r["sent"] <= end for r in before),
                old_round_trips_after_removal=sum(r["sent"] > old_absent and r.get("received", end+1) <= end for r in before),
                old_replies_after_sampling=sum(r.get("received", 0) > end for r in before))


def main():
    parser = PrivateParser(description=__doc__, allow_abbrev=False)
    for field in ("capture", "old", "new"):
        parser.add_argument(field, type=Path)
    for field in ("old_peer", "new_peer"):
        parser.add_argument(field, type=IPv6Address)
    parser.add_argument("--macs", nargs=3, required=True)
    parser.add_argument("--routers", nargs=2, required=True, type=IPv6Address)
    args = vars(parser.parse_args())
    try:
        for side in ("old", "new"):
            with args[side].open(encoding="utf-8") as f:
                args[side] = sampler["read_samples"](f)
        with args.pop("capture").open("rb") as stream:
            report = analyze(stream, **args)
    except (OSError, TypeError, ValueError, KeyError, OverflowError, RecursionError):
        parser.error("invalid capture or route evidence")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
