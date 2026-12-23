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
OFF = "lab service off"
ROUTERS = ("a", "b")
COUNTERS = ("requests", "replies", "errors", "unreachable")
TOLERANCE = 250 * MS


def grant_command(endpoints, port):
    host, first, second = endpoints
    require(all(isinstance(ip, IPv6Address) and ip.scope_id is None and ip.packed[0] == 0xfd
                and any(ip.packed[8:]) for ip in endpoints)
            and first != second and first.packed[:8] == second.packed[:8] != host.packed[:8]
            and type(port) is int and 1024 <= port <= 65535 and port not in (5353, 5540),
            "invalid Matter endpoints")
    return f"lab service matter {host} {port} {first} {second}"


def check(row, router, command, endpoints):
    require(type(row) is dict and row.keys() == {"router", "command", "start", "end", "reply"}
            and row["router"] == router and row["command"] == command
            and isinstance(row["reply"], str), "wrong grant exchange")
    start, end = row["start"], row["end"]
    require(all(type(t) is list and len(t) == 2 and all(type(x) is int and x > 0 for x in t)
                for t in (start, end)) and all(0 < b - a <= 2_000 * MS for a, b in zip(start, end)),
            "invalid grant exchange duration")
    if command != STATS:
        expected = ["manual_service=off", "auto_matter=0"] if command == OFF else ["auto_matter=1"]
        require(row["reply"].splitlines() == expected, "grant command failed")
        return
    state = parse_stats(row["reply"])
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
def window(path, endpoints, port, exchange, *, exclusive, clock=time):
    """Run one or more commands in the body. No automatic retries or renewals."""
    endpoints = tuple(endpoints)
    arm = grant_command(endpoints, port)
    require(exclusive() is True, "exclusive console and service ownership required")
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        def stamp():
            return [clock.time_ns(), clock.monotonic_ns()]

        def send(router, command):
            start = stamp()
            reply = exchange(router, command)
            row = dict(router=router, command=command, start=start, end=stamp(), reply=reply)
            print(json.dumps(row), file=out, flush=True)
            return row, check(row, router, command, endpoints)

        initial, armed, attempted = {}, {}, []
        for r in ROUTERS:
            _, initial[r] = send(r, STATS)
            require(initial[r]["peers"] == 0, "existing grant")
            require(initial[r]["grants"] < 0xffffffff, "grant counter would wrap")
        try:
            for r in ROUTERS:
                require(exclusive() is True, "lost exclusive ownership")
                attempted.append(r)  # A timeout can follow a successful installation.
                armed[r], _ = send(r, arm)
            for r in ROUTERS:
                row, state = send(r, STATS)
                live(state, initial[r], armed[r], row)
                require(counters(state) == counters(initial[r]), "traffic before controller")
            require(exclusive() is True, "lost exclusive ownership")
            yield
            for r in ROUTERS:
                row, state = send(r, STATS)
                live(state, initial[r], armed[r], row)
        finally:
            # A failed read or log write on one router must not skip the other.
            failed = False
            for r in reversed(attempted):
                try:
                    require(exclusive() is True, "lost exclusive ownership")
                    send(r, OFF)
                    _, state = send(r, STATS)
                    require(state["peers"] == 0, "grant still active")
                except Exception:
                    failed = True
            if failed:
                raise RuntimeError("verify grant cleanup on both routers") from None


def review_interval(paths, endpoints, rows, expected_path, *, after_ns=0):
    """Correlate serial exchanges with already tap-verified command results."""
    from matter_commands import _unique
    arm = grant_command(endpoints, rows[0]["port"])
    previous = offset = None
    index = 0
    windows = []
    prior = {}
    for path in paths:
        with open(path, encoding="utf-8") as stream:
            records = [json.loads(line, object_pairs_hook=_unique) for line in stream]
        require(len(records) == 12, "incomplete grant window")
        initial, before, after, closing = {}, {}, {}, {}
        for i, r in enumerate(ROUTERS):
            initial[r] = check(records[i], r, STATS, endpoints)
            require(initial[r]["peers"] == 0 and (not prior or initial[r] == prior[r]),
                    "grant baseline changed")
            check(records[i + 2], r, arm, endpoints)
            before[r] = check(records[i + 4], r, STATS, endpoints)
            after[r] = check(records[i + 6], r, STATS, endpoints)
            for state, pos in ((before[r], 4), (after[r], 6)):
                live(state, initial[r], records[i + 2], records[i + pos])
            require(before[r]["remaining_ms"] > after[r]["remaining_ms"], "timer did not advance")
            # Even the earliest possible installation must cover the
            # entire controller interval, independent of timer rounding.
            require(records[6]["start"][0] < records[i + 2]["start"][0] + 300_000 * MS,
                    "insufficient grant lifetime")
            check(records[10 - 2*i], r, OFF, endpoints)
            closing[r] = check(records[11 - 2*i], r, STATS, endpoints)
            require(closing[r]["peers"] == 0 and closing[r]["grants"] == after[r]["grants"]
                    and counters(closing[r]) == counters(after[r])
                    and counters(initial[r]) == counters(before[r]), "unbracketed service traffic")
        for record in records:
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
    return windows, previous[0]


def review(paths, endpoints, rows, expected_path):
    return review_interval(paths, endpoints, rows, expected_path)[0]
