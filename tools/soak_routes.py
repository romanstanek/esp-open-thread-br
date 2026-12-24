"""Compare wired ping pairs with passive Darwin route observations. Diagnostic only."""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from io import BytesIO, TextIOWrapper
from ipaddress import IPv6Address
import json
from operator import itemgetter
from pathlib import Path
import re
from runpy import run_path

from route_events import summarize
from soak_probes import STAMP, check_stamp, latency_summary, wired_pair
from soak_report import MODES, report, require, timeline

ROUTES = run_path(str(Path(__file__).with_name("route-expiry.py")))
AT = itemgetter("at")
SKEW = 0.005


def classify(samples, rows, peer, start, sent, end):
    """Inputs are validated streams. A prefix GET cannot identify a host."""
    if not (samples[0]["at"] < start and rows[0]["at"] < start and
            min(samples[-1]["at"], rows[-1]["at"]) > max(end, sent + SKEW)):
        return "uncovered"
    left = bisect_left(samples, start, key=AT) - 1
    right = bisect_right(samples, end, key=AT)
    hops = samples[left]["gateways"]
    if len(hops) != 1 or hops == ["on-link"] or any(r["gateways"] != hops for r in samples[left:right+1]):
        return "unstable"
    i = bisect_left(rows, start, key=AT)
    j = bisect_right(rows, sent + SKEW, key=AT)
    candidates = [r for r in rows[i:j] if r["kind"] not in ("heartbeat", "start", "end")]
    # A route mutation after lookup can be missed between table snapshots.
    if any(r["kind"] not in ("heartbeat", "get") for r in rows[j:bisect_right(rows, end, key=AT)]):
        return "unstable"
    if len(candidates) != 1:
        return "ambiguous" if candidates else "missing"
    event, = candidates
    if (event["kind"] != "get" or event["error"] or not event["interface_match"] or
            event["gateway"] != hops[0] or event["flags"] & 3 != 3 or event["flags"] & 0x1008):
        return "conflict"
    if event["target"] == "prefix":
        return "prefix"
    if event["target"] == "host" and IPv6Address(event["destination"]) == peer:
        return "host"
    return "conflict"


class PingClock:
    """Retain receipt times by sequence while wired_pair validates the transcript."""
    def __init__(self, stream, completed):
        self.stream = stream
        self.completed = completed
        self.received = {}
        self.hops = {}

    def readline(self, limit):
        line = self.stream.readline(limit)
        if match := re.match(STAMP + r" .* icmp_seq=([01]) hlim=([0-9]+) ", line):
            self.hops[int(match[2])] = int(match[3])
            self.received[int(match[2])] = check_stamp(match[1], self.completed)
        return line

    def sends(self, rtts):
        sent = [self.received[i] - timedelta(milliseconds=ms) for i, ms in enumerate(rtts)]
        require(max(self.received.values()) - sent[0] < timedelta(seconds=17), "ping exceeded process deadline")
        return sent


def validated_run(directory, root, mode, progress, btmf):
    # The active collector may append a partial round. Use only the validated prefix.
    wired = directory / "wired.txt"
    original = wired.read_bytes()
    with (directory / "timeline.jsonl").open() as stream:
        origin, _, polls, rounds = timeline(stream, mode, progress=progress)
    boundary, deltas = {}, {}
    result = report(directory, root, mode, progress=progress, btmf=btmf, boundary=boundary, path_deltas=deltas)
    require(not result["health_issues"] and result["probes"]["rounds"] == len(rounds),
            "health issue or sample changed during replay")
    require(wired.read_bytes().startswith(original), "wired evidence changed during replay")
    pairs = host_pairs(original, origin, polls, rounds, mode)
    return result, boundary["endpoints"][:3], deltas, pairs


@dataclass(frozen=True)
class HostPair:
    index: int
    board: str
    size: int
    peer: IPv6Address
    notice: bool
    rtts: tuple
    earliest: datetime
    sent: list
    received: dict
    hops: dict


def host_pairs(original, origin, polls, rounds, mode):
    seen = set()
    per_poll = MODES[mode][1] // 30
    with TextIOWrapper(BytesIO(original), encoding="ascii") as stream:
        for i, completed in enumerate(rounds):
            earliest = origin + timedelta(seconds=i*30 if i % per_poll else polls[i // per_poll])
            if i:
                earliest = max(earliest, rounds[i-1])
            for name, size in zip(("s3", "waveshare"), (8, 1232) if i % 2 else (1232, 8)):
                clock = PingClock(stream, completed)
                _, peer, notice, rtts, end = wired_pair(clock, size, seen, completed, earliest, nan_events=[])
                yield HostPair(i, name, size, peer, notice, rtts, earliest, clock.sends(rtts),
                               clock.received, clock.hops)
                earliest = end


def analyze(directory, root, mode, table, events, *, progress=False, btmf=False):
    result, _, _, pairs = validated_run(directory, root, mode, progress, btmf)
    with table.open() as stream:
        samples = ROUTES["read_samples"](stream)
    with events.open() as stream:
        rows = ROUTES["read_samples"](stream)
    ROUTES["continuity"](samples)
    prefix = ROUTES["omr"](samples[0]["prefix"])
    observer = summarize(rows, samples)
    groups, spacing, slow = defaultdict(list), defaultdict(list), []
    for pair in pairs:
        require(pair.peer in prefix, "peer outside observed prefix")
        first, second = pair.sent
        kind = classify(samples, rows, pair.peer, pair.earliest.timestamp(), first.timestamp(),
                        max(pair.received.values()).timestamp())
        groups[pair.board, pair.size, kind].extend(pair.rtts)
        gap = round((second-first).total_seconds()*1000, 3)
        spacing[max(pair.rtts) >= 1000].append(gap)
        for seq, ms in enumerate(pair.rtts):
            if ms >= 1000:
                slow.append(dict(round=pair.index, board=pair.board, payload=pair.size, seq=seq, rtt_ms=ms,
                                 timeout_notice=pair.notice, lookup=kind, send_spacing_ms=gap))
    counts = Counter()
    streams = []
    for (name, size, kind), values in sorted(groups.items()):
        counts[kind] += len(values)//2
        streams.append(dict(board=name, payload=size, lookup=kind, **latency_summary(values)))
    require(len(slow) == result["probes"]["wired_at_least_1s"], "outlier count mismatch")
    gaps = {}
    for delayed, values in spacing.items():
        summary = latency_summary(values)
        del summary["at_least_1s"]
        gaps["slow_pairs" if delayed else "other_pairs"] = dict(min_ms=min(values), **summary)
    return dict(diagnostic_only=True, rounds=result["probes"]["rounds"], lookup_pairs=counts, latency=streams, send_spacing=gaps,
                slow_replies=slow, interface_index_verified=observer["interface_index_verified"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=MODES)
    for arg in ("directory", "table", "events"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--progress", action="store_true")
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    try:
        data = analyze(args.directory, args.build_root, args.mode, args.table, args.events,
                       progress=args.progress, btmf=args.btmf)
    except (ValueError, KeyError, OSError, OverflowError, TypeError, RecursionError):
        parser.error("check the run and both passive observer logs")
    print(json.dumps(data, indent=2))
