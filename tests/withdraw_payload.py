"""Compare post-withdrawal deadlines for small and fragmented Nexus echoes."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess

from manager_return import END, SWITCH, parse, spread
from manager_withdraw import DELAYS as LATE_DELAYS


DELAYS = {"stop-retry-250": 250, "stop-retry-500": 500, **LATE_DELAYS}
MODES = ("stop-now", *DELAYS)
SIZES = (0, 1232)
MIXED_MODES = ("stop-now", "stop-retry-500", "stop-retry-900", "stop-adaptive")
LOCAL_MODES = ("stop-growth", "stop-snapshot", "stop-witness", "stop-rolling")
WAIT_MODES = ("stop-wait", "stop-wait-fixed", *LOCAL_MODES)
EARLY_MODES = ("stop-early", "stop-refresh-early")
REFRESH_MODES = ("stop-refresh", "stop-refresh-early")
VARIABLE_MODES = ("stop-adaptive", "stop-refresh", *WAIT_MODES, *EARLY_MODES)
MIXED_SIZES = ("small-first", "large-first")
SIZE_COUNTERS = ("attempts", "retries", "primary_missing", "first_on_time", "first_late",
                 "first_missing", "rescued", "both_at_peer", "both_replied")


def run_mode(build, seed, size, mode):
    log = build / "withdraw-payload" / f"{size}-{seed}-{mode}.log"
    env = dict(os.environ, OT_NEXUS_SEED=str(seed))
    env.pop("OPENBR_WEIGHT_PAYLOAD", None)
    env.pop("OPENBR_WITHDRAW_TX", None)
    if size:
        env["OPENBR_WEIGHT_PAYLOAD"] = str(size)
    with log.open("w") as out:
        result = subprocess.run([build / "openbr-manager-wire", "--settle-ms", "10",
                                 "--network-id-timeout", "30", "--isolate-s", "45",
                                 "--leader-omr", "shared", "--transit", mode],
                                env=env, stdout=out, stderr=subprocess.STDOUT, timeout=30)
    if result.returncode:
        raise RuntimeError(f"failed withdrawal trial: {log}")
    return log


def prefix(trace, cutoff):
    # A send observes callbacks already processed at the same tick.
    _, _, requests, replies, _ = trace[2]
    blocked = [(rid, ms) for rid, ms in trace[1]["blocked"] if ms <= cutoff]
    fourth = tuple(event for event in trace[1].get("four", ()) if event[0] <= cutoff)
    return trace[0], trace[1]["commit"], trace[1]["payload"], blocked, fourth, [
        (row, p.peer if p.peer <= cutoff else -1,
         (p.arrival, p.via) if 0 < p.arrival <= cutoff else None)
        for row, p in zip(requests[:cutoff//1000 + 1], replies)]


def check(log, size, mode, control=None, *, four=False):
    lines = log.read_text().splitlines()

    def require(ok):
        if not ok:
            raise RuntimeError(f"invalid {mode} payload={size} evidence: {log}")

    def rows(*prefixes):
        return [line for line in lines if line.startswith(prefixes)]

    mixed = size in MIXED_SIZES
    require((mixed or size in SIZES) and mode in (MIXED_MODES + VARIABLE_MODES if mixed else MODES))
    require(rows("withdraw_payload") == [f"withdraw_payload bytes={size}"])
    trace = parse(log, True, lines=lines)
    _, stats, (promotion, slot, requests, replies, mappings) = trace
    stats["payload"] = size
    # The legacy transit lines truncate the Nexus clock. An arrival
    # at 250.560 ms did not precede a retry at 250.000 ms.
    phases = rows("withdraw_phase")
    require(len(phases) == 1 and re.fullmatch(r"withdraw_phase us=\d{1,3}", phases[0]))
    phase = int(phases[0].split("=")[1])
    stamps = {}
    for line in rows("withdraw_time"):
        match = re.fullmatch(r"withdraw_time id=(\d+) (peer|arrival)_us=(\d+)", line)
        require(match)
        key = int(match[1]), match[2]
        require(key not in stamps)
        stamps[key] = int(match[3])

    def precise(rid, event, ms):
        if ms == (-1 if event == "peer" else 0):
            return ms
        us = stamps.pop((rid, event), None)
        require(us is not None and (us + phase)//1000 == ms and us <= END*1000000)
        return us / 1000

    for i, p in enumerate(replies):
        peer = precise(i+1, "peer", p.peer)
        arrival = precise(i+1, "arrival", p.arrival)
        require(not arrival or 0 <= peer <= arrival)
        replies[i] = p._replace(peer=peer, arrival=arrival)
    commit = stats["commit"] // 1000
    require(SWITCH < commit < END and "witness=1" in requests[commit-1])
    via = replies[commit-1].via
    require(rows("prepare ", "withdraw ", "radio_b ") ==
            [f"prepare mode={mode} ms={commit*1000} via={via}", f"withdraw ms={commit*1000} via={via}"])
    require(all("ingress=A admit=1" in row for row in requests[commit-1:]))
    require(all(p.via != "B" or p.arrival <= commit*1000 for p in replies))
    require(all(p.via != "B" for p in replies[commit:]))

    # manager_retry.check also assumes identical primary losses after the
    # intervention. Here each arm schedules repeats from its own arrivals.
    # Index zero is primary ID 1. A retry always inherits its parent's
    # payload, independent of parity in the separate retry ID space.
    sizes = [SIZES[(i + (size == "large-first")) % 2] if mixed else size for i in range(END)]
    delay = 0 if mode in VARIABLE_MODES else DELAYS.get(mode)
    polls = iter(rows("withdraw_wait", "withdraw_growth"))
    observed = {}
    final_cache = {}
    final_routes = {}

    def valid_cache(value):
        return value in (-2, -1) or (0 <= value < 0xfc00 and not value & 0x200)

    final_hop = {}
    initial = re.fullmatch(r"manager initial survivor=([0-9a-f]{4}) failed=[0-9a-f]{4} selected=\1",
                           rows("manager initial ")[0])
    require(initial)
    survivor = int(initial[1], 16)
    markers = rows("four_")
    if four:
        require(mixed and mode in ("stop-now", "stop-adaptive", "stop-wait", "stop-witness", "stop-rolling"))
        require(len(markers) == 4 and markers[0] == f"four_join ms={commit*1000}")
        router = re.fullmatch(r"four_router ms=(\d+) loc=(\d+)", markers[1])
        require(router)
        promoted, newcomer = map(int, router.groups())
        hop = re.fullmatch(rf"four_hop ms=(\d+) loc={newcomer}", markers[2])
        require(hop and markers[3] == f"four_end loc={newcomer} partition=1 dataset=1")
        reachable = int(hop[1])
        require(commit*1000 < promoted <= reachable <= END*1000)
        require(newcomer < 0xfc00 and not newcomer & 0x3ff and newcomer not in (survivor, mappings[0][1]))
        stats["four"] = ((commit*1000, None), (promoted, newcomer), (reachable, newcomer))
    else:
        require(not markers)

    def valid_hop(value, ms):
        return value in (mappings[0][1], survivor, 0xfffe) or (four and ms >= reachable and value == newcomer)

    snapshots = rows("withdraw_snapshot")
    require(len(snapshots) == int(mode == "stop-snapshot"))
    if snapshots:
        match = re.fullmatch(rf"withdraw_snapshot ms={commit*1000} before=([0-9a-f]+)", snapshots[0])
        require(match and int(match[1], 16) < 1 << 63)
        reference = int(match[1], 16)
    witness_rows = rows("withdraw_witness")
    witnesses = {}
    if mode == "stop-witness":
        slots = [i for i, request in enumerate(requests) if "witness=1" in request]
        require(slots[-1] == commit-1 and len(slots) == len(witness_rows))
        for i, line in zip(slots, witness_rows):
            match = re.fullmatch(rf"withdraw_witness ms={i*1000} before=([0-9a-f]+)", line)
            require(match and int(match[1], 16) < 1 << 63)
            witnesses[i] = line
            reference = int(match[1], 16)
            if four:
                require(not (reference & (1 << (newcomer >> 10))))
    else:
        require(not witness_rows)
    rolling = {}
    samples = rows("withdraw_rolling")
    if mode == "stop-rolling":
        slots = [i for i, request in enumerate(requests)
                 if not sizes[i] and (i >= commit or "witness=1" in request)]
        require(len(slots) == len(samples))
        for i, line in zip(slots, samples):
            match = re.fullmatch(rf"withdraw_rolling ms={i*1000} before=([0-9a-f]+)", line)
            require(match and int(match[1], 16) < 1 << 63)
            mask = int(match[1], 16)
            if four and mask & (1 << (newcomer >> 10)):
                require(i*1000 >= reachable)
            rolling[i] = (line, mask)
    else:
        require(not samples)
    schedule = {}
    if delay is not None:
        for i in range(commit, END):
            full_delay = 250 if mode in EARLY_MODES else 750 if mode == "stop-wait-fixed" else 500
            sent = i*1000 + (delay or (full_delay if sizes[i] else 900))
            if mode in LOCAL_MODES and sizes[i]:
                snapshot = None
                while not replies[i].arrival or replies[i].arrival > sent:
                    line = next(polls, "")
                    poll = re.fullmatch(rf"withdraw_growth id={i+1} ms={sent} prior=(-?\d+) before=([0-9a-f]+) "
                                        r"cache=(-?\d+) now=([0-9a-f]+)", line)
                    require(poll)
                    prior, before, cache, now = int(poll[1]), int(poll[2], 16), int(poll[3]), int(poll[4], 16)
                    require(valid_cache(prior) and valid_cache(cache) and (before | now) < 1 << 63)
                    if slot <= i < slot + len(mappings):
                        require(prior == mappings[i-slot][2])
                    require(not (snapshots or witnesses) or before == reference)
                    if rolling:
                        require(i-1 in rolling and before == rolling[i-1][1])
                    if four and now & (1 << (newcomer >> 10)):
                        require(sent >= reachable)
                    require(snapshot is None or snapshot == (prior, before))
                    snapshot = prior, before
                    observed.setdefault(i, []).append(line)
                    wait = prior >= 0 and prior & 0x1ff and cache == -1 and not (now & ~before)
                    if not wait or sent == i*1000 + 750:
                        final_cache[i], final_routes[i] = cache, now
                        break
                    sent += 25
            if mode == "stop-wait" and sizes[i] and sent >= promotion:
                while not replies[i].arrival or replies[i].arrival > sent:
                    line = next(polls, "")
                    observed.setdefault(i, []).append(line)
                    poll = re.fullmatch(rf"withdraw_wait id={i+1} ms={sent} peer={mappings[0][1]} hop=(\d+)", line)
                    require(poll and valid_hop(int(poll[1]), sent))
                    if int(poll[1]) != 0xfffe or sent == i*1000 + 750:
                        final_hop[i] = int(poll[1])
                        break
                    sent += 25
            if not replies[i].arrival or replies[i].arrival > sent:
                schedule[i] = sent
    require(next(polls, None) is None)
    expected = list(schedule)
    summary = [] if delay is None else [f"retry delay_ms={delay} attempts={len(expected)}"]
    require(rows("retry ") == summary)
    repeats, sends, routes = rows("repeat "), rows("resend "), rows("retry_route ")
    require(len(repeats) == len(sends) == len(routes) == len(expected) <= 15)
    refreshes = rows("withdraw_refresh")
    require(len(refreshes) == (len(expected) if mode in REFRESH_MODES else 0))
    if mixed:
        events = []
        retry = 0
        for i, request in enumerate(requests):
            if i == commit:
                events.append(rows("withdraw ")[0])
                events.extend(snapshots)
            if i in witnesses:
                events.append(witnesses[i])
            if i in rolling:
                events.append(rolling[i][0])
            events.append(request)
            if "admit=1" in request:
                events.append(f"withdraw_frame id={i+1} bytes={sizes[i]}")
            if four and i == commit:
                events.append(markers[0])
            events.extend(observed.get(i, []))
            if i in schedule:
                if refreshes:
                    events.append(refreshes[retry])
                events.extend((routes[retry], sends[retry], f"withdraw_frame id={END+retry+1} bytes={sizes[i]}"))
                retry += 1
        require(rows("four_join", "withdraw ", "withdraw_snapshot", "withdraw_witness", "withdraw_rolling",
                     "return_probe ", "withdraw_frame", "withdraw_wait", "withdraw_growth", "withdraw_refresh",
                     "retry_route ", "resend ") == events)
    else:
        require(not rows("withdraw_frame"))
    extra = {}
    for j, i in enumerate(expected):
        rid = END + j + 1
        sent = schedule[i]
        send = re.fullmatch(rf"resend id={rid} ms={sent} ingress=A a=(-?\d+) b=-?\d+", sends[j])
        require(send)
        if i in final_cache:
            require(int(send[1]) == final_cache[i])
        if refreshes:
            action = re.fullmatch(rf"withdraw_refresh id={i+1} ms={sent} prior=(-?\d+) after=(-?\d+)", refreshes[j])
            require(action)
            prior, after = map(int, action.groups())
            # The low nine bits identify a child. Bit nine is reserved.
            require(valid_cache(prior))
            require(after == int(send[1]) == (-1 if prior >= 0 and prior & 0x1ff else prior))
        if sent < promotion:
            route = re.fullmatch(rf"retry_route id={rid} child=(\d+) survivor=(\d+)", routes[j])
            require(route and int(route[1]) == mappings[0][0] and int(route[1]) & 0x3ff)
        else:
            route = re.fullmatch(rf"retry_route id={rid} peer=(\d+) survivor=(\d+) link=(-1|0|1) hop=(\d+)", routes[j])
            require(route and int(route[1]) == mappings[0][1] and valid_hop(int(route[4]), sent))
            if i in final_routes:
                require(bool(final_routes[i] & (1 << (int(route[1]) >> 10))) == (int(route[4]) != 0xfffe))
            if i in final_hop:
                require(int(route[2]) == survivor and int(route[4]) == final_hop[i])
        require(int(route[2]) == survivor)
        match = re.fullmatch(rf"repeat id={rid} parent={i+1} arrival_ms=(\d+) via=([A-]) peer_ms=(-1|\d+)", repeats[j])
        require(match)
        arrival, peer = int(match[1]), int(match[3])
        arrival = precise(rid, "arrival", arrival)
        peer = precise(rid, "peer", peer)
        require((arrival == 0) == (match[2] == "-"))
        require(peer == -1 or sent <= peer <= END*1000)
        require(not arrival or 0 <= peer <= arrival <= END*1000)
        extra[i] = arrival, peer

    require(not stamps)
    blocked = set()
    stats["blocked"] = []
    for row in rows("withdraw_blocked"):
        match = re.fullmatch(r"withdraw_blocked id=(\d+) ms=(\d+)", row)
        require(match)
        rid, ms = map(int, match.groups())
        require(1 <= rid <= END + len(expected) and rid not in blocked and commit*1000 <= ms <= END*1000)
        if rid <= END:
            arrival, peer = replies[rid-1].arrival, replies[rid-1].peer
        else:
            arrival, peer = extra[expected[rid-END-1]]
        require(not arrival and 0 <= peer <= ms)
        blocked.add(rid)
        stats["blocked"].append((rid, ms))
    if delay is not None:
        cutoff = schedule[expected[0]] if expected else END*1000
        require(control is not None and prefix(trace, cutoff) == prefix(control, cutoff))

    by_size = {n: Counter() for n in SIZES}
    elapsed = []
    for i in range(commit, END):
        counts = by_size[sizes[i]]
        counts["attempts"] += 1
        counts["retries"] += i in extra
        original = replies[i]
        repeat, peer = extra.get(i, (0, -1))
        deadline = (i+1)*1000
        # Credit at most one answer per original, regardless of arrival order.
        first = min((t for t in (original.arrival, repeat) if t), default=0)
        for name, arrival in (("primary", original.arrival), ("retry", repeat), ("first", first)):
            if name == "retry" and i not in extra:
                continue
            status = "missing" if not arrival else "on_time" if arrival <= deadline else "late"
            counts[f"{name}_{status}"] += 1
        rescued = 0 < repeat <= deadline and not 0 < original.arrival <= deadline
        both = original.peer >= 0 and peer >= 0
        counts["primary_missing_peer_seen"] += not original.arrival and original.peer >= 0
        counts["retry_missing_peer_seen"] += not repeat and peer >= 0
        counts["rescued"] += rescued
        counts["rescued_both_at_peer"] += rescued and both
        counts["both_at_peer"] += both
        counts["both_by_deadline"] += both and max(original.peer, peer) <= deadline
        counts["retry_unneeded"] += i in extra and 0 < original.arrival <= deadline
        counts["before_promotion"] += i in extra and schedule[i] < promotion
        counts["both_replied"] += bool(original.arrival and repeat)
        # A retry can change routing for the following primary. Compare
        # original IDs alone, without crediting a retry as an original.
        if control is not None:
            baseline = control[2][3][i]
            before = 0 < baseline.arrival <= deadline
            after = 0 < original.arrival <= deadline
            if before != after:
                counts["primary_gained" if after else "primary_lost"] += 1
                counts["changed_after_retry"] += i - 1 in extra
        if repeat:
            elapsed.append(repeat - i*1000)
    totals = Counter(witness_b=int(via == "B"))
    for n, counts in by_size.items():
        totals.update(counts)
        if mixed:
            totals.update({f"size_{n}_{key}": counts[key] for key in SIZE_COUNTERS})
    return trace, totals, elapsed


def trial(build, seed, size):
    control = None
    result = []
    for mode in (MIXED_MODES if size in MIXED_SIZES else MODES):
        trace, counts, elapsed = check(run_mode(build, seed, size, mode), size, mode, control)
        if control is None:
            control = trace
        result.append((counts, elapsed))
    return result


def compare_deadlines(trials):
    """Compare the number of missed deadlines within each matched seed."""
    for index, mode in enumerate(MIXED_MODES[:-1]):
        changes = Counter()
        for trial_rows in trials:
            fixed, adaptive = trial_rows[index][0], trial_rows[-1][0]
            if fixed["attempts"] != adaptive["attempts"]:
                raise RuntimeError("different post-commit windows in matched trial")
            gain = adaptive["first_on_time"] - fixed["first_on_time"]
            changes["fewer" if gain > 0 else "more" if gain < 0 else "equal"] += 1
        yield mode, changes


def main(build, count, first=1, mixed=False):
    (build / "withdraw-payload").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for size in (MIXED_SIZES if mixed else SIZES):
            trials = list(pool.map(lambda seed: trial(build, seed, size), range(first, first+count)))
            for mode, group in zip(MIXED_MODES if mixed else MODES, zip(*trials)):
                totals = sum((row for row, _ in group), Counter())
                times = [ms for _, values in group for ms in values]
                print(f"bytes={size} mode={mode} seeds={count} first_seed={first}",
                      *(f"{k}={totals[k]}" for k in ("attempts", "witness_b", "retries")),
                      *(f"{k}_{s}={totals[k+'_'+s]}" for k in ("primary", "retry", "first")
                        for s in ("on_time", "late", "missing")),
                      *(f"{k}={totals[k]}" for k in ("primary_missing_peer_seen", "retry_missing_peer_seen",
                                                      "rescued", "rescued_both_at_peer", "both_at_peer",
                                                      "both_by_deadline", "both_replied", "retry_unneeded", "before_promotion",
                                                      "primary_gained", "primary_lost",
                                                      "changed_after_retry")),
                      "retry_elapsed_ms=" + spread(times), flush=True)
                if mixed:
                    for n in SIZES:
                        print(f"order={size} mode={mode} bytes={n}",
                              *(f"{k}={totals[f'size_{n}_{k}']}" for k in SIZE_COUNTERS), flush=True)
            if mixed:
                for mode, changes in compare_deadlines(trials):
                    print(f"order={size} adaptive_deadline_misses_vs={mode}",
                          *(f"{key}={changes[key]}" for key in ("fewer", "equal", "more")))
    if mixed:
        print(f"PASS  {count} seeds per alternating order, withdrawal with no retry, 500/900 ms and adaptive retries")
    else:
        print(f"PASS  {count} seeds per payload, withdrawal with no retry and 250/500/750/900 ms retries")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("count", nargs="?", type=int, default=100)
    parser.add_argument("--first-seed", type=int, default=1)
    parser.add_argument("--mixed", action="store_true",
                        help="alternate 0 and 1232 byte payloads and compare fixed and size-dependent retries")
    args = parser.parse_args()
    if args.count < 1 or args.first_seed < 1 or args.first_seed + args.count > 2**32:
        parser.error("expected a nonempty range of positive uint32 seeds")
    main(args.build.resolve(), args.count, args.first_seed, args.mixed)
