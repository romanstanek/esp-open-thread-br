"""Collect an attended single-gateway cold start or replay its private transcript offline."""
import argparse
from datetime import datetime, timezone
from io import StringIO
from ipaddress import IPv6Address
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time

import cold_wire
from echo_coverage import check_echo_history
from echo_endpoints import require_routed_pair
from fleet_endurance import PROFILES
from handoff_peers import peer_build
from handoff_topology import parse_status
from power_survivor import CLOCK_ERROR, SECOND, check_records, selected
from restore_trial import check_commands, inactive_grants, require, snapshot, verify
from soak_probes import check_stamp, wired_pair
from soak_report import unique_fields


def rio_sample(row, status, health, data, returned):
    """Bound the board's esp_timer origin using this poll and its enclosing snapshot."""
    match = re.fullmatch(r"rio epoch=(0|[1-9][0-9]{0,9}) installed_us=([1-9][0-9]{0,18}) "
                         r"advertised_us=([1-9][0-9]{0,18}) now_us=([1-9][0-9]{0,18})(?:\r?\n)?",
                         row["reply"])
    require(match and data[2] == "armed", "missing or invalid startup RIO evidence")
    epoch, installed, advertised, now = map(int, match.groups())
    require(epoch < 2**32 and data[3][1] * 1000 <= min(installed, advertised)
            and max(installed, advertised) <= now < 2**63, "invalid startup RIO timing")
    require(now * 1000 <= row["end"][0] - returned + CLOCK_ERROR, "RIO clock predates power return")
    # Both command timestamps are host monotonic. Health truncates to
    # seconds, and routes were already installed by the first status.
    uptime = data[1]["t"]
    earliest = max(row["start"][1] - now * 1000,
                   health["start"][1] - (uptime + 1) * SECOND + 1)
    latest = min(row["end"][1] - now * 1000, health["end"][1] - uptime * SECOND,
                 status["end"][1] - installed * 1000)
    require(earliest <= latest + CLOCK_ERROR, "RIO and snapshot clocks disagree")
    return (epoch, installed, advertised), now, earliest, latest


def trial(directory, board, builds, pin, host, peer, event, *, delayed=False, rio=False, wire=None):
    require(wire is None or rio, "wire replay requires startup RIO evidence")
    host, peer = IPv6Address(host), IPv6Address(peer)
    require_routed_pair(host, peer)
    candidate = selected(builds, [board], pin)
    elf, flags = peer_build(builds, board, True)
    require(elf == candidate["app_elf_sha256"][board], "candidate changed")
    commands = ["lab status", "lab boot", "lab boot check"]
    if board == "p4":
        commands.append("lab usb")
    key = "p4_boot_id" if board == "p4" else "uart_boot_id"
    previous = None
    offset = None

    def read(command):
        nonlocal previous, offset
        row = event(command)
        check_records([row], [(board, command)], max_interval_ns=(18 if command == "ping6" else 3) * SECOND)
        if offset is None:
            offset = row["start"][0] - row["start"][1]
        for wall, mono in (row["start"], row["end"]):
            require(abs(wall - mono - offset) <= CLOCK_ERROR, "host clock changed")
            require(previous is None or (wall >= previous[0] and mono >= previous[1]), "overlapping observations")
            previous = wall, mono
        return row

    states = {}
    observations = []

    def sample(name):
        observe = rio and name != "before"
        sequence = commands + (["lab rio"] if observe else []) + ["lab health", "lab status"]
        rows = [read(command) for command in sequence]
        check_records(rows, [(board, cmd) for cmd in sequence])
        grants, records = [], []
        for row in (rows[0], rows[-1]):
            lines = row["reply"].strip().splitlines()
            check_commands(lines)
            grants.append(inactive_grants(lines))
            require(lines and lines[0].startswith("boot_restore=") and
                    sum("boot_restore=" in line for line in lines) == 1, "ambiguous restore record")
            records.append(lines[0])
        require(grants[0] == grants[1] and (name == "before" or not any(grants[0])),
                "unexpected grant activity")
        require(records[0] == records[1], "restore state changed during snapshot")
        status = states[name] = parse_status(rows[0]["reply"])
        require(status.ready and status == parse_status(rows[-1]["reply"]) and status.boot_id,
                "gateway changed during snapshot")
        require(rows[2]["reply"].strip() == "boot_check=match", "unverified live profile")
        path = directory / (name + ".log")
        path.write_text("".join(row["reply"].strip() + "\n" for row in rows[:-1] if row["command"] != "lab rio"))
        data = snapshot(path, board, flags, elf, post_boot=name != "before", require_boot_check=True)
        require(data[1].get("mac") and "rcp" in data[1], "missing radio counters")
        require(host in data[4][0] and peer in data[4][1], "endpoints outside active routes")
        if data[3] is not None:
            # Both firmware readings use esp_timer. Restore had finished by
            # the first status reply, and uptime is floored to whole seconds.
            # Allow 100 ms for clock disagreement across this short bracket.
            minimum_gap = rows[-2]["start"][1] - rows[0]["end"][1]
            require(data[3][1] * 1_000_000 + minimum_gap < (data[1]["t"] + 1) * SECOND + CLOCK_ERROR,
                    "restore and health clocks disagree")
        if name == "ready":
            require(data[2] == "armed" and data[3][1] * 1_000_000 <=
                    rows[0]["end"][0] - power["return_ns"] + CLOCK_ERROR,
                    "restore not finished by first ready status")
        if observe:
            sample_clock = rio_sample(rows[-3], rows[0], rows[-2], data, power["return_ns"])
            observations.append((*sample_clock, rows[-3]["end"][0]))
        return data, rows[-2]

    before, _ = sample("before")
    check_echo_history([before[1]], board, elf, builds, True)
    # Power edges are supplied by the attending operator's instrument.
    # The callback can wait for the board to enumerate and become ready.
    power = event("power")
    fields = {"cut_ns", "return_ns"}
    if delayed:
        fields.add("link_down_ns")
    require(isinstance(power, dict) and power.keys() == fields and
            all(type(t) is int for t in power.values()) and previous[0] <= power["cut_ns"] < power["return_ns"],
            "invalid power edges")
    require(power["cut_ns"] - previous[0] <= 3 * SECOND, "stale pre-cut snapshot")
    previous = power["return_ns"], previous[1]
    if delayed:
        require(power["cut_ns"] <= power["link_down_ns"] < power["return_ns"],
                "missing carrier loss during power cut")
        pending = read("lab status")
        waiting = parse_status(pending["reply"])
        lines = pending["reply"].strip().splitlines()
        check_commands(lines)
        # Firmware omits infra_status() until the worker has entered AUTO.
        require(lines[0] == "boot_restore=pending" and
                sum("boot_restore=" in line for line in lines) == 1 and
                not any(line.startswith(("automatic routes", "Route update failures=", "withdrawal_ra="))
                        for line in lines) and not waiting.enabled and not any(waiting.counters) and
                not any(inactive_grants(lines)), "expected pending restore with forwarding off")
        require(waiting.configuration == states["before"].configuration and waiting.boot_id and
                waiting.boot_id != states["before"].boot_id, "wrong pending boot or gateway")
        edge = event("carrier")
        require(isinstance(edge, dict) and edge.keys() == {"link_up_ns"} and
                type(edge["link_up_ns"]) is int and pending["end"][0] < edge["link_up_ns"],
                "missing carrier return after pending status")
        previous = edge["link_up_ns"], previous[1]
    ready, first = sample("ready")
    check_echo_history([ready[1]], board, elf, builds, True)
    require(ready[1]["reset"] == "poweron" and
            ready[1][key] != before[1][key] and ready[1]["t"] < before[1]["t"] and
            not any(ready[1]["rcp"].values()) and not any(ready[1].get("usb", ())) and
            ready[4] == before[4] and all(ready[0][k] == before[0][k] for k in
            ("next_boot", "channel", "radio_version_sha256")), "unexpected restart or configuration")
    elapsed = first["end"][0] - power["return_ns"]
    require(ready[1]["t"] * SECOND <= elapsed + CLOCK_ERROR, "uptime predates power return")
    timing = {}
    if delayed:
        require(states["ready"].boot_id == waiting.boot_id and (ready[3][3] or ready[3][5]),
                "missing same-boot Ethernet wait")
        # The health reading truncates to seconds. Even the latest possible
        # start of this boot must allow the worker to finish after link-up.
        latest_boot = min(pending["end"][0], first["end"][0] - ready[1]["t"] * SECOND)
        if rio:
            # The microsecond clock can rule out a link return that
            # appeared plausible with whole-second health readings.
            latest_boot = min(latest_boot, observations[0][3] + offset)
        require(latest_boot + CLOCK_ERROR >= first["start"][0] - (ready[1]["t"] + 1) * SECOND,
                "pending status predates boot")
        up = edge["link_up_ns"]
        require(latest_boot + (ready[3][1] + 1) * 1_000_000 + CLOCK_ERROR >= up,
                "restore finished before carrier return")
        timing = dict(return_to_link_ns=up - power["return_ns"],
                      link_to_ready_health_ns=first["end"][0] - up)
    probe = read("ping6")
    start, end = (datetime.fromtimestamp(probe[k][0] / SECOND, timezone.utc) for k in ("start", "end"))
    source, target, _, rtts, _ = wired_pair(StringIO(probe["reply"]), 8, set(), end, start)
    require((source, target) == (host, peer), "unexpected probe endpoints")
    (directory / "wired.txt").write_text(probe["reply"])
    after, last = sample("after")
    check_echo_history([ready[1], after[1]], board, elf, builds, True)
    if rio:
        start_pair, start_us, low, high, rio_end = observations[0]
        end_pair, end_us, low_end, high_end, _ = observations[1]
        require(start_pair == end_pair, "startup RIO changed during probes")
        require(end_us > start_us and max(low, low_end) <= min(high, high_end) + CLOCK_ERROR,
                "inconsistent startup RIO clocks")
        _, installed, advertised = start_pair
        timing["rio"] = dict(installed_us=installed, advertised_us=advertised,
                             gap_us=installed - advertised, ready_now_us=start_us, after_now_us=end_us)
    # Health reports whole seconds. Its reading can occur anywhere inside the command.
    gap = (after[1]["t"] - ready[1]["t"]) * SECOND
    require(last["start"][1] - first["end"][1] - SECOND < gap <
            last["end"][1] - first["start"][1] + SECOND, "health clocks disagree")
    result = verify(directory, board, flags, elf, require_uart_id=board != "p4",
                    require_p4_id=board == "p4", require_boot_check=True)
    if wire is not None:
        require(installed <= advertised, "startup RIO preceded route installation")
        # Both polls constrain one boot origin. Translate the common
        # monotonic bounds into wall time once, allowing clock drift.
        shift = offset + advertised * 1000
        earliest = max(up if delayed else power["return_ns"], max(low, low_end) + shift - CLOCK_ERROR)
        latest = min(rio_end, min(high, high_end) + shift + CLOCK_ERROR)
        require(earliest <= latest, "impossible startup RIO window")
        # wired_pair validated both lines. Index by sequence even if a
        # timeout caused the replies to arrive in reverse order.
        replies = {}
        for stamp, seq, hop in re.findall(r"^(\S+) .* icmp_seq=([01]) hlim=(\d+) ", probe["reply"], re.M):
            at = check_stamp(stamp, end)
            replies[int(seq)] = (int(at.timestamp()) * SECOND + at.microsecond * 1000, int(hop))
        timing["wire"] = cold_wire.inspect(
            wire["stream"], host, peer, wire["client_mac"], wire["gateway_mac"], wire["router"],
            cut_ns=power["cut_ns"], return_ns=power["return_ns"], earliest_ns=earliest, latest_ns=latest,
            ping_start_ns=probe["start"][0], ping_end_ns=probe["end"][0],
            rtts_ns=[round(ms * 1_000_000) for ms in rtts], uncertainty_ns=wire["uncertainty_ns"],
            reply_ns=[replies[i][0] for i in range(2)], reply_order=tuple(replies),
            hops=[replies[i][1] for i in range(2)],
            link_up_ns=up if delayed else None)
        if "routes" in wire or "events" in wire:
            from cold_learning import analyze

            # Use the interval constrained by both echoes and the RIO.
            # The raw tap timestamp alone cannot order a nearby route add.
            returned = power["return_ns"]
            timing["learning"] = analyze(
                wire["routes"], wire["events"], peer, wire["router"],
                cut_ns=power["cut_ns"], return_ns=returned,
                rio_lower_ns=returned + timing["wire"]["return_to_first_rio_lower_ns"],
                rio_upper_ns=returned + timing["wire"]["return_to_first_rio_upper_ns"],
                ping_start_ns=probe["start"][0], ping_end_ns=probe["end"][0])
    require(selected(builds, [board], pin) == candidate, "candidate changed during trial")
    return dict(result, candidate=candidate, channel=ready[0]["channel"], delayed=delayed, **timing,
                power_off_ns=power["return_ns"] - power["cut_ns"],
                return_to_ready_health_ns=elapsed)


def collect(path, board, builds, pin, host, peer, *, exchange, power, ping, clock=time, carrier=None, rio=False):
    """Collect one attended cycle. Optional carrier(board) records delayed link return."""
    require(carrier is None or callable(carrier), "invalid carrier callback")
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        def event(command):
            if command == "power":
                row = power(board)
            elif command == "carrier":
                row = carrier(board)
            else:
                start = [clock.time_ns(), clock.monotonic_ns()]
                reply = ping(host, peer) if command == "ping6" else exchange(board, command)
                row = dict(board=board, command=command, reply=reply, start=start,
                           end=[clock.time_ns(), clock.monotonic_ns()])
            print(json.dumps(row), file=stream, flush=True)
            return row
        with TemporaryDirectory() as tmp:
            return trial(Path(tmp), board, builds, pin, host, peer, event, delayed=carrier is not None, rio=rio)


def review_window(path, board, builds, pin, host, peer, *, delayed=False, rio=False, wire=None):
    """Keep the private wall-clock bounds from the same records that passed trial."""
    polls = []
    with path.open() as stream, TemporaryDirectory() as tmp:
        def event(command):
            row = json.loads(stream.readline(), object_pairs_hook=unique_fields)
            if command not in ("power", "carrier"):
                polls.append(row)
            return row
        report = trial(Path(tmp), board, builds, pin, host, peer, event, delayed=delayed, rio=rio, wire=wire)
        require(not stream.read(1), "extra observations")
        return report, (polls[0]["start"][0], polls[-1]["end"][0])


def review(path, board, builds, pin, host, peer, *, delayed=False, rio=False):
    return review_window(path, board, builds, pin, host, peer, delayed=delayed, rio=rio)[0]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("board", choices=PROFILES)
    parser.add_argument("path", type=Path)
    parser.add_argument("--build-root", required=True, type=Path)
    parser.add_argument("--report-sha256", required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--peer", required=True)
    parser.add_argument("--delayed", action="store_true", help="require witnessed delayed Ethernet carrier")
    parser.add_argument("--rio", action="store_true", help="require local startup RIO observations")
    args = parser.parse_args()
    try:
        print(json.dumps(review(args.path, args.board, args.build_root, args.report_sha256,
                                args.host, args.peer, delayed=args.delayed, rio=args.rio), sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError):
        parser.error("check the cold-start transcript, endpoints and selected fleet")
