"""Bounded two-router Matter grants for an exclusively owned, isolated bench."""
from contextlib import contextmanager
from ipaddress import IPv6Address
import json
import os
import time

from matter_stats import parse_stats
from mdns_wire import require

MS = 10**6
STATS = "lab stats"
STATUS = "lab status"
OFF = "lab service off"
ROUTERS = ("a", "b")
COUNTERS = ("requests", "replies", "errors", "unreachable")
TOLERANCE = 250 * MS


class GatewayPair:
    """Select two distinct board images before touching either console."""

    def __init__(self, builds, report_sha256, boards):
        from handoff_peers import boot_capable, qualified_candidate

        candidate = qualified_candidate(builds, report_sha256)
        self.boards = dict(zip(ROUTERS, boards, strict=True))
        require(len(set(self.boards.values())) == 2 and
                all(b in candidate["app_elf_sha256"] and boot_capable(builds, b, True)
                    for b in self.boards.values()), "expected distinct boot-aware gateways")
        self.images = {r: candidate["app_elf_sha256"][b] for r, b in self.boards.items()}
        self.builds = builds
        self.pin = report_sha256
        self.command = self.closing = None
        self.pending = False
        self.observed = {}  # Shared across live windows within this capture only.

    def stats(self, router, reply, observed):
        from fleet_endurance import HOST_LINKS
        from handoff_topology import parse_status

        # lab status includes the same complete stats block as lab stats.
        # Check the identifiers from that very reply, without a separate poll.
        state = parse_status(reply)
        require(state.ready and state.boot_id and state.host == HOST_LINKS[self.boards[router]]
                and state.elf == self.images[router], "unexpected gateway identity")
        require(observed.setdefault(router, state).router == state.router, "gateway changed during capture")
        if len(observed) == 2:
            a, b = (observed[r] for r in ROUTERS)
            require(a.channel == b.channel and a.partition == b.partition and a.locator != b.locator
                    and a.routes == b.routes and not (a.role == b.role == "leader"),
                    "inconsistent gateway pair")
        lines = reply.splitlines()
        require(len(lines) > 5 and lines[0].startswith("boot_restore=") and
                lines[1].startswith("app_elf_sha256=") and lines[2].startswith("host=") and
                lines[3].startswith("thread_router ") and lines[4].startswith(("uart_boot_id=", "p4_boot_id=")),
                "incomplete gateway status")
        return parse_stats("\n".join(lines[5:]))


def grant_command(endpoints, port):
    host, first, second = endpoints
    require(all(isinstance(ip, IPv6Address) and ip.scope_id is None and ip.packed[0] == 0xfd
                and any(ip.packed[8:]) for ip in endpoints)
            and first != second and first.packed[:8] == second.packed[:8] != host.packed[:8]
            and type(port) is int and 1024 <= port <= 65535 and port not in (5353, 5540),
            "invalid Matter endpoints")
    return f"lab service matter {host} {port} {first} {second}"


def check(row, router, command, endpoints, pair=None, observed=None):
    require(type(row) is dict and row.keys() == {"router", "command", "start", "end", "reply"}
            and row["router"] == router and row["command"] == command
            and isinstance(row["reply"], str), "wrong grant exchange")
    start, end = row["start"], row["end"]
    require(all(type(t) is list and len(t) == 2 and all(type(x) is int and x > 0 for x in t)
                for t in (start, end)) and all(0 < b - a <= 2_000 * MS for a, b in zip(start, end)),
            "invalid grant exchange duration")
    if command not in (STATS, STATUS):
        expected = ["manual_service=off", "auto_matter=0"] if command == OFF else ["auto_matter=1"]
        require(row["reply"].splitlines() == expected, "grant command failed")
        return
    state = pair.stats(router, row["reply"], observed) if pair else parse_stats(row["reply"])
    require(endpoints[0] in state["ethernet"] and all(ip in state["thread"] for ip in endpoints[1:]),
            "grant prefixes changed")
    return state


def counters(state):
    return tuple(state[k] for k in COUNTERS)


def live(state, initial, arm, observation):
    require(state["peers"] == 2 and state["grants"] == initial["grants"] + 1,
            "missing or replaced dual grant")
    # The grant starts within the arm exchange. Each remaining lifetime
    # is sampled within the corresponding stats exchange on that router.
    elapsed = (300_000 - state["remaining_ms"]) * MS
    require(observation["start"][0] - arm["end"][0] - TOLERANCE <= elapsed <=
            observation["end"][0] - arm["start"][0] + TOLERANCE, "inconsistent grant timer")


@contextmanager
def window(path, endpoints, port, exchange, *, exclusive, clock=time, pair=None):
    """Run one or more commands in the body. No automatic retries or renewals."""
    poll = STATUS if pair else STATS
    observed = pair.observed if pair else {}
    endpoints = tuple(endpoints)
    arm = grant_command(endpoints, port)
    if pair:
        require(not pair.pending and pair.command in (None, arm), "unfinished window or changed endpoints")
    require(exclusive() is True, "exclusive console and service ownership required")
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        def stamp():
            return [clock.time_ns(), clock.monotonic_ns()]

        def send(router, command):
            start = stamp()
            reply = exchange(router, command)
            row = dict(router=router, command=command, start=start, end=stamp(), reply=reply)
            print(json.dumps(row), file=out, flush=True)
            return row, check(row, router, command, endpoints, pair, observed)

        initial, armed, attempted = {}, {}, []
        final, closing = {}, {}
        for r in ROUTERS:
            _, initial[r] = send(r, poll)
            require(initial[r]["peers"] == 0, "existing grant")
            require(initial[r]["grants"] < 0xffffffff, "grant counter would wrap")
        if pair:
            require(pair.closing is None or pair.closing == initial, "grant baseline changed")
            pair.command, pair.pending = arm, True
        try:
            for r in ROUTERS:
                require(exclusive() is True, "lost exclusive ownership")
                attempted.append(r)  # A timeout can follow a successful installation.
                armed[r], _ = send(r, arm)
            for r in ROUTERS:
                row, state = send(r, poll)
                live(state, initial[r], armed[r], row)
                require(counters(state) == counters(initial[r]), "traffic before controller")
            require(exclusive() is True, "lost exclusive ownership")
            yield
            for r in ROUTERS:
                row, state = send(r, poll)
                live(state, initial[r], armed[r], row)
                final[r] = state
        finally:
            # A failed read or log write on one router must not skip the other.
            failed = False
            for r in reversed(attempted):
                try:
                    require(exclusive() is True, "lost exclusive ownership")
                    send(r, OFF)
                    _, state = send(r, poll)
                    require(state["peers"] == 0, "grant still active")
                    closing[r] = state
                except Exception:
                    failed = True
            if failed:
                raise RuntimeError("verify grant cleanup on both routers") from None

    if pair:
        require(all(closing[r]["grants"] == final[r]["grants"] and counters(closing[r]) == counters(final[r])
                    for r in ROUTERS), "unexpected traffic during cleanup")
        pair.closing, pair.pending = closing, False


def review_interval(paths, endpoints, rows, expected_path, *, after_ns=0, pair=None, previous_capture=None,
                    child_context=None):
    """Correlate serial exchanges with already tap-verified command results."""
    from matter_commands import _unique
    arm = grant_command(endpoints, rows[0]["port"])
    previous = offset = None
    index = 0
    windows = []
    prior = {}
    observed = {}
    exchanges = []
    poll = STATUS if pair else STATS
    for path in paths:
        with open(path, encoding="utf-8") as stream:
            records = [json.loads(line, object_pairs_hook=_unique) for line in stream]
        require(len(records) == 12, "incomplete grant window")
        initial, before, after, closing = {}, {}, {}, {}
        for i, r in enumerate(ROUTERS):
            initial[r] = check(records[i], r, poll, endpoints, pair, observed)
            require(initial[r]["peers"] == 0 and (not prior or initial[r] == prior[r]),
                    "grant baseline changed")
            if pair and not prior and previous_capture and r in previous_capture:
                old, end_state = previous_capture[r]
                if old.boot_id == observed[r].boot_id:
                    require(old.configuration == observed[r].configuration and
                            end_state["grants"] <= initial[r]["grants"] and
                            all(a <= b for a, b in zip(counters(end_state), counters(initial[r]))),
                            "same-boot counters regressed between captures")
            check(records[i + 2], r, arm, endpoints)
            before[r] = check(records[i + 4], r, poll, endpoints, pair, observed)
            after[r] = check(records[i + 6], r, poll, endpoints, pair, observed)
            for state, pos in ((before[r], 4), (after[r], 6)):
                live(state, initial[r], records[i + 2], records[i + pos])
            require(before[r]["remaining_ms"] > after[r]["remaining_ms"], "timer did not advance")
            # Even the earliest possible installation must cover the
            # entire controller interval, independent of timer rounding.
            require(records[6]["start"][0] < records[i + 2]["start"][0] + 300_000 * MS,
                    "insufficient grant lifetime")
            check(records[10 - 2*i], r, OFF, endpoints)
            closing[r] = check(records[11 - 2*i], r, poll, endpoints, pair, observed)
            require(closing[r]["peers"] == 0 and closing[r]["grants"] == after[r]["grants"]
                    and counters(closing[r]) == counters(after[r])
                    and counters(initial[r]) == counters(before[r]), "unbracketed service traffic")
        for record in records:
            if child_context is not None:
                exchanges.append((record["router"], record["start"][0], record["end"][0]))
            for wall, mono in (record["start"], record["end"]):
                if previous is not None:
                    require(wall > previous[0] and mono > previous[1], "overlapping grant evidence")
                else:
                    require(wall > after_ns, "overlapping commissioning and recovery grants")
                    offset = wall - mono
                require(abs(wall - mono - offset) <= TOLERANCE, "grant clock changed")
                previous = wall, mono
        start, end = records[5]["end"][0], records[6]["start"][0]
        first = index
        while index < len(rows) and rows[index]["started_ms"] * MS < end:
            row = rows[index]
            require(start < row["started_ms"] * MS and (row["completed_ms"] + 1) * MS <= end,
                    "command outside grant observations")
            index += 1
        require(index > first, "empty grant window")
        for r in ROUTERS:
            expected = tuple(sum(row[d]["count"] for row in rows[first:index]) if gateway == r else 0
                             for d, gateway in zip(("outbound", "inbound"), expected_path))
            delta = tuple(after[r][k] - before[r][k] for k in COUNTERS)
            require(delta == (*expected, 0, 0), "grant counters disagree with Ethernet")
        windows.append(dict(commands=index - first, remaining_ms={r: after[r]["remaining_ms"] for r in ROUTERS}))
        prior = closing
    require(index == len(rows), "uncovered commands")
    if pair and previous_capture is not None:
        previous_capture.update({r: (observed[r], prior[r]) for r in ROUTERS})
    if child_context is not None:
        child_context["grant_offset"] = offset
        child_context.setdefault("grant_exchanges", []).extend(exchanges)
    return windows, previous[0]


def review(paths, endpoints, rows, expected_path):
    return review_interval(paths, endpoints, rows, expected_path)[0]
