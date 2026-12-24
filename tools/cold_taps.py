"""Correlate four attended cold starts with independent Ethernet captures offline.

Use one private directory containing BOARD.jsonl and BOARD.pcap for each
of s3, waveshare, mp10 and p4. The inventory uses the handoff tap format.
"""
from contextlib import ExitStack
from hashlib import sha256
from ipaddress import IPv6Address
import json
from pathlib import Path

import cold_fleet
from fleet_endurance import PROFILES, build_directory
from handoff_peers import BOARDS
from handoff_taps import inventory
from matter_ports import PrivateParser, _mac
from power_survivor import CLOCK_ERROR
from qualify_fleet import regular
from restore_trial import require
from soak_report import unique_fields

RIO_FORMAT = b"rio epoch=%u installed_us=%lld advertised_us=%lld now_us=%lld\n\0"


def route_records(directory, board, kind, files):
    path = cold_fleet.transcript(Path(directory) / f"{board}.{kind}.jsonl")
    info = path.stat()
    identity = info.st_dev, info.st_ino
    require(identity not in files, "reused host route evidence")
    files.add(identity)
    with path.open() as stream:
        rows = [json.loads(line, object_pairs_hook=unique_fields) for line in stream]
    require(len(rows) >= 2 and all(isinstance(row, dict) for row in rows), "invalid host route evidence")
    return rows


def review(paths, builds, pin, host, peer, taps, *, delayed=False, routes=None):
    require(isinstance(taps, dict) and taps.keys() == set(PROFILES), "expected four named taps")
    clients, gateways, routers, files = set(), set(), set(), set()
    wires = {}
    with ExitStack() as stack:
        for board, tap in taps.items():
            require(isinstance(tap, dict) and tap.keys() ==
                    {"path", "client_mac", "gateway_mac", "router", "uncertainty_ns"},
                    "invalid tap fields")
            error = tap["uncertainty_ns"]
            require(type(error) is int and 0 <= error <= CLOCK_ERROR, "invalid tap clock bound")
            require(isinstance(tap["router"], str), "invalid router address")
            router = IPv6Address(tap["router"])
            require(router.is_link_local and not router.scope_id, "expected unscoped link-local router")
            clients.add(_mac(tap["client_mac"]))
            gateways.add(_mac(tap["gateway_mac"]))
            routers.add(router)
            path = cold_fleet.transcript(tap["path"])
            info = path.stat()
            files.add((info.st_dev, info.st_ino))
            wires[board] = dict(stream=stack.enter_context(path.open("rb")), router=router,
                                client_mac=tap["client_mac"], gateway_mac=tap["gateway_mac"],
                                uncertainty_ns=error)
        require(len(files) == len(PROFILES), "duplicate tap captures")
        require(len(clients) == 1 and not clients & gateways and
                len(gateways) == len(routers) == len(PROFILES), "inconsistent tap identities")
        if routes is not None:
            for board, wire in wires.items():
                wire["routes"] = route_records(routes, board, "routes", files)
                wire["events"] = route_records(routes, board, "events", files)
        report = cold_fleet._review(paths, builds, pin, host, peer, delayed=delayed, rio=True, wires=wires)

    # Older fleets can pass the boot checks but cannot produce lab rio.
    for board, digest in report["candidate"]["app_elf_sha256"].items():
        build = Path(builds).resolve() / build_directory(board, btmf=True)
        image = regular(build, "open_br_ping.elf").read_bytes()
        require(sha256(image).hexdigest() == digest and RIO_FORMAT in image and
                b"rio unavailable\0" in image, "selected image lacks startup timing evidence")
    return report


def main():
    parser = PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--build-root", type=Path, required=True)
    parser.add_argument("--report-sha256", required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--peer", required=True)
    parser.add_argument("--uncertainty-ns", type=int, required=True,
                        help="measured bound on tap clock error relative to collector (maximum 100 ms)")
    parser.add_argument("--delayed", action="store_true")
    parser.add_argument("--routes", type=Path, metavar="DIR",
                        help="compare BOARD.routes.jsonl and BOARD.events.jsonl for every board")
    args = parser.parse_args()
    try:
        data = inventory(cold_fleet.transcript(args.inventory))
        paths, taps = {}, {}
        for label, board in BOARDS.items():
            router = data["routers"][label]
            paths[board] = args.directory / (board + ".jsonl")
            taps[board] = dict(path=args.directory / (board + ".pcap"), client_mac=data["host"],
                               gateway_mac=router["mac"], router=router["link_local"],
                               uncertainty_ns=args.uncertainty_ns)
        report = review(paths, args.build_root, args.report_sha256, args.host, args.peer,
                        taps, delayed=args.delayed, routes=args.routes)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        parser.error("invalid cold-start evidence")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
