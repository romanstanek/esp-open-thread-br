"""Replay four named cold-start transcripts against one pinned fleet offline.

Each board needs its own JSONL from cold_start.collect. Supply the
independently recorded fleet report digest and one host+peer pair.
Trial windows must be disjoint. This checks saved records only.
"""
from ipaddress import IPv6Address
import json
from pathlib import Path

import cold_start
from echo_endpoints import require_routed_pair
from fleet_endurance import PROFILES
from matter_ports import PrivateParser
from power_survivor import selected
from restore_trial import require


def transcript(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink() and path.stat().st_size,
            "missing, empty or linked transcript")
    return path


def review(paths, builds, pin, host, peer, *, delayed=False, rio=False):
    return _review(paths, builds, pin, host, peer, delayed=delayed, rio=rio)


def _review(paths, builds, pin, host, peer, *, delayed, rio, wires=None):
    require(isinstance(paths, dict) and paths.keys() == set(PROFILES),
            "expected four named transcripts")
    host, peer = IPv6Address(host), IPv6Address(peer)
    require_routed_pair(host, peer)
    files = {board: transcript(paths[board]) for board in PROFILES}
    require(len({(stat.st_dev, stat.st_ino) for stat in (p.stat() for p in files.values())}) == len(PROFILES),
            "duplicate transcripts")
    candidate = selected(builds, list(PROFILES), pin)
    reports, windows = {}, []
    for board in PROFILES:
        report, window = cold_start.review_window(files[board], board, builds, pin, host, peer,
                                                  delayed=delayed, rio=rio,
                                                  wire=None if wires is None else wires[board])
        require(report["board"] == board and report["candidate"] == candidate,
                "board identity or candidate mismatch")
        windows.append(window)
        reports[board] = {key: value for key, value in report.items() if key != "candidate"}
    require(len({report["channel"] for report in reports.values()}) == 1,
            "inconsistent Thread channel across cold-start trials")
    windows.sort()
    require(all(left[1] < right[0] for left, right in zip(windows, windows[1:])),
            "overlapping cold-start trials")
    require(selected(builds, list(PROFILES), pin) == candidate, "candidate changed during fleet replay")
    return dict(candidate=candidate, boards=reports)


if __name__ == "__main__":
    parser = PrivateParser(description=__doc__, allow_abbrev=False)
    for board in PROFILES:
        parser.add_argument("--" + board, required=True, type=Path, metavar="JSONL")
    parser.add_argument("--build-root", required=True, type=Path)
    parser.add_argument("--report-sha256", required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--peer", required=True)
    parser.add_argument("--delayed", action="store_true", help="require delayed startup evidence on every board")
    parser.add_argument("--rio", action="store_true", help="require local startup RIO observations on every board")
    args = parser.parse_args()
    try:
        print(json.dumps(review({board: getattr(args, board) for board in PROFILES},
                                args.build_root, args.report_sha256, args.host, args.peer, delayed=args.delayed,
                                rio=args.rio),
                         sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError):
        parser.error("check the four cold-start transcripts, endpoints and selected fleet")
