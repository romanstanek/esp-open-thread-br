"""Read-only console evidence for one direct, guarded router-to-leader takeover."""
import json
import os
from pathlib import Path
from runpy import run_path
import time

from echo_coverage import check_echo_history, mac_errors
from endurance import SECTIONS, snapshots, summarize
from fleet_endurance import HOST_LINKS, PROFILES, build_directory
from handoff_peers import boot_capable, peer_build, qualified_candidate
from handoff_topology import parse_status
from mdns_wire import require
from restore_trial import check_commands
from soak_report import unique_fields
from verify import parse_uart_status, parse_usb_status

SECOND = 10**9
CLOCK_ERROR = SECOND // 10
ELECTION = run_path(str(Path(__file__).with_name("election-delta.py")))
STATUS, HEALTH, CHECK = "lab status", "lab health", "lab boot check"


def selected(builds, boards, report_sha256):
    builds = Path(builds).resolve()
    candidate = qualified_candidate(builds, report_sha256)
    for board in boards:
        require(boot_capable(builds, board, True), "power trial requires boot IDs")
    elf = builds / build_directory(boards[0], True) / "open_br_ping.elf"
    require(b"boot_check=match\x00" in elf.read_bytes(), "leader lacks boot check")
    return candidate


def check_opening(rows, boards, candidate, builds):
    """Bracket a fresh NVS check on the same leader before host probes start."""
    a, b = boards
    check_records(rows, [(a, STATUS), (a, CHECK), (a, STATUS), (b, STATUS), (b, HEALTH)])
    require(rows[1]["reply"].strip() == "boot_check=match", "unverified next boot profile")
    for row in rows:
        check_commands(row["reply"].splitlines())
    before, leader, survivor = (parse_status(rows[i]["reply"]) for i in (0, 2, 3))
    require(before == leader and leader.role == "leader" and survivor.role == "router"
            and leader.ready and survivor.ready and leader.routes == survivor.routes
            and leader.channel == survivor.channel and leader.partition == survivor.partition
            and leader.locator != survivor.locator, "unstable power trial baseline")
    for board, state in ((a, leader), (b, survivor)):
        require(state.elf == candidate["app_elf_sha256"][board] and state.boot_id
                and state.host == HOST_LINKS[board],
                "power trial identity mismatch")
    # Apply the same single-sample transport and profile checks as cold return.
    from return_routers import health as router_health
    samples, _ = router_health([rows[4]], b, survivor.elf, "router")
    check_echo_history(samples, b, survivor.elf, builds, True)


def collect(path, boards, exchange, duration_s, *, clock=time, builds=None, report_sha256=None, ready=None):
    """Poll B while another operator runs the probes and cuts A's power."""
    old, new = boards
    require(old != new and old in PROFILES and new in PROFILES, "invalid router pair")
    require(type(duration_s) is int and duration_s > 0, "invalid poll duration")
    candidate = None
    if any(x is not None for x in (builds, report_sha256, ready)):
        require(builds is not None and report_sha256 is not None and callable(ready),
                "candidate collection requires builds, report digest and readiness callback")
        candidate = selected(builds, boards, report_sha256)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        def read(board, command):
            start = [clock.time_ns(), clock.monotonic_ns()]
            reply = exchange(board, command)
            end = [clock.time_ns(), clock.monotonic_ns()]
            row = dict(board=board, command=command, start=start, end=end, reply=reply)
            print(json.dumps(row), file=out, flush=True)
            return row

        opening = []
        if candidate:
            opening.extend((read(old, STATUS), read(old, CHECK)))
        opening.extend((read(old, STATUS), read(new, STATUS), read(new, HEALTH)))
        if candidate:
            check_opening(opening, boards, candidate, builds)
            ready()
        until = clock.monotonic_ns() + duration_s * SECOND
        while clock.monotonic_ns() < until:
            next_poll = clock.monotonic_ns() + SECOND
            read(new, STATUS)
            clock.sleep(max(0, next_poll - clock.monotonic_ns()) / SECOND)
        read(new, HEALTH)
        read(new, STATUS)


def ordered(rows, boards):
    old, new = boards
    require(len(rows) >= 9 and old != new, "missing survivor polls")
    check_records(rows, [(old if i == 0 else new, HEALTH if i in (2, len(rows)-2) else STATUS)
                         for i in range(len(rows))])


def check_records(rows, commands, *, max_interval_ns=3 * SECOND):
    require(len(rows) == len(commands), "missing console observations")
    offset = previous = None
    for row, (board, command) in zip(rows, commands):
        require(isinstance(row, dict) and row.keys() == {"board", "command", "start", "end", "reply"}
                and row["board"] == board and isinstance(row["reply"], str)
                and row["command"] == command, "unexpected poll")
        for finish, pair in enumerate((row["start"], row["end"])):
            require(type(pair) is list and len(pair) == 2 and all(type(n) is int and n > 0 for n in pair),
                    "invalid poll clocks")
            wall, mono = pair
            if previous is None:
                offset = wall - mono
            else:
                require(all(finish <= curr - prior <= max_interval_ns for curr, prior in zip(pair, previous)),
                        "overlap or gap in console observations")
            require(abs(wall - mono - offset) <= CLOCK_ERROR, "poll clock changed")
            previous = pair


def health(first, last, board, elf, builds, btmf):
    lines = ["app_elf_sha256=" + elf]
    for row in (first, last):
        block = row["reply"].splitlines()
        require(tuple(line.partition(" ")[0] for line in block) == SECTIONS, "incomplete health poll")
        lines.extend(block)
        lines.append(lines[0])
    a, b = snapshots(lines, expected_elf=elf)
    check_echo_history([a, b], board, elf, builds, btmf)
    require(a.get("role") == "router" and b.get("role") == "leader", "health role mismatch")
    elapsed = (b["t"] - a["t"]) * SECOND
    require(last["start"][1] - first["end"][1] - SECOND < elapsed <
            last["end"][1] - first["start"][1] + SECOND, "survivor uptime mismatch")
    result = summarize(lines, 1, 86400, expected_elf=elf)
    require(result["task_profile"] == PROFILES[board] and result["sample_uptime_checked"]
            and len(result["segments"]) == 1 and not set(result["issues"]) - {"ip_errors_increased"},
            "survivor health discontinuity")
    # Legacy health logs can omit both polls' transport counters. A guarded
    # cut needs an observed interval to distinguish radio faults from loss.
    require(result["rcp_intervals_observed"] == 1 and
            (board != "p4" or result["usb_intervals_observed"] == 1),
            "missing survivor transport counters across promotion")
    delta = result["segments"][0]["counter_delta"]
    require(delta["mle_part_chg"] == delta["mle_leader"] == 1 and
            all(delta[k] == 0 for k in ("mle_router", "mle_detached", "mle_child", "mle_parent_chg")),
            "unexpected Thread transitions")
    return dict(uptime_span_s=b["t"] - a["t"], ip_tx_errors=delta["ip_tx_err"], ip_rx_errors=delta["ip_rx_err"],
                ip_tx_ok=delta["ip_tx_ok"], ip_rx_ok=delta["ip_rx_ok"], mac_errors=mac_errors(result),
                rcp_intervals=result["rcp_intervals_observed"], usb_intervals=result["usb_intervals_observed"])


def review(lines, boards, builds, btmf, host, peer, cut):
    """Return private absolute poll bounds and an anonymous public summary."""
    rows = [json.loads(line, object_pairs_hook=unique_fields) for line in lines]
    ordered(rows, boards)
    expected = {board: peer_build(builds, board, btmf) for board in boards}
    capable = {board: boot_capable(builds, board, btmf) for board in boards}
    states, polls, counters = [], [], []
    departing = None
    for row in rows:
        if row["command"] != STATUS:
            continue
        text = row["reply"]
        state = parse_status(text)
        require((state.boot_id is not None) == capable[row["board"]], "boot ID disagrees with firmware")
        elf, flags = expected[row["board"]]
        parse = parse_usb_status if row["board"] == "p4" else parse_uart_status
        require(elf == state.elf and parse(f"{state.host} role={state.role} channel={state.channel} rcp={state.radio}",
                                           flags) == (state.role, state.channel, state.radio), "wrong survivor build")
        require(state.ready and host in state.routes[0] and peer in state.routes[1], "lost shared routes")
        snapshot, = ELECTION["parse_snapshots"](text.splitlines(), count=1)
        if departing is None:
            require(state.role == "leader", "departing router is not leader")
            departing = state
            continue
        if polls:
            ELECTION["compare"](counters[-1], snapshot)
            require(all(a <= b for a, b in zip(states[-1].counters, state.counters)), "forwarding counter reset")
            # The TCP/IP task can enqueue only after lab_hold_transit()
            # increments the token. lab_stats samples that token last.
            if snapshot["promotions"] == counters[0]["promotions"]:
                require(snapshot == counters[0], "queue activity before promotion")
        # main/forward.c reinjects only at age < HOLD_MS. Unlike queue
        # balance, this lifetime maximum is valid even during a drain.
        require(snapshot["max_wait_ms"] < 3000, "impossible election queue residence")
        polls.append(row)
        counters.append(snapshot)
        states.append(state)
    initial = states[0]
    require(initial.role == "router" and initial.partition == departing.partition and
            initial.channel == departing.channel and initial.locator != departing.locator and
            initial.elf != departing.elf and all(s.routes == departing.routes for s in states),
            "invalid initial router pair")
    change = next((i for i, state in enumerate(states) if state.role == "leader"), len(states))
    require(2 <= change <= len(states) - 2 and polls[1]["end"][0] + CLOCK_ERROR < cut,
            "missing baseline or stable promotion")
    promoted = states[change]
    # The survivor changes role and partition, but its boot must span
    # the entire election. The router tuple includes the boot ID.
    require(promoted.partition != initial.partition and promoted.locator == initial.locator
            and promoted.configuration == initial.configuration and promoted.boot_id == initial.boot_id
            and all(state.router == (initial if i < change else promoted).router for i, state in enumerate(states)),
            "unstable router identity")
    # The OT lock is released between reading the role and printing lab_stats.
    # The last router response may already include the hold increment.
    delta = ELECTION["compare"](counters[0], counters[-1])
    require(delta["deltas"]["promotions"] == 1 and
            counters[change-2]["promotions"] == counters[0]["promotions"] and
            counters[change+1]["promotions"] == counters[-1]["promotions"] and
            delta["before_pending"] == delta["after_pending"] == 0, "inconsistent takeover counters")
    start = polls[change-1]["start"][0] - CLOCK_ERROR
    end = polls[change]["end"][0] + CLOCK_ERROR
    require(cut < start and end - start <= 5 * SECOND, "unbounded promotion")
    transit = {name: last - first for name, first, last in
               zip(("requests", "replies", "denied"), initial.counters, states[-1].counters)}
    summary = dict(polls=len(polls), forwarding=transit, election=delta["deltas"], refused=delta["refused"],
                   departing_boot_id_checked=capable[boards[0]], survivor_boot_id_checked=capable[boards[1]],
                   health=health(rows[2], rows[-2], boards[1], initial.elf, builds, btmf))
    # A hold attempt (including a refusal) needs a distinct request at B
    # by the poll that reports it. Keep absolute bounds out of the report.
    deadlines = []
    attempted = 0
    maximum = counters[0]["max_wait_ms"]
    reinjection_deadlines = []
    for row, snapshot in zip(polls, counters):
        latest = row["end"][0] + CLOCK_ERROR
        total = sum(snapshot[k] - counters[0][k] for k in ("enqueued", "full", "no_memory"))
        if total > attempted:
            deadlines.append((latest, total))
            attempted = total
        if snapshot["max_wait_ms"] > maximum:
            maximum = snapshot["max_wait_ms"]
            # Only reinjection raises the lifetime maximum. Allow one
            # millisecond for the difference of two integer sys_now ticks.
            reinjection_deadlines.append(latest - (maximum - 1) * 1_000_000)
    # Each observed increase needs its own request. Larger ages can move
    # the request deadline earlier even when the poll itself is later.
    require(len(reinjection_deadlines) <= delta["deltas"]["reinjected"], "missing election reinjection")
    deadlines.extend((deadline, i) for i, deadline in enumerate(sorted(reinjection_deadlines), 1))
    return start, end, rows[2]["end"][0] + CLOCK_ERROR, rows[-2]["start"][0] - CLOCK_ERROR, summary, deadlines
