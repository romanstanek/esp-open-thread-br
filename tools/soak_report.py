"""Cross-check a completed four-board mixed-traffic run offline."""
import argparse
from datetime import datetime, timedelta
import json
from itertools import chain
from pathlib import Path
import re
import sys
import time

import endurance
from endurance import BOOT_FAULT
from fleet_endurance import HOST_LINKS, PROFILES, fleet
from soak_fragments import handoff_count
from soak_queue import queue_handoff_count
from soak_probes import verify_probes
from pair_preflight import MISSING_RADIO, router_identity

MODES = {"smoke": (60, 30), "soak": (172800, 300), "endurance": (604800, 300)}
GATEWAYS = ("mp10", "p4")


def require(test, reason):
    if not test:
        raise ValueError(reason)


def unique_fields(items):
    result = dict(items)
    require(len(items) == len(result), "duplicate timeline field")
    return result


def expected_probe_results(index):
    require(type(index) is int and index >= 0, "invalid probe index")
    return {"m": True, "p": True, "s8" if index % 2 else "s1232": True,
            "w1232" if index % 2 else "w8": True}


def timeline(lines, mode, *, progress=False, mesh_losses=None, interrupted=None, closed_loss=False,
             wired_losses=None):
    require(wired_losses is None or ((progress or closed_loss) and mesh_losses == {} and wired_losses == {}
                                      and wired_losses is not mesh_losses and interrupted is None),
            "wired diagnostics require separate loss records and a diagnostic mode")
    if closed_loss:
        require(mode == "soak" and not progress and interrupted is None and mesh_losses == {},
                "closed loss requires a complete soak")
    else:
        require(mesh_losses is None or (progress and mesh_losses == {}), "mesh diagnostics require progress")
    span, interval = MODES[mode]
    events = iter(lines)
    previous = None

    def take(**expected):
        nonlocal previous
        try:
            record = json.loads(next(events), object_pairs_hook=unique_fields)
            stamp = datetime.fromisoformat(record.pop("utc").replace("Z", "+00:00"))
        except (StopIteration, AttributeError, KeyError, TypeError, ValueError):
            raise ValueError("missing or malformed timeline event") from None
        require(stamp.utcoffset() == timedelta(0) and (previous is None or stamp > previous),
                "timeline must advance in UTC")
        if mesh_losses is not None and "probes" in expected and isinstance(record.get("results"), dict):
            missing = {k for k in ("m", "p") if record["results"].get(k) is False}
            if missing:
                mesh_losses[expected["probes"]] = missing
                expected["results"].update(dict.fromkeys(missing, False))
            if wired_losses is not None:
                failed = {k for k in expected["results"] if k[0] in "sw" and record["results"].get(k) is False}
                if failed:
                    wired_losses[expected["probes"]] = failed
                    expected["results"].update(dict.fromkeys(failed, False))
        # JSON booleans compare equal to integers in Python.
        require(json.dumps(record, sort_keys=True) == json.dumps(expected, sort_keys=True),
                "unexpected timeline event or unsuccessful probe")
        previous = stamp
        return stamp

    start = take(mode=mode, span=span, interval=interval)
    samples, rounds = [], []
    last = span // 30
    if interrupted is not None:
        # A failed pre-probe lookup leaves no completion for this round.
        # Read through the last event, including a new health sample if due.
        require(progress and type(interrupted) is int and 0 <= interrupted < last,
                "invalid interrupted round")
        last = interrupted
    elif progress:
        # Use only complete sample-to-sample intervals. Never pad a
        # partial capture with a synthetic completion or zero-loss footer.
        records = list(events)
        if records and not records[-1].endswith("\n"):
            records.pop()
        count = sum('"sample"' in line for line in records)
        require(2 <= count <= span // interval + 1, "need at least two recorded samples within this run")
        last = (count - 1) * (interval // 30)
        events = iter(records)
    for i in range(last + 1):
        offset = i * 30
        if offset % interval == 0:
            stamp = take(sample=len(samples))
            samples.append((stamp - start).total_seconds())
            require(offset <= samples[-1] < offset + 30, "health sample outside its scheduled window")
        if i < last:
            stamp = take(probes=i, results=expected_probe_results(i))
            rounds.append(stamp)
            require(offset <= (stamp - start).total_seconds() < offset + 30,
                    "probe outside its scheduled window")
    if interrupted is not None:
        require(next(events, None) is None, "extra events after interruption")
    if progress:
        return start, previous, samples, rounds
    anomalies = 0
    if closed_loss:
        if wired_losses is None:
            require(sum(map(len, mesh_losses.values())) == 1, "expected exactly one mesh timeout")
        else:
            require(wired_losses, "expected at least one wired timeout")
        # The collector increments once per failed round, even if both
        # transports reported failures. The fifth such round aborts it.
        anomalies = len(set(mesh_losses).union(wired_losses or {}))
        require(anomalies < 5, "too many failed rounds for a completed soak")
    end = take(completed=True, probe_anomalies=anomalies)
    require(next(events, None) is None, "extra timeline events")
    require(samples[-1] - samples[0] >= span, "short health observation window")
    return start, end, samples, rounds


RIO_FIELDS = ("positive", "zero", "rejected", "failed")
RIO_STATUS = re.compile(r"RA rio64_positive=([0-9]+) rio64_zero=([0-9]+) rejected=([0-9]+) failed=([0-9]+)")
ND_FIELDS = ("sent", "received", "dropped")
ND_STATUS = re.compile(r"ND sent=([0-9]+) received=([0-9]+) dropped=([0-9]+)")
CONTROL = {"nd": ("ND sent", ND_STATUS), "rio": ("RA rio64", RIO_STATUS)}


def board_trace(lines, board, samples, *, clocks_out=None, rio_out=None, nd_out=None, control_bounds=None):
    """Each health sample must have matching status polls on both sides."""
    gateway = board in GATEWAYS
    blocks = []
    clocks = []
    expected = set(FIELDS) | {"host", "node"}
    if not gateway:
        expected.remove("routes")
    for line in lines:
        if line.startswith("app_elf_sha256="):
            blocks.append({})
            continue
        if not blocks:
            continue
        # A reset shortly after a low initial uptime can fit the clock
        # tolerance. Never ignore explicit in-run fault banners.
        require(not BOOT_FAULT.match(line.lstrip()), f"{board}: boot, panic or UART fault during observation")
        for name, (prefix, pattern) in CONTROL.items():
            if line.startswith(prefix):
                match = pattern.fullmatch(line.strip())
                require(match and name not in blocks[-1], f"invalid or repeated {name} status")
                blocks[-1][name] = tuple(map(int, match.groups()))
        if line.startswith("thread_router"):
            require("node" not in blocks[-1], "duplicate router identity")
            blocks[-1]["node"] = router_identity(line.strip())
        if line.startswith("host="):
            require("host" not in blocks[-1], "duplicate host status")
            require(line.partition(" role=")[0] == HOST_LINKS[board], f"{board}: wrong host or radio transport")
            radio = line.strip().partition(" rcp=")[2]
            require(radio and radio.lower() not in MISSING_RADIO and radio.isprintable()
                    and len(radio.encode()) < 127, "invalid radio version")
            blocks[-1]["host"] = line.strip()
        for key, pattern in FIELDS.items():
            if match := pattern.fullmatch(line.strip()):
                require(key not in blocks[-1], "duplicate status field")
                blocks[-1][key] = match.groups()
        if line.startswith("health uptime_s="):
            require(len(blocks) == 2 * len(clocks) + 1, "misplaced health record")
            # Establish optional coverage at the first health header. The
            # final block check also rejects fields appended after it.
            if not clocks:
                expected.update(CONTROL.keys() & blocks[-1].keys())
            require(blocks[-1].keys() == expected, "incomplete opening status before health")
            uptime = re.match(r"health uptime_s=(\d{1,20})(?: |$)", line)
            require(uptime, "invalid health clock")
            clocks.append(int(uptime[1]))
    require(len(blocks) == 2 * len(samples) and len(clocks) == len(samples),
            "sample count disagrees with timeline")
    counters = []
    identity = None
    for i, block in enumerate(blocks):
        require(set(block) == expected,
                "missing or unexpected board status")
        for name in CONTROL.keys() & block.keys():
            require(max(block[name]) <= 0xffffffff, f"out-of-range {name} counter")
            if i:
                require(all(a <= b for a, b in zip(blocks[i-1][name], block[name])),
                        f"{board}: {name} counter reset")
        enabled, *values = map(int, block["counts"])
        require(max(values) <= 0xffffffff, "out-of-range forwarding counter")
        require(enabled == int(gateway) and block["failures"] == ("0",), "unexpected routing state")
        current = (block["node"], block["role"], block.get("routes"), block["host"])
        if identity is None:
            identity = current
        require(current == identity, "topology changed during steady workload")
        if i % 2:
            require(values == counters[-1], "traffic during health snapshot")
        else:
            if counters:
                require(all(a <= b for a, b in zip(counters[-1], values)), "counter reset")
                require(gateway or values == counters[-1], "unexpected peer forwarding")
            counters.append(values)
    offsets = [(t - clocks[0]) - (elapsed - samples[0]) for t, elapsed in zip(clocks, samples)]
    require(max(map(abs, offsets)) <= 10, f"{board}: board clock disagrees with sample timeline")
    if clocks_out is not None:
        clocks_out[board] = dict(uptime_span_s=clocks[-1] - clocks[0],
                                 uptime_minus_utc_s=round(offsets[-1], 6),
                                 min_offset_s=round(min(offsets), 6), max_offset_s=round(max(offsets), 6))
    # Periodic ND can occur during a snapshot. Totals include both
    # edges. Compare consecutive closing polls for quiet intervals.
    if control_bounds is not None:
        control_bounds[board] = {name: (blocks[0][name], blocks[-1][name])
                                 for name in CONTROL if name in expected}
    for name, fields, output in (("rio", RIO_FIELDS, rio_out), ("nd", ND_FIELDS, nd_out)):
        if output is not None:
            output[board] = None if name not in expected else dict(zip(
                fields, (b - a for a, b in zip(blocks[0][name], blocks[-1][name]))))
    if nd_out is not None and "nd" in expected:
        closes = [block["nd"] for block in blocks[1::2]]
        for j, field in enumerate(("sent", "received")):
            nd_out[board][field + "_quiet_intervals"] = sum(
                a[j] == b[j] for a, b in zip(closes, closes[1:]))
    return identity, counters


FIELDS = {
    "role": re.compile(r"host=.+ role=(router|leader) channel=20 .*"),
    "routes": re.compile(r"routes ready ethernet=(\S+) thread=(\S+)"),
    "counts": re.compile(r"lab enabled=([01]) requests=(\d+) replies=(\d+) denied=(\d+)"),
    "failures": re.compile(r"Route update failures=(\d+)"),
}


def forwarding(traces, interval, path_deltas=None, *, wired_losses=None):
    identities = [v[0] for v in traces.values()]
    require(len({node[0] for node, _, _, _ in identities}) == 4 and
            len({node[1] for node, _, _, _ in identities}) == 1 and
            sum(role == ("leader",) for _, role, _, _ in identities) == 1,
            "expected one partition, one leader and four distinct routers")
    require(traces["mp10"][0][2] == traces["p4"][0][2], "gateway prefixes disagree")
    changes = {}
    for board in GATEWAYS:
        rows = traces[board][1]
        changes[board] = [[b - a for a, b in zip(first, last)] for first, last in zip(rows, rows[1:])]
    expected = 4 * (interval // 30)
    # This diagnostic covers only the observed pattern of all requests
    # forwarded and a matching shortfall in replies in the same interval.
    shortfalls = {}
    for i, keys in (wired_losses or {}).items():
        sample = i // (interval // 30) + 1
        shortfalls[sample] = shortfalls.get(sample, 0) + len(keys)
    for index, pair in enumerate(zip(*changes.values()), 1):
        require(list(map(sum, zip(*pair))) == [expected, expected - shortfalls.get(index, 0), 0],
                f"forwarding counters disagree with workload at interval {index}")
    if path_deltas is not None:
        path_deltas.update(changes)
    return {board: dict(zip(("requests", "replies", "denied"), map(sum, zip(*rows))))
            for board, rows in changes.items()}


def mesh_observations(echo, index, per_sample, losses):
    """Compare each CLI stream with local receive callbacks over the same bracket."""
    rows = {}
    for direction, sender, receiver in (("m", "mp10", "p4"), ("p", "p4", "mp10")):
        incoming, returning = echo[receiver][index], echo[sender][index]
        first = index * per_sample
        missed = sum(direction in losses.get(i, ()) for i in range(first, first + per_sample))
        rows[sender + "_to_" + receiver] = dict(
            cli_sent=per_sample, cli_received=per_sample - missed,
            requests_observed=incoming["echo32_req"] if incoming is not None else None,
            replies_observed=returning["echo32_reply"] if returning is not None else None)
    return rows


def report(directory, root, mode, *, progress=False, btmf=False, boundary=None,
           diagnose_loss=False, path_deltas=None, interval_deltas=None, mesh_rtts=None, closed_loss=False,
           diagnose_wired=False):
    require(not diagnose_wired or diagnose_loss or closed_loss,
            "wired diagnostics require progress loss diagnostics or a closed loss replay")
    wired = {} if diagnose_wired else None
    require(not closed_loss or (mode == "soak" and not progress and boundary is None),
            "closed loss requires a standalone completed soak")
    require(not diagnose_loss or (progress and boundary is None), "loss diagnostics require standalone progress")
    require(mesh_rtts is None or (diagnose_loss and isinstance(mesh_rtts, list) and not mesh_rtts),
            "mesh RTTs require an empty list and loss diagnostics")
    losses = {} if diagnose_loss or closed_loss else None
    span, interval = MODES[mode]
    with (directory / "timeline.jsonl").open() as stream:
        start, end, samples, rounds = timeline(stream, mode, progress=progress, mesh_losses=losses,
                                              closed_loss=closed_loss, wired_losses=wired)
    logs = {board: directory / (board + ".log") for board in PROFILES}
    minimum = max(1, int(samples[-1] - samples[0]) - 10) if progress else span
    mac, radio, ip, echo, fragments = {}, {}, {}, {}, {}
    health = fleet(logs, root, minimum, interval + 30, mac_intervals=mac,
                   rcp_intervals=radio, ip_intervals=ip, echo_intervals=echo, frag_intervals=fragments, btmf=btmf,
                   queue_history=boundary.setdefault("queues", {}) if boundary is not None else None,
                   frag_history=boundary.setdefault("fragments", {}) if boundary is not None else None)
    traces, clocks, rio, nd, control = {}, {}, {}, {}, {}
    for board, path in logs.items():
        with path.open() as stream:
            traces[board] = board_trace(stream, board, samples, clocks_out=clocks, rio_out=rio,
                                        nd_out=nd, control_bounds=control)
        clocks[board]["span_margin_s"] = clocks[board]["uptime_span_s"] - span
        (_, (role,), _, _), _ = traces[board]
        require(health["boards"][board]["roles"] == {role: len(samples)},
                "health roles disagree with status polls")
    # Probes follow the scheduled round boundary and any health sample.
    per_sample = interval // 30
    starts = [start + timedelta(seconds=i * 30 if i % per_sample else samples[i // per_sample])
              for i in range(len(rounds))]
    totals = forwarding(traces, interval, path_deltas, wired_losses=wired)
    validated = [] if mesh_rtts is not None else None
    probes = verify_probes(directory, len(rounds), round_times=rounds, prefix_only=progress,
                           routes=traces["mp10"][0][2], round_starts=starts, latency=True,
                           boundary=boundary, mesh_losses=losses, mesh_rtts=validated, wired_losses=wired,
                           closed_wired=closed_loss and diagnose_wired)
    # Poll deltas describe the whole interval, never a single packet path.
    for event in chain(probes["slowest_wired_at_least_1s"], probes["slowest_mesh_at_least_1s"],
                       probes.get("mesh_losses", []), probes.get("wired_losses", [])):
        i = event["round"] // per_sample
        event["sample_bounds"] = [i, i + 1]
        # Console histories and health counters are polled separately.
        # Do not infer a packet identity from a shared interval.
        event["interval_frag_timeouts"] = {
            board: None if windows is None or windows[i] is None else
            dict(request=sum(e.kind == "r" for e in windows[i]), reply=sum(e.kind == "p" for e in windows[i]))
            for board, windows in fragments.items()}
        event["interval_ip"] = {board: ip[board][i] for board in PROFILES}
        event["interval_echo32"] = {board: echo[board][i] for board in PROFILES}
        event["interval_mesh"] = mesh_observations(echo, i, per_sample, losses or {})
        event["interval_mac"] = {board: mac[board][i] for board in PROFILES}
        event["interval_rcp"] = {board: radio[board][i] for board in PROFILES}
        event["interval_forwarding"] = {}
        for board in GATEWAYS:
            before, after = traces[board][1][i:i+2]
            event["interval_forwarding"][board] = dict(requests=after[0] - before[0],
                                                        replies=after[1] - before[1])
    if interval_deltas is not None:
        interval_deltas.update(ip=ip, mac=mac)
    if mesh_rtts is not None:
        mesh_rtts.extend(validated)
    if boundary is not None:
        # Keep network identities internal to the replay.
        boundary.update(first=start + timedelta(seconds=samples[0]),
                        last=start + timedelta(seconds=samples[-1]),
                        boards=health["boards"], traces=traces, control=control)
    return dict(mode=mode, build_profile=health["build_profile"], start=start.isoformat(), end=end.isoformat(),
                samples=len(samples), clocks=clocks, utc_span_margin_s=round(samples[-1] - samples[0] - span, 6),
                forwarding=totals, observed_span_s=samples[-1] - samples[0], probes=probes,
                rio64_delta=rio, neighbor_discovery=nd,
                frag_intervals_observed={board: sum(row is not None for row in windows or ())
                                         for board, windows in fragments.items()},
                echo32_intervals_observed={board: sum(row is not None for row in rows)
                                           for board, rows in echo.items()},
                mac_intervals_observed={board: sum(row is not None for row in rows)
                                        for board, rows in mac.items()},
                p4_usb_intervals_observed=health["boards"]["p4"]["usb_intervals_observed"],
                p4_usb_delta=(health["boards"]["p4"]["segments"][0]["usb_delta"]
                              if len(health["boards"]["p4"]["segments"]) == 1 else None),
                rcp_coverage_complete=health["rcp_coverage_complete"],
                rcp_intervals_observed=health["rcp_intervals_observed"],
                rcp_delta={board: row["segments"][0]["rcp_delta"] if len(row["segments"]) == 1 else None
                           for board, row in health["boards"].items()},
                diagnostic_only=progress or closed_loss or health["diagnostic_only"],
                health_issues=health["boards_with_issues"],
                passed=not (progress or closed_loss) and health["health_checks_passed"])


def transition(soak, followup, root, *, btmf=False, progress=False):
    # A standalone capture can start during boot. In a paired run even
    # the preamble of the second capture belongs to the observed handoff.
    for board in PROFILES:
        with (followup / (board + ".log")).open() as stream:
            for line in stream:
                if line.startswith("app_elf_sha256="):
                    break  # board_trace checks the rest of the capture.
                require(not BOOT_FAULT.match(line.lstrip()), f"{board}: boot, panic or UART fault at handoff")
    before, after = {}, {}
    first = report(soak, root, "soak", btmf=btmf, boundary=before)
    second = report(followup, root, "endurance", btmf=btmf, boundary=after, progress=progress)
    gap = check_handoff(first, second, before, after, progress=progress)
    idle, queue_events = {}, {}
    for board in PROFILES:
        queue_events[board] = queue_handoff_count(before["queues"].get(board), after["queues"].get(board),
                                                  MODES["soak"][1] + 30)
        idle[board] = handoff_count(before["fragments"].get(board), after["fragments"].get(board),
                                    MODES["soak"][1] + 30)
        # Reuse reset, watermark and counter checks across the boundary.
        # The idle gap itself has no scheduled traffic.
        with (soak / (board + ".log")).open() as left, (followup / (board + ".log")).open() as right:
            combined = endurance.summarize(chain(left, right), 1, MODES["soak"][1] + 30,
                                           expected_elf=before["boards"][board]["expected_elf"],
                                           require_stable_topology=True)
        require(not combined["issues"], f"{board}: discontinuous health at handoff")
    return dict(passed=not progress, diagnostic_only=progress, build_profile=first["build_profile"], unobserved_gap_s=gap,
                handoff_frag_timeouts=idle, handoff_queue_events=queue_events,
                mesh_sequences_continuous=mesh_sequences_continuous(before, after),
                soak=first, endurance=second)


def mesh_sequences_continuous(before, after):
    # OT shares its 16-bit sequence counter with other echo requests.
    # A jump in the unobserved interval is diagnostic only.
    return tuple((seq + 1) % 65536 for seq in before["last_seq"]) == after["first_seq"]


def check_handoff(first, second, before, after, *, progress=False):
    require(first["passed"], "completed soak must qualify")
    if progress:
        require(second["diagnostic_only"] and not second["health_issues"],
                "follow-up diagnostics require clean health")
    else:
        require(second["passed"], "completed endurance run must qualify")
    require(datetime.fromisoformat(first["end"]) <= datetime.fromisoformat(second["start"]),
            "overlapping runs")
    gap = (after["first"] - before["last"]).total_seconds()
    require(0 < gap <= MODES["soak"][1] + 30, "handoff exceeded sampling window")
    require(before["endpoints"] == after["endpoints"], "probe endpoints changed between runs")
    for board in PROFILES:
        old, new = (stage["traces"][board] for stage in (before, after))
        require(old[0] == new[0] and old[1][-1] == new[1][0],
                f"{board}: topology or forwarding changed between runs")
        left, right = (stage["control"][board] for stage in (before, after))
        require(left.keys() == right.keys(), f"{board}: control counter coverage changed at handoff")
        for name in left:
            require(all(a <= b for a, b in zip(left[name][1], right[name][0])),
                    f"{board}: {name} counter reset at handoff")
        a, b = (stage["boards"][board] for stage in (before, after))
        require(a["expected_elf"] == b["expected_elf"], f"{board}: changed firmware")
        prior = a["segments"][-1]
        elapsed = b["segments"][0]["start_s"] - prior["start_s"] - prior["sampled_s"]
        require(abs(elapsed - gap) <= 10, f"{board}: handoff clock mismatch")
    return gap


def diagnostic(directory, replay):
    # Board files are appended sequentially before the timeline sample.
    def samples():
        with (directory / "timeline.jsonl").open("rb") as stream:
            return sum(b'"sample"' in line and line.endswith(b"\n") for line in stream)

    count = samples()
    try:
        return replay()
    except ValueError:
        for _ in range(31):
            time.sleep(1)
            if samples() > count:
                break
        else:
            raise
    return replay()


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--btmf", action="store_true", help="use the isolated BTMF firmware ELFs for all boards")
    parser.add_argument("--progress", action="store_true",
                        help="diagnostic only, through the most recent completed health sample")
    parser.add_argument("--diagnose-loss", action="store_true",
                        help="include corroborated mesh timeouts in standalone --progress diagnostics")
    parser.add_argument("--diagnose-wired", action="store_true",
                        help="verify wired timeout evidence with --diagnose-loss or --closed-loss")
    parser.add_argument("--closed-loss", action="store_true",
                        help="diagnose a completed 48-hour soak with one mesh timeout or declared wired losses")
    parser.add_argument("--wait-sample", action="store_true",
                        help="with --progress, retry once if another sample closes within 31 seconds of a read error")
    parser.add_argument("--followed-by", type=Path, metavar="ENDURANCE_DIR",
                        help="check a completed soak and subsequent endurance run together. --progress applies to endurance only")
    args = parser.parse_args()
    if args.followed_by and args.mode != "soak":
        parser.error("--followed-by requires a completed soak")
    if args.closed_loss and (args.mode != "soak" or args.progress or args.followed_by):
        parser.error("--closed-loss requires a standalone completed soak")
    if args.diagnose_loss and (not args.progress or args.followed_by):
        parser.error("--diagnose-loss requires standalone --progress")
    if args.diagnose_wired and not (args.diagnose_loss or args.closed_loss):
        parser.error("--diagnose-wired requires --progress --diagnose-loss or --closed-loss")
    if args.wait_sample and not args.progress:
        parser.error("--wait-sample requires --progress")

    def replay():
        if args.followed_by:
            return transition(args.directory, args.followed_by, args.build_root, btmf=args.btmf,
                              progress=args.progress)
        return report(args.directory, args.build_root, args.mode, progress=args.progress, btmf=args.btmf,
                      diagnose_loss=args.diagnose_loss, closed_loss=args.closed_loss, diagnose_wired=args.diagnose_wired)

    try:
        result = diagnostic(args.followed_by or args.directory, replay) if args.wait_sample else replay()
    except OSError:
        parser.error("unreadable run evidence")
    except (UnicodeError, OverflowError):
        parser.error("invalid text encoding or timestamp")
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))
    return int(not result["passed"])


if __name__ == "__main__":
    sys.exit(main())
