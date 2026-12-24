"""Compare a synchronized external Ethernet tap with complete mixed-traffic intervals.

Supply one classic Ethernet pcap and MACs in host, MP10, P4 order. The
zero-based range [first, stop) selects intervals between health samples.
Capture exactly those intervals' wired echoes. Diagnostic only.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path

from matter_ports import PrivateParser
from soak_probes import latency_summary
from soak_report import GATEWAYS, MODES, require
from soak_routes import validated_run
from soak_wire import pairs


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def epoch_ns(stamp):
    delta = stamp - EPOCH
    return ((delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds) * 1000


def analyze(directory, root, mode, capture, macs, *, first=0, stop=None, progress=False, btmf=False):
    result, (host, *peers), counters, commands = validated_run(directory, root, mode, progress, btmf)
    intervals = result["samples"] - 1
    if stop is None:
        stop = intervals
    require(type(first) is int and type(stop) is int and 0 <= first < stop <= intervals,
            "expected complete health intervals")
    per_interval = MODES[mode][1] // 30
    paths = Counter()
    latency = defaultdict(list)
    slow = []
    max_arrival = max_rtt = 0
    with capture.open("rb") as stream:
        tap = pairs(stream, host, peers, macs)
        for pair in commands:
            slot = pair.index // per_interval
            if slot < first or slot >= stop:
                continue
            observed = next(tap, None)
            require(observed and observed[:2] == (pair.peer, pair.size), "missing or unexpected echo pair")
            probes = observed[2]
            require(tuple(pair.received) == tuple(sorted(range(2), key=lambda j: probes[j]["received_ns"])),
                    "tap and host reply order disagree")
            for seq, probe in enumerate(probes):
                arrival = probe["received_ns"]
                duration = arrival - probe["sent_ns"]
                arrival_error = abs(epoch_ns(pair.received[seq]) - arrival)
                rtt_error = abs(round(pair.rtts[seq] * 1_000_000) - duration)
                require(arrival_error <= 100_000_000 and rtt_error <= 20_000_000,
                        "tap and host timing disagree")
                require(pair.hops[seq] == probe["hlim"], "reply hop limit mismatch")
                max_arrival = max(max_arrival, arrival_error)
                max_rtt = max(max_rtt, rtt_error)
                ingress, egress = probe["ingress"], probe["egress"]
                counters[ingress][slot][0] -= 1
                counters[egress][slot][1] -= 1
                path = ingress + "->" + egress
                paths[path] += 1
                tap_ms = duration / 1_000_000
                latency[pair.board, pair.size, path].append(tap_ms)
                if max(tap_ms, pair.rtts[seq]) >= 1000:
                    slow.append(dict(round=pair.index, board=pair.board, payload=pair.size, seq=seq,
                                     path=path, host_ms=pair.rtts[seq], tap_ms=tap_ms))
        require(next(tap, None) is None, "extra tap echo pair")
    for board in GATEWAYS:
        require(all(row == [0, 0, 0] for row in counters[board][first:stop]),
                "gateway counters disagree with tap interval")
    require(sum(paths.values()) == 4 * per_interval * (stop-first), "incomplete capture")
    streams = [dict(board=board, payload=size, path=path, **latency_summary(times))
               for (board, size, path), times in sorted(latency.items())]
    return dict(diagnostic_only=True, sample_bounds=[first, stop], requests=sum(paths.values()),
                paths=paths, tap_latency=streams, slow_replies=slow,
                max_arrival_difference_ns=max_arrival, max_rtt_difference_ns=max_rtt)


if __name__ == "__main__":
    parser = PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--macs", nargs=3, required=True, metavar=("HOST", "MP10", "P4"))
    parser.add_argument("--first", type=int, default=0)
    parser.add_argument("--stop", type=int)
    parser.add_argument("--progress", action="store_true")
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    try:
        output = analyze(args.directory, args.build_root, args.mode, args.capture, args.macs,
                         first=args.first, stop=args.stop, progress=args.progress, btmf=args.btmf)
    except (ValueError, OSError, OverflowError, KeyError, RecursionError):
        parser.error("invalid tap or run")
    print(json.dumps(output, indent=2))
