"""Paired role-gated Nexus cuts, probing the original and preferred peer addresses."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys

from manager_isolation import check_gate, isolation_result

PHASES = ("overlap", "expired")
COUNTS = ("old_sent", "old_replies", "new_sent", "new_replies", "direct_old", "direct_new")
ATTEMPTS = 6
BLACKOUTS = (2900, 3000, 4900, 5000, 5100, 10000)
WINDOWS = (3000, 5000)


def timeline(lines, changed, interval, restore, require):
    # Only state changes are logged. Original-address preference can flap
    # during attachment, independently of the first new address and route.
    first = {}
    previous = None
    for line in lines:
        if not line.startswith("timeline "):
            continue
        match = re.fullmatch(r"timeline ms=(\d+) changed=([01]) valid=1 preferred=([01]) "
                             r"fresh=([01]) installed=([01])", line)
        require(match)
        ms, moved, preferred, fresh, installed = map(int, match.groups())
        state = moved, preferred, fresh, installed
        if previous is None:
            require(ms == restore and not any((moved, fresh, installed)))
        else:
            require(previous[0] < ms <= restore + 240000 and previous[1] != state)
        for name, flag in (("changed", moved), ("fresh", fresh), ("installed", installed)):
            if flag:
                first.setdefault(name, ms)
            else:
                require(name not in first)
        require(not fresh or moved)
        require(not installed or fresh)
        previous = ms, state
    require(previous and previous[1] == (changed, not changed, changed, changed))
    if changed:
        require(first["installed"] == (first["changed"] + interval - 1) // interval * interval)
    return first


def admission(lines, first, tick, wait, restore, require, blackout, window, offset=0):
    records = [line for line in lines if line.startswith(
        ("early ", "local_route ", "weighted lwip ", "admission ", "blackout "))]
    if not first:
        require(not records and not blackout)
        return None
    require(len(records) >= 32)
    route = re.fullmatch(fr"local_route delay_ms=(\d+) wait={int(wait)}", records[0])
    require(route)
    delay = int(route[1])
    end = restore + 240000 - first["installed"]
    require(delay % 100 == 0 and delay <= end)
    # At each 1 Hz send, prune packets aged at least three seconds.
    # A release or absolute cancellation precedes a send on the same tick.
    if blackout:
        require(wait and delay < blackout)
    release = min(max(delay, blackout), window) if wait else 0
    age = max(0, release - offset)
    held = (age + 999) // 1000
    cancel = release == window
    expired = max(0, held - 3) if cancel else max(0, age // 1000 - 2)
    cancelled = held - expired if cancel else 0
    skipped = expired + cancelled
    waited = age - expired * 1000 if held > skipped else 0
    if wait and release and not cancel:
        first_id = expired + 1 if held else 0
        require(records.pop(1) == (
            f"weighted lwip release_ms={tick + first['installed'] + release} "
            f"first_id={first_id} last_id={held} wait_ms={waited}"))
    if blackout:
        require(records.pop(1) == (
            f"blackout ms={blackout} window={window} queued={held} expired={expired} "
            f"cancelled={cancelled} wait_ms={waited}"))
    require(len(records) == 32)
    replies = {}
    no_route = 0
    for probe, line in enumerate(records[1:-1], 1):
        if probe <= skipped:
            require(line == f"early id={probe} peer_ms=-1 choice=- arrival_ms=-1 via=-")
            continue
        match = re.fullmatch(fr"early id={probe} peer_ms=(\d+) choice=([AB-]) arrival_ms=(-1|\d+) via=([AB-])", line)
        require(match)
        peer, choice, arrival, via = int(match[1]), match[2], int(match[3]), match[4]
        require(offset + (probe - 1) * 1000 <= peer <= end and peer >= release)
        no_route += choice == "-"
        require((arrival == -1) == (via == "-") and choice == via)
        if arrival >= 0:
            require(peer <= arrival <= end)
            replies[probe] = (arrival, via)
    summary = re.fullmatch(fr"admission sent=30 seen={30-skipped} replies={len(replies)} first=(\d+) delay_ms=(\d+) via=([AB])",
                           records[-1])
    require(summary and replies and (not wait or len(replies) == 30 - skipped))
    arrival = int(summary[2])
    require(replies.get(int(summary[1])) == (arrival, summary[3]) and arrival == min(at for at, _ in replies.values()))
    return dict(route_ms=delay, first_ms=arrival, no_route=no_route, replies=len(replies),
                timely=sum(at - offset - (i - 1) * 1000 < 1000 for i, (at, _) in replies.items()),
                held=held, expired=expired, cancelled=cancelled, missing=set(range(1, 31)) - replies.keys(),
                via_a=sum(via == "A" for _, via in replies.values()))


def parse(lines, shared, log, *, gap, timeout, interval, wait, blackout=0, window=5000, phase_index=None):
    def require(ok):
        if not ok:
            raise RuntimeError(f"invalid renumbering trial: {log}")

    def single(prefix):
        found = [line for line in lines if line.startswith(prefix)]
        require(len(found) == 1)
        return found[0]

    initial = single("manager initial ")
    identity = re.fullmatch(r"manager initial survivor=([0-9a-f]{4}) failed=([0-9a-f]{4}) selected=\1", initial)
    require(identity and identity[1] != identity[2])
    require(single("timeout ") == f"timeout leader_s=120 survivor_s={timeout} peer_s=120 dataset_unchanged=1")
    start = single("start ")
    timing = re.fullmatch(fr"start gap_s={gap} timeout_s={timeout} age_s=(\d+) tick_ms=(\d+)", start)
    require(timing)
    require([line for line in lines if line.startswith("leader_omr=")] == (["leader_omr=shared"] if shared else []))
    require(not any(line.startswith(("path ", "transit ", "intervention ", "stall ")) for line in lines))
    row = isolation_result(single("isolation "), log)
    require(row["gap_s"] == gap and row["timeout_s"] == timeout and row["age_s"] == int(timing[1]))
    require(0 < row["promoted_ms"] <= gap * 1000 and 30000 <= row["stable_ms"] <= 240000)
    require(single("promotion ") == f"promotion ms={row['promoted_ms']} original=1")
    check_gate(lines, row, shared, log)
    changed = row["deprecated"]
    phases = {}
    records = [line for line in lines if line.startswith("address ")]
    end = lines.index(single("gate_end "))
    require(len(records) == len(PHASES) and end < lines.index(single("isolation ")) < lines.index(records[0]))
    require(not any(line.startswith("timeline ") for line in lines[end:]))
    first = timeline(lines[:end], changed, interval, gap * 1000, require)
    offset = 0
    if phase_index is not None:
        require(first and not blackout and phase_index in range(10))
        origin = (first["changed"] + 499) // 500 * 500 + phase_index * 100
        require([line for line in lines if line.startswith("send_grid ")] ==
                [f"send_grid id={i+1} ms={origin + 1000*i}" for i in range(30)])
        offset = origin - first["installed"]
    else:
        require(not any(line.startswith("send_grid ") for line in lines))
    early = admission(lines, first, int(timing[2]), wait, gap * 1000, require, blackout, window, offset)
    for phase, line in zip(PHASES, records):
        valid = not changed or phase == "overlap"
        header = (f"address phase={phase} changed={int(changed)} valid={int(valid)} "
                  f"preferred={int(not changed)} ")
        fields = re.fullmatch(header + " ".join(fr"{key}=(\d+)" for key in COUNTS), line)
        require(fields)
        counts = dict(zip(COUNTS, map(int, fields.groups())))
        old = 0 if changed else ATTEMPTS
        require(counts == dict(old_sent=old, old_replies=old, new_sent=ATTEMPTS, new_replies=ATTEMPTS,
                               direct_old=ATTEMPTS if valid else 0, direct_new=ATTEMPTS))
        phases[phase] = counts
    return (initial, start, row["promoted_ms"]), first, phases, early


def gate_trace(lines):
    return [line for line in lines if line.startswith(("manager initial ", "timeout ", "start ", "promotion ",
                                                      "leader_omr=", "gate ", "gate_end ", "isolation "))]


def matched(build, seed, gap, timeout):
    def run(mode, interval=500, wait=False, blackout=0, window=5000):
        suffix = "" if interval == 500 and not wait else f"-{interval}-{'wait' if wait else 'immediate'}"
        if blackout:
            suffix += f"-{blackout}-{window}"
        log = build / f"manager-renumber-{gap}" / f"{seed}-{mode}{suffix}.log"
        command = [build / "openbr-manager-wire", "--settle-ms", "10", "--network-id-timeout", str(timeout),
                   "--isolate-s", str(gap), "--role-gate", "--renumber" if interval == 500 else "--renumber-fast"]
        if wait:
            command.append("--wait-route")
        if blackout:
            command.extend(["--blackout-ms", str(blackout)])
            if window == 3000:
                command.append("--short-hold")
        if mode == "shared":
            command.extend(["--leader-omr", "shared"])
        with log.open("w") as stream:
            proc = subprocess.run(command, env=dict(os.environ, OT_NEXUS_SEED=str(seed)), stdout=stream,
                                  stderr=subprocess.STDOUT, timeout=30)
        if proc.returncode:
            raise RuntimeError(f"failed renumbering trial: {log}")
        lines = log.read_text().splitlines()
        cut, first, phases, early = parse(lines, mode == "shared", log, gap=gap, timeout=timeout,
                                          interval=interval, wait=wait, blackout=blackout, window=window)
        return cut, first, phases, early, gate_trace(lines)

    trial = {"arms": {}}
    before = None
    for mode in ("auto", "shared"):
        cut, first, phases, early, gates = run(mode)
        if before is not None and cut != before:
            raise RuntimeError(f"unmatched isolation cuts: seed={seed} mode={mode}")
        before = cut
        reference = build / "manager-isolation" / f"{seed}-{gap}-{timeout}-gate-{mode}.log"
        has_reference = reference.exists()
        if has_reference and gate_trace(reference.read_text().splitlines()) != gates:
            raise RuntimeError(f"traffic changed the no-probe baseline: {reference}")
        trial[mode] = first, phases, has_reference
        if mode == "auto" and first:
            trial["arms"][500, False] = early
            for interval, wait in ((500, True), (100, False), (100, True)):
                key, events, _, result, base = run(mode, interval, wait)
                if (key != cut or base != gates or not events or
                        any(events[k] != first[k] for k in ("changed", "fresh"))):
                    raise RuntimeError(f"unmatched route experiment: seed={seed} interval={interval} wait={wait}")
                if wait and result["route_ms"] != trial["arms"][interval, False]["route_ms"]:
                    raise RuntimeError(f"route timing changed: seed={seed} interval={interval}")
                trial["arms"][interval, wait] = result
            for blackout in BLACKOUTS:
                for window in WINDOWS:
                    key, events, _, result, base = run(mode, 500, True, blackout, window)
                    if key != cut or base != gates or events != first or result["route_ms"] != early["route_ms"]:
                        raise RuntimeError(f"unmatched blackout: seed={seed} delay={blackout} window={window}")
                    trial["arms"][blackout, window] = result
    return trial


def sweep(build, gap, timeout):
    print(f"radio_gap_s={gap} survivor_timeout_s={timeout}")
    (build / f"manager-renumber-{gap}").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        trials = list(pool.map(lambda seed: matched(build, seed, gap, timeout), range(1, 101)))
    for mode in ("auto", "shared"):
        rows = [trial[mode] for trial in trials]
        moved = [seed for seed, (first, _, _) in enumerate(rows, 1) if first]
        print(f"mode={mode} changed_seeds={moved} matched_no_probe={sum(t[2] for t in rows)}")
        for seed in moved:
            first = rows[seed - 1][0]
            print(f"mode={mode} seed={seed} changed_ms={first['changed']} fresh_ms={first['fresh']} "
                  f"installed_ms={first['installed']}")
        if gap == 45 and mode == "auto" and not moved:
            raise RuntimeError("automatic runs no longer exercise renumbering")
        for changed in (False, True):
            group = [phases for first, phases, _ in rows if bool(first) == changed]
            if not group:
                continue
            for phase in PHASES:
                counts = " ".join(f"{key}={sum(run[phase][key] for run in group)}" for key in COUNTS)
                print(f"mode={mode} changed={int(changed)} phase={phase} seeds={len(group)} "
                      f"attempts_per_cell={len(group) * ATTEMPTS} {counts}")
    pairs = [t["arms"] for t in trials if t["arms"]]
    for interval in (500, 100):
        for wait in (False, True):
            runs = [pair[interval, wait] for pair in pairs]
            if not runs:
                continue
            replies = sum(r["replies"] for r in runs)
            via_a = sum(r["via_a"] for r in runs)
            print(f"interval_ms={interval} wait={int(wait)} seeds={len(runs)} seen={30 * len(runs)} "
                  f"no_route={sum(r['no_route'] for r in runs)} replies={replies} via_a={via_a} via_b={replies-via_a} "
                  f"timely={sum(r['timely'] for r in runs)} "
                  f"local_route_ms={[r['route_ms'] for r in runs]} first_reply_ms={[r['first_ms'] for r in runs]}")
        if pairs:
            lost = sum(len(p[interval, False]["missing"]) for p in pairs)
            outside = sum(sum(i > p[interval, True]["held"] for i in p[interval, False]["missing"]) for p in pairs)
            if not lost or not any(p[interval, True]["held"] for p in pairs):
                raise RuntimeError("no immediate loss or no route hold exercised")
            print(f"interval_ms={interval} immediate_losses={lost} outside_hold={outside}")
    if pairs:
        for key in [(b, w) for b in BLACKOUTS for w in WINDOWS]:
            stats = " ".join(f"{name}={sum(pair[key][name] for pair in pairs)}"
                             for name in ("held", "expired", "cancelled", "replies", "timely"))
            print(f"blackout_ms={key[0]} window_ms={key[1]} probes={len(pairs)*30} {stats}")
    print("PASS  100 matched role-gated renumbering pairs, wire and direct mesh controls")


if __name__ == "__main__":
    for gap_s, timeout_s in ((45, 30), (135, 120), (150, 120)):
        sweep(Path(sys.argv[1]).resolve(), gap_s, timeout_s)
