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
import time

from route_events import INTERVAL, summarize
from soak_probes import STAMP, check_stamp, latency_summary, wired_pair
from soak_report import MODES, report, require, timeline

ROUTES = run_path(str(Path(__file__).with_name("route-expiry.py")))
AT = itemgetter("at")
SKEW = 0.005


def brackets(stream, start, end):
    return stream[0]["at"] < start and stream[-1]["at"] > end


def table_window(samples, rows, start, end):
    """Require strict observation on both sides and one unchanged sampled gateway."""
    if not (brackets(samples, start, end) and brackets(rows, start, end)):
        return "uncovered", None
    left = bisect_left(samples, start, key=AT) - 1
    right = bisect_right(samples, end, key=AT)
    hops = samples[left]["gateways"]
    if len(hops) != 1 or hops == ["on-link"] or any(r["gateways"] != hops for r in samples[left:right+1]):
        return "unstable", None
    return "stable", hops[0]


def matching_get(event, gateway):
    return (event["kind"] == "get" and not event["error"] and event["interface_match"]
            and event["gateway"] == gateway and event["flags"] & 3 == 3 and not event["flags"] & 0x1008)


def observer_preflight(table, events, *, started, prefix, gateway, interface, index, clock=time.time):
    """Check fresh observer evidence before round zero. No lookup or console access."""
    with table.open() as source:
        samples = ROUTES["read_samples"](source)
    with events.open() as source:
        rows = ROUTES["read_samples"](source)
    ROUTES["continuity"](samples)
    summary = summarize(rows, samples)
    first = samples[0]
    require(summary["interface_index_verified"] and first["interface_index"] == index
            and first["interface"] == interface and first["prefix"] == str(prefix),
            "unexpected observer link")
    require(started <= first["at"] <= rows[0]["at"] and not summary["ended"],
            "observers outside this launch")
    require(all(s["gateways"] == [str(gateway)] for s in samples)
            and IPv6Address(gateway).is_link_local, "unexpected sampled gateway")
    require(all(row["kind"] == "heartbeat" or matching_get(row, str(gateway)) for row in rows[1:]),
            "route event during startup")
    beat = next((row["at"] for row in reversed(rows) if row["kind"] == "heartbeat"), None)
    now = clock()
    require(beat is not None and 0 <= now - beat <= INTERVAL + 5 and rows[-1]["at"] <= now
            and 0 <= now - samples[-1]["at"] <= 3, "missing or stale observer samples")
    return dict(samples=len(samples), heartbeats=sum(r["kind"] == "heartbeat" for r in rows))


def classify(samples, rows, peer, start, sent, end):
    """Inputs are validated streams. A prefix GET cannot identify a host."""
    status, gateway = table_window(samples, rows, start, end)
    if min(samples[-1]["at"], rows[-1]["at"]) <= sent + SKEW:
        return "uncovered"
    if not gateway:
        return status
    i = bisect_left(rows, start, key=AT)
    j = bisect_right(rows, sent + SKEW, key=AT)
    candidates = [r for r in rows[i:j] if r["kind"] not in ("heartbeat", "start", "end")]
    # A route mutation after lookup can be missed between table snapshots.
    if any(r["kind"] not in ("heartbeat", "get") for r in rows[j:bisect_right(rows, end, key=AT)]):
        return "unstable"
    if len(candidates) != 1:
        return "ambiguous" if candidates else "missing"
    event, = candidates
    if not matching_get(event, gateway):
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


def host_pairs(original, origin, polls, rounds, mode, *, wired_losses=None):
    seen = set()
    per_poll = MODES[mode][1] // 30
    with TextIOWrapper(BytesIO(original), encoding="ascii") as stream:
        for i, completed in enumerate(rounds):
            earliest = origin + timedelta(seconds=i*30 if i % per_poll else polls[i // per_poll])
            if i:
                earliest = max(earliest, rounds[i-1])
            for name, size in zip(("s3", "waveshare"), (8, 1232) if i % 2 else (1232, 8)):
                clock = PingClock(stream, completed)
                lost = f"{name[0]}{size}" in (wired_losses or {}).get(i, ())
                _, peer, notice, rtts, end = wired_pair(clock, size, seen, completed, earliest,
                                                        nan_events=[], lost_first=lost)
                # A lost sequence zero leaves the first send time unknown.
                sent = [] if lost else clock.sends(rtts)
                yield HostPair(i, name, size, peer, notice, rtts, earliest, sent,
                               clock.received, clock.hops)
                earliest = end


def diagnostic_pairs(directory, root, mode, btmf, *, mesh_rtts=None, allow_wired_loss=False):
    """Verified progress only. Never expose a boundary usable for endurance acceptance."""
    require(mesh_rtts is None or (isinstance(mesh_rtts, list) and not mesh_rtts), "expected empty RTT list")
    wired = directory / "wired.txt"
    original = wired.read_bytes()
    mesh = directory / "mesh.txt"
    original_mesh = mesh.read_bytes()
    history = directory / "timeline.jsonl"
    raw = history.read_bytes()
    wired_losses = {} if allow_wired_loss else None
    with TextIOWrapper(BytesIO(raw), encoding="ascii") as stream:
        origin, _, polls, rounds = timeline(stream, mode, progress=True, mesh_losses={}, wired_losses=wired_losses)
    validated = [] if mesh_rtts is not None else None
    result = report(directory, root, mode, progress=True, btmf=btmf, diagnose_loss=True,
                    diagnose_wired=allow_wired_loss, mesh_rtts=validated)
    probes = result["probes"]
    require((allow_wired_loss or not result["health_issues"]) and len(rounds) == probes["rounds"],
            "inconsistent health or rounds")
    require(wired.read_bytes().startswith(original) and history.read_bytes().startswith(raw)
            and mesh.read_bytes().startswith(original_mesh),
            "evidence changed during replay")
    pairs = list(host_pairs(original, origin, polls, rounds, mode, wired_losses=wired_losses))
    values = defaultdict(list)
    for pair in pairs:
        values[f"wired_{pair.board}_{pair.size}"].extend(ms for ms in pair.rtts if ms is not None)
    require(sum(map(len, values.values())) == probes["wired_replies"], "wired count mismatch")
    expected = {k: v for k, v in probes["latency"].items() if k.startswith("wired_")}
    require({k: latency_summary(v) for k, v in values.items()} == expected, "wired latency mismatch")
    if mesh_rtts is not None:
        mesh_rtts.extend(validated)
    return result, pairs, rounds


def mesh_window(samples, rows, start, end):
    """Check route stability across an interval without attributing a send."""
    require(start < end, "invalid mesh window")
    status, gateway = table_window(samples, rows, start, end)
    if not gateway:
        return status
    for row in rows[bisect_left(rows, start, key=AT):bisect_right(rows, end, key=AT)]:
        if row["kind"] == "heartbeat":
            continue
        if row["kind"] != "get":
            return "unstable"
        if not matching_get(row, gateway):
            status = "conflict"
    return status


def analyze(directory, root, mode, table, events, *, progress=False, btmf=False, diagnose_loss=False,
            diagnose_wired=False):
    require(not diagnose_wired or diagnose_loss, "wired diagnostics require loss diagnostics")
    if diagnose_loss:
        require(progress, "loss diagnostics require progress")
        result, pairs, rounds = diagnostic_pairs(directory, root, mode, btmf, allow_wired_loss=diagnose_wired)
    else:
        result, _, _, pairs = validated_run(directory, root, mode, progress, btmf)
    with table.open() as stream:
        samples = ROUTES["read_samples"](stream)
    with events.open() as stream:
        rows = ROUTES["read_samples"](stream)
    ROUTES["continuity"](samples)
    prefix = ROUTES["omr"](samples[0]["prefix"])
    observer = summarize(rows, samples)
    losses = defaultdict(list)
    for event in result["probes"].get("mesh_losses", []):
        losses[event["round"]].append({"p": "p4_to_mp10", "m": "mp10_to_p4"}[event["direction"]])
    windows, contexts = Counter(), []
    # Bracketing only. A covered window may still show a route change.
    coverage = {name: dict(covered=0, uncovered=0, first_round=None, last_round=None)
                for name in ("table", "events")}
    incomplete = []
    groups, spacing, slow = defaultdict(list), defaultdict(list), []
    for pair in pairs:
        require(pair.peer in prefix, "peer outside observed prefix")
        start = pair.earliest.timestamp()
        end = max(pair.received.values()).timestamp()
        if pair.sent:
            first, second = pair.sent
            kind = classify(samples, rows, pair.peer, start, first.timestamp(), end)
            groups[pair.board, pair.size, kind].extend(pair.rtts)
            gap = round((second-first).total_seconds()*1000, 3)
            spacing[max(pair.rtts) >= 1000].append(gap)
        else:
            require(diagnose_wired and pair.rtts[0] is None and set(pair.received) == {1},
                    "unexpected incomplete pair")
            # A GET inside this interval cannot identify the missing probe's send.
            kind, gap = "unknown_send", None
            incomplete.append(dict(round=pair.index, board=pair.board, payload=pair.size,
                                   second_rtt_ms=pair.rtts[1], window=mesh_window(samples, rows, start, end)))
        if diagnose_loss:
            if pair.board == "s3":
                lookups = {}
            lookups[pair.board] = kind
            if pair.board == "waveshare":
                finish = rounds[pair.index].timestamp()
                window = mesh_window(samples, rows, end, finish)
                for name, source in (("table", samples), ("events", rows)):
                    stats = coverage[name]
                    if brackets(source, end, finish):
                        if stats["first_round"] is None:
                            stats["first_round"] = pair.index
                        stats["last_round"] = pair.index
                        stats["covered"] += 1
                    else:
                        stats["uncovered"] += 1
                windows[window] += 1
                for direction in losses.get(pair.index, ()):
                    contexts.append(dict(round=pair.index, direction=direction, wired_lookups=lookups,
                                         mesh_window=window))
        for seq, ms in enumerate(pair.rtts):
            if ms is not None and ms >= 1000:
                slow.append(dict(round=pair.index, board=pair.board, payload=pair.size, seq=seq, rtt_ms=ms,
                                 timeout_notice=pair.notice, lookup=kind, send_spacing_ms=gap))
    counts = Counter()
    streams = []
    for (name, size, kind), values in sorted(groups.items()):
        counts[kind] += len(values)//2
        stream = dict(board=name, payload=size, lookup=kind, **latency_summary(values))
        if diagnose_loss:
            # wired_pair returns sequence order, even for reordered replies.
            stream["over_500_ms"] = sum(v > 500 for v in values)
            stream["by_sequence"] = [
                dict(seq=i, over_500_ms=sum(v > 500 for v in values[i::2]), **latency_summary(values[i::2]))
                for i in (0, 1)]
        streams.append(stream)
    require(len(slow) == result["probes"]["wired_at_least_1s"], "outlier count mismatch")
    gaps = {}
    for delayed, values in spacing.items():
        summary = latency_summary(values)
        del summary["at_least_1s"]
        gaps["slow_pairs" if delayed else "other_pairs"] = dict(min_ms=min(values), **summary)
    output = dict(diagnostic_only=True, rounds=result["probes"]["rounds"], lookup_pairs=counts,
                  latency=streams, send_spacing=gaps, slow_replies=slow,
                  interface_index_verified=observer["interface_index_verified"])
    if diagnose_loss:
        require(sum(windows.values()) == len(rounds) and len(contexts) == sum(map(len, losses.values())),
                "mesh context mismatch")
        output.update(mesh_windows=windows, mesh_losses=contexts, mesh_coverage=coverage)
    if diagnose_wired:
        require(sum(counts.values()) + len(incomplete) == 2 * len(rounds)
                and 2 * sum(counts.values()) + len(incomplete) == result["probes"]["wired_replies"],
                "wired context mismatch")
        output.update(passed=False, wired_losses=incomplete, health_issues=result["health_issues"])
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=MODES)
    for arg in ("directory", "table", "events"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--progress", action="store_true")
    parser.add_argument("--diagnose-loss", action="store_true",
                        help="include corroborated mesh timeouts and route windows in progress mode")
    parser.add_argument("--diagnose-wired", action="store_true",
                        help="include corroborated first-ping losses with --progress --diagnose-loss")
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    try:
        data = analyze(args.directory, args.build_root, args.mode, args.table, args.events,
                       progress=args.progress, btmf=args.btmf, diagnose_loss=args.diagnose_loss,
                       diagnose_wired=args.diagnose_wired)
    except (ValueError, KeyError, OSError, OverflowError, TypeError, RecursionError):
        parser.error("check the run and both passive observer logs")
    print(json.dumps(data, indent=2))
