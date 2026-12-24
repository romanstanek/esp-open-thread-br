"""Read-only console sampling for a shared-prefix Ethernet cable trial.

The exclusive console owner supplies exchange and an external readiness
callback. This module never opens a device or changes routing.
"""
from bisect import bisect_left, bisect_right
from ipaddress import IPv6Network
import json
import os
import re
import time

from echo_coverage import check_echo_history, mac_errors
from echo_endpoints import require_routed_pair
from fleet_endurance import HOST_LINKS
from handoff_peers import boot_capable, qualified_candidate
from handoff_topology import parse_status
from mdns_wire import require
from power_survivor import CLOCK_ERROR, HEALTH, SECOND, STATUS, check_records
from restore_trial import check_commands
from return_routers import health
from soak_report import unique_fields


BR = "ot br state"
SETTINGS = ("lab boot", "ot br omrconfig", "ot br routeprf", "ot br rioprf")
BRACKET = 2 * (len(SETTINGS) + 3)
RESTORE = re.compile(r"boot_restore=(?:armed|unarmed) started_ms=\d+ finished_ms=\d+ role_waits=\d+ "
                     r"link_waits=\d+ role_retries=\d+ link_retries=\d+")


def selection(boards, builds, pin):
    require(len(boards) == 2 and len(set(boards)) == 2 and all(b in HOST_LINKS for b in boards),
            "expected distinct gateways")
    candidate = qualified_candidate(builds, pin)
    require(all(boot_capable(builds, b, True) for b in boards), "cable evidence requires boot IDs")
    return candidate


def status(row, candidate):
    board, text = row["board"], row["reply"]
    lines = [line.strip() for line in text.splitlines()]
    check_commands(lines)
    require(lines and RESTORE.fullmatch(lines[0]) and text.count("boot_restore=") == 1,
            "missing completed boot record")
    state = parse_status(text)
    require(state.elf == candidate["app_elf_sha256"][board] and state.host == HOST_LINKS[board]
            and state.boot_id and state.enabled, "wrong image, transport or disabled forwarding")
    require(lines.count("Route update failures=0") == 1, "missing route counters")
    inactive = [line for line in lines if line.startswith("automatic routes inactive")]
    require(inactive == ([] if state.ready else ["automatic routes inactive"]), "ambiguous route state")
    withdrawal = [line for line in lines if line.startswith("withdrawal_ra=")]
    require(withdrawal == ["withdrawal_ra=none cleanup=none"], "unexpected withdrawal")
    return state


def running(row):
    lines = [line.strip() for line in row["reply"].splitlines() if line.strip()]
    require(lines in (["running", "Done"], ["stopped", "Done"]), "manager disabled or unavailable")
    return lines[0] == "running"


def cycle(boards):
    return [(board, cmd) for board in boards for cmd in (STATUS, BR)]


def plan(boards, middle):
    pair = cycle(boards)
    checks = [(b, HEALTH) for b in boards]
    settings = [(board, cmd) for board in boards for cmd in SETTINGS]
    return pair + settings + checks + pair * middle + checks + settings + pair


def preferences(rows, network):
    result = []
    for row in rows:
        command = row["command"]
        if command not in SETTINGS:
            continue
        lines = [line.strip() for line in row["reply"].splitlines() if line.strip()]
        if command == "lab boot":
            require(len(lines) == 1 and re.fullmatch(
                r"Next boot: (?:idle|automatic, OMR=(?:custom|auto) RIO=(?:low|med|high|auto) "
                r"\(requires matching dataset\))", lines[0]), "unknown boot preference")
        else:
            require(len(lines) == 2 and lines[1] == "Done", "missing route preference")
            if command == "ot br omrconfig":
                match = re.fullmatch(r"custom \(([^% ]+/64), prf:(low|med|high)\)", lines[0])
                require(lines[0] == "auto" or (match and IPv6Network(match[1]) == network),
                        "unexpected OMR configuration")
            else:
                require(lines[0] in ("low", "med", "high"), "unknown preference")
        result.append(lines[0])
    return result


def opening(rows, boards, candidate, host, peer, builds):
    require_routed_pair(host, peer)
    check_records(rows, plan(boards, 0)[:BRACKET])
    a, b = [status(row, candidate) for row in rows[:4:2]]
    require(running(rows[1]) and running(rows[3]), "manager not running at opening")
    require(a.ready and a.routes == b.routes and host in a.routes[0] and peer in a.routes[1]
            and a.partition == b.partition and a.channel == b.channel == 20 and a.locator != b.locator
            and (a.role, b.role) != ("leader", "leader"), "invalid initial route or topology")
    preferences(rows, a.routes[1])
    for row, state in zip(rows[-2:], (a, b)):
        samples, _ = health([row], row["board"], state.elf, state.role)
        check_echo_history(samples, row["board"], state.elf, builds, True)


def collect(path, boards, builds, pin, host, peer, duration_s, *, exchange, ready, clock=time):
    """Signal readiness after checking the pair. The owner controls probes and fault timing."""
    require(type(duration_s) is int and 0 < duration_s <= 86400 and callable(ready), "invalid sampling plan")
    candidate = selection(boards, builds, pin)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        def read(board, command):
            start = [clock.time_ns(), clock.monotonic_ns()]
            reply = exchange(board, command)
            row = dict(board=board, command=command, reply=reply, start=start,
                       end=[clock.time_ns(), clock.monotonic_ns()])
            print(json.dumps(row), file=out, flush=True)
            return row

        commands = plan(boards, 0)
        opening([read(*cmd) for cmd in commands[:BRACKET]], boards, candidate, host, peer, builds)
        deadline = clock.monotonic_ns() + duration_s * SECOND
        ready()
        while clock.monotonic_ns() < deadline:
            for cmd in cycle(boards):
                read(*cmd)
            clock.sleep(0.5)
        for cmd in commands[BRACKET:]:
            read(*cmd)


def check_traffic(polls, states, path, origin, probes, down, up):
    """Board admissions precede Ethernet replies. Bound each snapshot, even with late returns."""
    sent, answered, received, possible = [], [], [], []
    for p in probes:
        stamp = origin + p["sent_ns"]
        if p["request"] == "old" and down < stamp < up:
            continue
        # An admitted reply may be lost before reaching the tap. Its
        # return gateway can differ from the original ingress gateway.
        if p["reply"] in (None, path):
            possible.append(stamp)
        if p["request"] == path:
            sent.append(stamp)
            if p["reply"] is not None:
                answered.append(stamp + p["rtt_ns"])
        if p["reply"] == path:
            received.append(stamp + p["rtt_ns"])
    answered.sort()
    received.sort()
    for poll, state in zip(polls, states):
        start, end = poll["start"][0] - CLOCK_ERROR, poll["end"][0] + CLOCK_ERROR
        requests = state.requests - states[0].requests
        replies = state.replies - states[0].replies
        require(bisect_left(answered, start) <= requests <= bisect_right(sent, end)
                and bisect_left(received, start) <= replies <= bisect_right(possible, end),
                "tap and forwarding counters disagree")
    return requests, replies, states[-1].denied - states[0].denied


def review(lines, boards, builds, pin, host, peer, origin, probes, down, up, uncertainty):
    """Join both console histories to a verified continuous tap train."""
    candidate = selection(boards, builds, pin)
    rows = [json.loads(line, object_pairs_hook=unique_fields) for line in lines]
    require(len(rows) >= 2 * BRACKET + 8 and len(rows) % 4 == 0, "incomplete cable observations")
    check_records(rows, plan(boards, (len(rows) - 2 * BRACKET) // 4))
    opening(rows[:BRACKET], boards, candidate, host, peer, builds)
    network = IPv6Network((peer, 64), strict=False)
    require(preferences(rows[:BRACKET], network) == preferences(rows[-BRACKET:], network),
            "boot or route preference changed")
    last = origin + max(p["sent_ns"] + (p["rtt_ns"] or 0) for p in probes)
    require(rows[BRACKET-1]["end"][0] + CLOCK_ERROR < origin and last + CLOCK_ERROR < rows[-BRACKET]["start"][0],
            "console health does not bracket tap")
    margin = uncertainty + CLOCK_ERROR
    result = {}
    for i, board in enumerate(boards):
        polls = [row for row in rows if row["board"] == board and row["command"] == STATUS]
        managers = [row for row in rows if row["board"] == board and row["command"] == BR]
        initial = status(polls[0], candidate)
        boot = polls[0]["reply"].splitlines()[0]
        states = [initial]
        inactive = []
        restored = False
        stopped = []
        resumed = False
        for poll, manager in zip(polls[1:], managers[1:]):
            state = status(poll, candidate)
            require(poll["reply"].splitlines()[0] == boot, "boot restore record changed")
            if running(manager):
                if stopped:
                    require(manager["end"][0] > up - margin, "premature manager return")
                    resumed = True
            else:
                require(i == 0 and not resumed and manager["end"][0] > down - margin, "unexpected manager stop")
                stopped.append(manager)
            require(state.router == initial.router, "gateway identity or withdrawal changed")
            require(all(x <= y for x, y in zip(states[-1].counters, state.counters)), "counter reset")
            if not state.ready:
                require(i == 0 and not restored and poll["end"][0] > down - margin, "unexpected inactive routes")
                inactive.append((poll, manager))
            else:
                require(state.routes == initial.routes, "shared prefix changed")
                if inactive:
                    require(poll["end"][0] > up - margin, "premature restoration")
                    restored = True
            states.append(state)
        if i == 0:
            inside = [(p, m) for p, m in inactive if not running(m) and
                      down + margin < p["start"][0] and m["end"][0] < up - margin]
            require(restored and resumed and len(inside) >= 2, "missing route loss or restoration")
            left, right = inside[0][1]["end"][0] + CLOCK_ERROR, inside[-1][0]["start"][0] - CLOCK_ERROR
            require(any(p["request"] == p["reply"] == "new" and p["rtt_ns"] < SECOND and
                        left < origin + p["sent_ns"] and origin + p["sent_ns"] + p["rtt_ns"] < right
                        for p in probes), "inactive polls do not bracket survivor delivery")

        first, final = rows[BRACKET-2+i], rows[-BRACKET+i]
        samples, report = health([first, final], board, initial.elf, initial.role)
        check_echo_history(samples, board, initial.elf, builds, True)
        require(samples[0]["code"] == samples[1]["code"] and samples[0]["reset"] == samples[1]["reset"],
                "reset reason changed")
        elapsed = samples[1]["t"] - samples[0]["t"]
        require(final["start"][1] - first["end"][1] - SECOND < elapsed * SECOND <
                final["end"][1] - first["start"][1] + SECOND, "board uptime disagrees with collector")
        delta = report["segments"][0]["counter_delta"]
        requests, replies, denied = check_traffic(polls, states, ("old", "new")[i], origin, probes, down, up)
        require(requests <= delta["ip_tx_ok"] + delta["ip_tx_err"] and replies <= delta["ip_rx_ok"],
                "insufficient Thread traffic")
        result[board] = dict(status_polls=len(polls), inactive_polls=len(inactive), stopped_polls=len(stopped),
                             uptime_span_s=elapsed, mac_errors=mac_errors(report),
                             boot_id_checked=True, requests=requests, replies=replies, denied=denied,
                             ip_tx_errors=delta["ip_tx_err"], ip_rx_errors=delta["ip_rx_err"])
    require(sum(r["replies"] for r in result.values()) <= sum(r["requests"] for r in result.values()),
            "excess reply admissions")
    require(qualified_candidate(builds, pin) == candidate, "candidate changed during replay")
    return dict(candidate=candidate, pulled=boards[0], survivor=boards[1], preferences_unchanged=True, boards=result)
