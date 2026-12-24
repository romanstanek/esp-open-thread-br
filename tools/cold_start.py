"""Collect an attended single-gateway cold start or replay its private transcript offline."""
import argparse
from datetime import datetime, timezone
from io import StringIO
from ipaddress import IPv6Address
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from echo_endpoints import require_routed_pair
from fleet_endurance import PROFILES
from handoff_peers import peer_build
from handoff_topology import parse_status
from power_survivor import CLOCK_ERROR, SECOND, check_records, selected
from restore_trial import check_commands, inactive_grants, require, snapshot, verify
from soak_probes import wired_pair
from soak_report import unique_fields


def trial(directory, board, builds, pin, host, peer, event):
    host, peer = IPv6Address(host), IPv6Address(peer)
    require_routed_pair(host, peer)
    candidate = selected(builds, [board], pin)
    elf, flags = peer_build(builds, board, True)
    require(elf == candidate["app_elf_sha256"][board], "candidate changed")
    commands = ["lab status", "lab boot", "lab boot check"]
    if board == "p4":
        commands.append("lab usb")
    commands += ["lab health", "lab status"]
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

    def sample(name):
        rows = [read(command) for command in commands]
        check_records(rows, [(board, cmd) for cmd in commands])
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
        status = parse_status(rows[0]["reply"])
        require(status.ready and status == parse_status(rows[-1]["reply"]) and status.boot_id,
                "gateway changed during snapshot")
        require(rows[2]["reply"].strip() == "boot_check=match", "unverified live profile")
        path = directory / (name + ".log")
        path.write_text("".join(row["reply"].strip() + "\n" for row in rows[:-1]))
        data = snapshot(path, board, flags, elf, post_boot=name != "before", require_boot_check=True)
        require(data[1].get("mac") and "rcp" in data[1], "missing radio counters")
        require(host in data[4][0] and peer in data[4][1], "endpoints outside active routes")
        if name == "ready":
            require(data[2] == "armed" and data[3][1] * 1_000_000 <=
                    rows[0]["end"][0] - power["return_ns"] + CLOCK_ERROR,
                    "restore not finished by first ready status")
        return data, rows[-2]

    before, _ = sample("before")
    # Power edges are supplied by the attending operator's instrument.
    # The callback can wait for the board to enumerate and become ready.
    power = event("power")
    require(isinstance(power, dict) and power.keys() == {"cut_ns", "return_ns"} and
            all(type(t) is int for t in power.values()) and previous[0] <= power["cut_ns"] < power["return_ns"],
            "invalid power edges")
    require(power["cut_ns"] - previous[0] <= 3 * SECOND, "stale pre-cut snapshot")
    previous = power["return_ns"], previous[1]
    ready, first = sample("ready")
    require(ready[1]["reset"] == "poweron" and
            ready[1][key] != before[1][key] and ready[1]["t"] < before[1]["t"] and
            not any(ready[1]["rcp"].values()) and not any(ready[1].get("usb", ())) and
            ready[4] == before[4] and all(ready[0][k] == before[0][k] for k in
            ("next_boot", "channel", "radio_version_sha256")), "unexpected restart or configuration")
    elapsed = first["end"][0] - power["return_ns"]
    require(ready[1]["t"] * SECOND <= elapsed + CLOCK_ERROR, "uptime predates power return")
    probe = read("ping6")
    start, end = (datetime.fromtimestamp(probe[k][0] / SECOND, timezone.utc) for k in ("start", "end"))
    source, target, *_ = wired_pair(StringIO(probe["reply"]), 8, set(), end, start)
    require((source, target) == (host, peer), "unexpected probe endpoints")
    (directory / "wired.txt").write_text(probe["reply"])
    after, last = sample("after")
    # Health reports whole seconds. Its reading can occur anywhere inside the command.
    gap = (after[1]["t"] - ready[1]["t"]) * SECOND
    require(last["start"][1] - first["end"][1] - SECOND < gap <
            last["end"][1] - first["start"][1] + SECOND, "health clocks disagree")
    result = verify(directory, board, flags, elf, require_uart_id=board != "p4",
                    require_p4_id=board == "p4", require_boot_check=True)
    require(selected(builds, [board], pin) == candidate, "candidate changed during trial")
    return dict(result, candidate=candidate, power_off_ns=power["return_ns"] - power["cut_ns"],
                return_to_ready_health_ns=elapsed)


def collect(path, board, builds, pin, host, peer, *, exchange, power, ping, clock=time):
    """Exclusive console owner supplies read-only exchange, attended power markers and ping6."""
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        def event(command):
            if command == "power":
                row = power(board)
            else:
                start = [clock.time_ns(), clock.monotonic_ns()]
                reply = ping(host, peer) if command == "ping6" else exchange(board, command)
                row = dict(board=board, command=command, reply=reply, start=start,
                           end=[clock.time_ns(), clock.monotonic_ns()])
            print(json.dumps(row), file=stream, flush=True)
            return row
        with TemporaryDirectory() as tmp:
            return trial(Path(tmp), board, builds, pin, host, peer, event)


def review_window(path, board, builds, pin, host, peer):
    """Keep the private wall-clock bounds from the same records that passed trial."""
    polls = []
    with path.open() as stream, TemporaryDirectory() as tmp:
        def event(command):
            row = json.loads(stream.readline(), object_pairs_hook=unique_fields)
            if command != "power":
                polls.append(row)
            return row
        report = trial(Path(tmp), board, builds, pin, host, peer, event)
        require(not stream.read(1), "extra observations")
        return report, (polls[0]["start"][0], polls[-1]["end"][0])


def review(path, board, builds, pin, host, peer):
    return review_window(path, board, builds, pin, host, peer)[0]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("board", choices=PROFILES)
    parser.add_argument("path", type=Path)
    parser.add_argument("--build-root", required=True, type=Path)
    parser.add_argument("--report-sha256", required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--peer", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(review(args.path, args.board, args.build_root, args.report_sha256,
                                args.host, args.peer), sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError):
        parser.error("check the cold-start transcript, endpoints and selected fleet")
