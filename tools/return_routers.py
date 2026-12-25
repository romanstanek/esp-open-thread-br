"""Read-only console brackets for a returning router and its surviving leader."""
import json
import os
import re
import time

from echo_coverage import check_echo_history, mac_errors
from endurance import IP, SECTIONS, USB_COUNTERS, ip_delta, snapshots, summarize
from fleet_endurance import PROFILES
from handoff_peers import boot_capable, peer_build
from handoff_topology import parse_status
from mdns_wire import require
from power_survivor import CLOCK_ERROR, ELECTION, HEALTH, SECOND, STATUS, ordered
from restore_trial import check_commands
from soak_report import unique_fields
from verify import parse_uart_status, parse_usb_status


def plan(boards):
    a, b = boards
    require(a != b and a in PROFILES and b in PROFILES, "invalid router pair")
    return ((b, STATUS), (b, HEALTH), (b, HEALTH), (a, STATUS), (a, HEALTH), (b, STATUS))


def collect(path, boards, exchange, duration_s, *, clock=time):
    """Use an existing bounded console owner. Return power and probes are external."""
    commands = plan(boards)
    require(type(duration_s) is int and duration_s > 0, "invalid poll duration")
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        for i, (board, command) in enumerate(commands):
            if i == 2:
                clock.sleep(duration_s)
            start = [clock.time_ns(), clock.monotonic_ns()]
            reply = exchange(board, command)
            end = [clock.time_ns(), clock.monotonic_ns()]
            print(json.dumps(dict(board=board, command=command, start=start, end=end, reply=reply)),
                  file=out, flush=True)


def poll_bounds(rows, boards, prior):
    commands = plan(boards)
    require(len(rows) == len(commands), "missing return polls")
    previous = prior[-1]["end"]
    wall, mono = prior[0]["start"]
    for i, (row, (board, command)) in enumerate(zip(rows, commands)):
        require(isinstance(row, dict) and row.keys() == {"board", "command", "start", "end", "reply"}
                and row["board"] == board and row["command"] == command and isinstance(row["reply"], str),
                "unexpected return poll")
        for finish, pair in enumerate((row["start"], row["end"])):
            require(type(pair) is list and len(pair) == 2 and all(type(n) is int and n > 0 for n in pair),
                    "invalid poll clocks")
            # The gap between files and the traffic window have no console polls.
            for new, old in zip(pair, previous):
                require(new - old >= finish and (new - old <= 3 * SECOND or (not finish and i in (0, 2))),
                        "overlap or gap in console observations")
            require(abs(pair[0] - pair[1] - (wall - mono)) <= CLOCK_ERROR, "poll clock changed")
            previous = pair
    return rows[1]["end"][0] + CLOCK_ERROR, rows[2]["start"][0] - CLOCK_ERROR


def health(rows, board, elf, role):
    lines = ["app_elf_sha256=" + elf]
    for row in rows:
        block = row["reply"].splitlines()
        require(tuple(line.partition(" ")[0] for line in block) == SECTIONS, "incomplete health poll")
        lines.extend(block)
        lines.append(lines[0])
    samples = list(snapshots(lines, expected_elf=elf))
    require(all(s.get("role") == role for s in samples), "health role mismatch")
    require(all("rcp" in s and (board != "p4" or "usb_transport" in s) for s in samples),
            "missing transport counters")
    report = summarize(lines, 1, 86400, expected_elf=elf, require_stable_topology=True)
    allowed = {"insufficient_span"} if len(rows) == 1 else {"ip_errors_increased"}
    require(report["task_profile"] == PROFILES[board] and report["sample_uptime_checked"]
            and len(report["segments"]) == 1 and not set(report["issues"]) - allowed,
            "return health discontinuity")
    return samples, report


def restore_ms(text, sample, flags):
    lines = text.splitlines()
    match = re.fullmatch(r"boot_restore=armed started_ms=([0-9]+) finished_ms=([0-9]+)"
                         r" role_waits=([0-9]+) link_waits=([0-9]+)"
                         r" role_retries=([0-9]+) link_retries=([0-9]+)", lines[0])
    require(match and text.count("boot_restore=") == 1, "missing automatic restore")
    start, end, *counts = map(int, match.groups())
    require(start <= end < (sample["t"] + 1) * 1000 and max(counts) < 2**32, "invalid restore clock")
    # Match restore_trial's allowance of one early scheduler tick per delay.
    hz = int(flags.get("FREERTOS_HZ", 100))
    ticks = sum(counts) * (hz - 1) + counts[3] * 60 * max(0, hz // 10 - 1)
    require(hz > 0 and (end - start + 1) * hz > ticks * 1000, "restore waits exceed elapsed time")
    require(sample["reset"] == "poweron" and sample["code"] == 1 and sample["stack"]["infra"] is not None
            and not any(sample.get("rcp", {}).values())
            and not any(sample.get("usb_transport", {}).get(k) for k in USB_COUNTERS),
            "unexpected return reset or radio fault")
    return end


def review(lines, boards, builds, btmf, host, peer, return_ns, prior_lines, *, first_positive_ns=None, first_tx_ns=None):
    """Use an already verified power_survivor log. Return private bounds and anonymous findings."""
    a, b = boards
    prior = [json.loads(line, object_pairs_hook=unique_fields) for line in prior_lines]
    ordered(prior, boards)
    rows = [json.loads(line, object_pairs_hook=unique_fields) for line in lines]
    before, after = poll_bounds(rows, boards, prior)
    require(type(return_ns) is int and before < return_ns < after, "return outside console bounds")
    expected = {board: peer_build(builds, board, btmf) for board in boards}
    capable = {board: boot_capable(builds, board, btmf) for board in boards}

    def status(row):
        check_commands(row["reply"].splitlines())
        state = parse_status(row["reply"])
        require((state.boot_id is not None) == capable[row["board"]], "return boot ID disagrees with build")
        elf, flags = expected[row["board"]]
        parse = parse_usb_status if row["board"] == "p4" else parse_uart_status
        identity = f"{state.host} role={state.role} channel={state.channel} rcp={state.radio}"
        require(state.elf == elf and parse(identity, flags) == (state.role, state.channel, state.radio),
                "wrong return build")
        require(state.ready and host in state.routes[0] and peer in state.routes[1], "lost shared routes")
        return state

    original, leader = status(prior[0]), status(prior[-1])
    first, returned, last = status(rows[0]), status(rows[3]), status(rows[5])
    # B must retain its boot through promotion, the gap and both return
    # polls. Only A undergoes a cold start, so its boot ID must change.
    require(all(status(row).boot_id == leader.boot_id for row in prior[1:-1] if row["command"] == STATUS)
            and leader.boot_id == first.boot_id == last.boot_id, "survivor boot changed")
    require(not capable[a] or original.boot_id != returned.boot_id, "returning boot ID unchanged")
    require(leader.role == "leader" and leader.router == first.router == last.router
            and returned.role == "router" and returned.partition == leader.partition
            and returned.locator != leader.locator and returned.configuration == original.configuration
            and returned.routes == first.routes == last.routes == leader.routes == original.routes,
            "return identity changed")
    require(all(x <= y <= z for x, y, z in zip(leader.counters, first.counters, last.counters)),
            "survivor counters reset")
    elections = [ELECTION["parse_snapshots"](r["reply"].splitlines(), count=1)[0]
                 for r in (prior[-1], rows[0], rows[5])]
    require(elections[0] == elections[1] == elections[2], "unexpected election activity")
    fresh, = ELECTION["parse_snapshots"](rows[3]["reply"].splitlines(), count=1)
    require(not any(fresh.values()), "returning router had a separate election")

    polls = [prior[-2], rows[1], rows[2]]
    samples, report = health(polls, b, leader.elf, "leader")
    check_echo_history(samples, b, leader.elf, builds, btmf)
    for i, j in ((0, 1), (1, 2), (0, 2)):
        elapsed = (samples[j]["t"] - samples[i]["t"]) * SECOND
        require(polls[j]["start"][1] - polls[i]["end"][1] - SECOND < elapsed <
                polls[j]["end"][1] - polls[i]["start"][1] + SECOND, "survivor uptime mismatch")
    delta = report["segments"][0]["counter_delta"]
    survivor = dict(uptime_span_s=samples[-1]["t"] - samples[0]["t"],
                    rcp_intervals=report["rcp_intervals_observed"], usb_intervals=report["usb_intervals_observed"],
                    ip_tx_errors=delta["ip_tx_err"], ip_rx_errors=delta["ip_rx_err"], mac_errors=mac_errors(report))

    (sample,), _ = health([rows[4]], a, returned.elf, "router")
    check_echo_history([sample], a, returned.elf, builds, btmf)
    armed = restore_ms(rows[3]["reply"], sample, expected[a][1])
    # Uptime is floored to seconds. The inferred boot interval must overlap
    # the period from the measured power edge to the first A advertisement.
    uptime = sample["t"] * SECOND
    require(rows[4]["end"][0] + CLOCK_ERROR - uptime >= return_ns, "return uptime predates power")
    earliest_boot = max(return_ns, rows[4]["start"][0] - CLOCK_ERROR - uptime - SECOND)
    if first_tx_ns is not None:
        # The actual uptime is strictly below (reported seconds + 1).
        # The MAC can transmit before restore completes, but never before boot.
        require(type(first_tx_ns) is int and earliest_boot < first_tx_ns,
                "return uptime inconsistent with first transmission")
    if first_positive_ns is not None:
        require(type(first_positive_ns) is int and return_ns < first_positive_ns < after
                and earliest_boot + armed * 10**6 <= first_positive_ns + CLOCK_ERROR,
                "return uptime inconsistent with advertisement")
    fields = ("requests", "replies", "denied")
    forwarding = dict(zip(fields, (y - x for x, y in zip(first.counters, last.counters))))
    # B's first interval covers the gap between captures. It cannot
    # establish enough Thread traffic during the second probe train.
    survivor_ip = ip_delta(samples[1], samples[2], 86400)
    require(survivor_ip and all(k in sample["counters"] for k in IP), "missing return IP counters")
    returned_ip = {k: sample["counters"][k] for k in IP}
    return before, after, dict(locator_changed=original.locator != returned.locator, health=survivor,
                               survivor_boot_id_checked=capable[b], returning_boot_id_checked=capable[a],
                               survivor_ip=survivor_ip, returned_ip=returned_ip,
                               returned_uptime_s=sample["t"], armed_ms=armed, forwarding=forwarding,
                               returned_forwarding=dict(zip(fields, returned.counters)))
