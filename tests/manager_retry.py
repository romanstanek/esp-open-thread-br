"""Compare fresh host echoes via returning A and survivor B after a missing reply."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import sys
from collections import Counter
from typing import NamedTuple

from manager_return import END, SWITCH, parse, run_mode, spread

MODES = ("retry-50", "retry-100", "retry-250", "retry-750", "survivor-250")


class Event(NamedTuple):
    late: bool
    elapsed: int
    via: str
    duplicate: bool
    route: tuple


def check(log, mode, control, *, start=SWITCH):
    delay = int(mode.split("-")[1])
    gateway = "B" if mode.startswith("survivor") else "A"

    def require(ok):
        if not ok:
            raise RuntimeError(f"invalid retry evidence: {log}")

    trace = parse(log, True)
    _, _, probes, replies, mappings = trace[2]
    expected = [i for i in range(start, END) if "ingress=A" in probes[i]
                and (not replies[i].arrival or replies[i].arrival > i * 1000 + delay)]
    lines = log.read_text().splitlines()
    require([line for line in lines if line.startswith("retry ")] ==
            [f"retry delay_ms={delay} attempts={len(expected)}"])
    rows = [line for line in lines if line.startswith("repeat ")]
    sends = [line for line in lines if line.startswith("resend ")]
    routes = [line for line in lines if line.startswith("retry_route ")]
    require(len(expected) == len(rows) == len(sends) == len(routes) <= 15)
    require([i for i in range(SWITCH, END) if not replies[i].arrival] ==
            [i for i in range(SWITCH, END) if not control[2][3][i].arrival])
    require(all(replies[i].arrival or i in expected for i in range(start, END)))
    if not expected:
        require(trace == control)
        return []

    # Match only evidence available when the first repeat is sent.
    cutoff = expected[0] * 1000 + delay

    def prefix(trial):
        _, _, sends, results, _ = trial[2]
        return [(s, r.peer if r.peer <= cutoff else -1,
                 (r.arrival, r.via) if 0 < r.arrival <= cutoff else None)
                for s, r in zip(sends[:expected[0]+1], results)]

    require(trace[0] == control[0] and prefix(trace) == prefix(control))
    events = []
    for n, (i, row) in enumerate(zip(expected, rows), END + 1):
        match = re.fullmatch(rf"repeat id={n} parent={i+1} arrival_ms=(\d+) via=([AB-]) peer_ms=(-1|\d+)", row)
        require(match)
        arrival, via, peer = int(match[1]), match[2], int(match[3])
        sent = i * 1000
        require((arrival == 0) == (via == "-"))
        require(peer == -1 or sent + delay <= peer <= END * 1000)
        require(not arrival or 0 <= peer <= arrival <= END * 1000)
        original = replies[i]
        resend = re.fullmatch(rf"resend id={n} ms={sent+delay} ingress={gateway} a=(-?\d+) b=(-?\d+)",
                              sends[n-END-1])
        require(resend)
        route = re.fullmatch(rf"retry_route id={n} peer=(\d+) survivor=(\d+) link=(-1|0|1) hop=(\d+)",
                             routes[n-END-1])
        require(route)
        target, survivor, link, hop = map(int, route.groups())
        require(hop in (target, survivor, 0xfffe))
        if not original.arrival:
            # Check the observed former-child mapping and its recovery
            # separately from delivery of the independent retry.
            child, router, a, b = mappings[0]
            require(i == trace[2][1] and original.peer == -1 and a == child != router and b == router)
            require(mappings[0] == control[2][4][0] and resend.groups() == ("-1", str(router)))
            require(mappings[2][2] == router == target)
        events.append(Event(bool(original.arrival), arrival - sent if arrival else 0, via,
                            original.peer >= 0 and peer >= 0,
                            (i, target, survivor, link, hop, resend.groups())))
    return events


def run(build, seed):
    control = parse(run_mode(build, seed, "checked-return"), True)
    groups = [check(run_mode(build, seed, mode), mode, control) for mode in MODES]
    # The two 250 ms arms must see identical cache state at retry time.
    same, alternate = groups[MODES.index("retry-250")], groups[MODES.index("survivor-250")]
    if [e.route for e in same] != [e.route for e in alternate]:
        raise RuntimeError(f"unmatched 250 ms arms for seed {seed}")
    return groups


def summarize(trials):
    for mode, group in zip(MODES, zip(*trials)):
        events = [event for row in group for event in row]
        recovered = [e.elapsed for e in events if not e.late and 0 < e.elapsed <= 1000]
        late = sum(e.late for e in events)
        duplicates = sum(e.duplicate for e in events)
        missed = len(events) - late - len(recovered)
        paths = Counter()
        for event in events:
            _, target, survivor, link, hop, _ = event.route
            path = "direct" if hop == target else "survivor" if hop == survivor else "none"
            paths[path, link, bool(event.elapsed)] += 1
        print(f"{mode} attempts={len(events)} late_original={late} both_at_peer={duplicates} "
              f"recovered={len(recovered)} missed={missed} recovery_ms={spread(recovered)} "
              f"via_b={sum(e.via == 'B' for e in events)} "
              f"A_hop_link_reply={dict(paths)}")
        if mode in ("survivor-250", "retry-750") and (not recovered or missed or duplicates or late):
            raise RuntimeError(f"{mode} recovery incomplete or duplicated")


def main(build):
    (build / "manager-return").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        trials = list(pool.map(lambda seed: run(build, seed), range(1, 101)))
    summarize(trials)
    print("PASS  100 matched former-leader returns with bounded host retries")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
