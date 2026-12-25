"""Replay 12 directed leader cuts and cold returns at both echo sizes.

Use a private matrix.json and the raw evidence in DEPARTING-SURVIVING-SIZE
directories. Supply the independently recorded digest of the checked fleet
report. Lossless counts echo replies only. Power edges, console ownership,
clock synchronization, peer identity and capture drops need independent checks.
"""
from ipaddress import IPv6Address
from itertools import permutations
import json
from pathlib import Path

from echo_endpoints import require_routed_pair
from handoff_peers import BOARDS, qualified_candidate
from matter_ports import PrivateParser, _mac
from mdns_wire import require
import power_return
from qualify_fleet import regular
from soak_report import unique_fields


def _manifest(directory):
    data = json.loads(regular(directory, "matrix.json").read_text(), object_pairs_hook=unique_fields)
    require(isinstance(data, dict) and data.keys() == {"host", "peer", "host_mac", "zone", "gateways", "trials"}
            and all(isinstance(data[k], str) and data[k] for k in ("host", "peer", "zone")),
            "invalid power matrix")
    host, peer = IPv6Address(data["host"]), IPv6Address(data["peer"])
    require_routed_pair(host, peer)
    gateways = data["gateways"]
    boards = set(BOARDS.values())
    require(isinstance(gateways, dict) and gateways.keys() == boards, "expected four gateways")
    macs = {_mac(data["host_mac"])}
    routers = {}
    for board, gateway in gateways.items():
        require(isinstance(gateway, dict) and gateway.keys() == {"mac", "router"}
                and isinstance(gateway["router"], str), "invalid gateway identity")
        macs.add(_mac(gateway["mac"]))
        routers[board] = IPv6Address(gateway["router"])
    require(len(macs) == 5 and len(set(routers.values())) == 4, "duplicate Ethernet identity")

    remaining = {(a, b, size) for a, b in permutations(boards, 2) for size in (8, 1232)}
    require(isinstance(data["trials"], list) and len(data["trials"]) == len(remaining),
            "expected one trial per direction and size")
    numeric = {"size", "cut_count", "count", "cut_ns", "return_ns"}
    for row in data["trials"]:
        require(isinstance(row, dict) and row.keys() == numeric | {"departing", "surviving"}
                and all(type(row[k]) is int for k in numeric)
                and all(isinstance(row[k], str) for k in ("departing", "surviving")), "invalid power trial")
        key = row["departing"], row["surviving"], row["size"]
        require(key in remaining, "duplicate or unexpected power trial")
        remaining.remove(key)
    return data, host, peer, routers


def _summary(report):
    cut, recovery, console = report["cut"], report["recovery"], report["console"]
    survivor = cut["survivor"]
    errors = dict(cut_denied=survivor["forwarding"]["denied"], cut_refused=survivor["refused"],
                  cut_ip_tx=survivor["health"]["ip_tx_errors"], cut_ip_rx=survivor["health"]["ip_rx_errors"])
    # B remains up throughout. The return interval begins at its last cut
    # health poll, before the second probe train. A has no same-boot baseline.
    for key, data in (("cut_mac", survivor), ("return_mac", console)):
        if data["health"]["mac_errors"] is not None:
            errors[key] = data["health"]["mac_errors"]
    for label, counters, ip in (("survivor", "forwarding", "survivor_ip"),
                                ("returning", "returned_forwarding", "returned_ip")):
        errors[label] = dict(denied=console[counters]["denied"], ip_tx=console[ip]["ip_tx_err"],
                             ip_rx=console[ip]["ip_rx_err"])
    return dict(departing=cut["departing"], surviving=cut["surviving"], size=cut["payload_bytes"],
                cut_requests=cut["requests"], cut_replies=cut["replies"],
                cut_missing=cut["requests"] - cut["replies"], missing_pre_cut=cut["missing_pre_cut"],
                late_pre_cut_replies=cut["late_pre_cut_replies"], first_b_after_cut_ns=cut["first_b_after_cut_ns"],
                return_requests=recovery["requests"], return_replies=recovery["replies"],
                return_missing=recovery["requests"] - recovery["replies"],
                cut_max_reply_gap_ns=cut["max_reply_gap_ns"], return_max_reply_gap_ns=recovery["max_reply_gap_ns"],
                sustained_after_cut_ns=cut["sustained_after_cut_ns"], power_off_ns=report["power_off_ns"],
                first_transmission_after_power_ns=recovery["first_transmission_after_power_ns"],
                first_returning_request_after_positive=recovery["first_returning_request_after_positive"],
                first_returning_round_trip_sent_after_power_ns=recovery["first_returning_round_trip_sent_after_power_ns"],
                cut_routes=cut["route_coverage"], return_routes=report["route_coverage"], errors=errors)


def verify(directory, build_root, report_sha256):
    directory = Path(directory).resolve()
    data, host, peer, routers = _manifest(directory)
    candidate = qualified_candidate(build_root, report_sha256)
    spans, trials = [], []
    vlan = None
    for row in data["trials"]:
        a, b, size = row["departing"], row["surviving"], row["size"]
        path = directory / f"{a}-{b}-{size}"
        macs = (data["host_mac"], data["gateways"][a]["mac"], data["gateways"][b]["mac"])
        opening = regular(path, "polls.jsonl").read_text().splitlines()
        closing = regular(path, "return.jsonl").read_text().splitlines()
        with regular(path, "tap.pcap").open("rb") as cut, regular(path, "return.pcap").open("rb") as returned:
            report = power_return.verify(
                cut, returned, host, peer, macs, (a, b), (routers[a], routers[b]), size,
                row["cut_count"], row["count"], row["cut_ns"], row["return_ns"],
                regular(path, "ping.log").read_text(), regular(path, "return-ping.log").read_text(),
                opening, closing, build_root=build_root, btmf=True, zone=data["zone"],
                require_round_trip=True, report_sha256=report_sha256)
            require(report["cut"]["candidate"] == candidate, "candidate changed during matrix")
            # The paired replay has already ordered the two taps and all polls.
            # Enclose the unobserved interval too, including the boot check.
            initial = power_return.bounds(cut, host, peer)
            final = power_return.bounds(returned, host, peer)
            require(vlan is None or vlan == initial.vlan, "changed matrix VLAN")
            vlan = initial.vlan
            spans.append((min(initial.start, json.loads(opening[0])["start"][0]),
                          max(final.end, json.loads(closing[-1])["end"][0])))
        trials.append(_summary(report))
    spans.sort()
    require(all(left[1] < right[0] for left, right in zip(spans, spans[1:])), "overlapping power trials")
    require(candidate == qualified_candidate(build_root, report_sha256), "candidate changed during matrix")
    return dict(candidate=candidate, trials=trials,
                lossless=all(not t["cut_missing"] and not t["return_missing"] for t in trials))


def main():
    parser = PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--build-root", type=Path, required=True)
    parser.add_argument("--report-sha256", required=True)
    args = parser.parse_args()
    try:
        result = verify(args.directory, args.build_root, args.report_sha256)
    except (OSError, ValueError, OverflowError, RecursionError, KeyError):
        parser.exit(2, "Cannot verify power matrix evidence\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
