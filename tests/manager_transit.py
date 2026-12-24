"""Matched shared-OMR Nexus transit trials after a 45 s radio isolation."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
from typing import NamedTuple

from manager_isolation import isolation_result

MODES = ("keep", "withdraw", "staged", "promote")
RESTORE, LEAD, SWITCH, END = 45, 110, 120, 285  # seconds from isolation, also zero-based probe indices


class Probe(NamedTuple):
    arrival: int
    via: str
    peer: int


def parse(lines, mode, log):
    def require(ok):
        if not ok:
            raise RuntimeError(f"invalid transit trial: {log}")

    def single(prefix):
        matches = [line for line in lines if line.startswith(prefix)]
        require(len(matches) == 1)
        return matches[0]

    initial = single("manager initial ")
    require(re.fullmatch(r"manager initial survivor=([0-9a-f]{4}) failed=[0-9a-f]{4} selected=\1", initial))
    require(single("timeout ") == "timeout leader_s=120 survivor_s=30 peer_s=120 dataset_unchanged=1")
    start = single("start ")
    timing = re.fullmatch(r"start gap_s=45 timeout_s=30 age_s=(\d+) tick_ms=(\d+)", start)
    require(timing)
    require(single("leader_omr=") == "leader_omr=shared")
    require(single("intervention ") == f"intervention mode={mode} ms={SWITCH * 1000}")
    require([line for line in lines if line.startswith("demote ")] ==
            ([f"demote ms={LEAD * 1000}"] if mode == "staged" else []))
    router = {}
    for node in ("a", "peer"):
        event = re.fullmatch(fr"router_{node} ms=(\d+)", single(f"router_{node} "))
        require(event and RESTORE * 1000 < int(event[1]) <= END * 1000)
        router[node] = int(event[1])
    if mode == "promote":
        upgrade = re.fullmatch(fr"upgrade ms={LEAD * 1000} requested=([01])", single("upgrade "))
        require(upgrade and int(upgrade[1]) == (router["a"] > LEAD * 1000) and router["a"] <= SWITCH * 1000)
    else:
        require(not any(line.startswith("upgrade ") for line in lines))
    row = isolation_result(single("isolation "), log)
    require(row["age_s"] == int(timing[1]) and row["gap_s"] == RESTORE and row["timeout_s"] == 30)
    require(30000 <= row["stable_ms"] <= (END - RESTORE) * 1000)
    require(0 < row["promoted_ms"] <= RESTORE * 1000)
    require(single("promotion ") == f"promotion ms={row['promoted_ms']} original=1")

    paths = [line for line in lines if line.startswith("path ")]
    require(len(paths) == END)
    for i, line in enumerate(paths):
        state = re.fullmatch(fr"path ms={i * 1000} omr_a=([01]) omr_b=([01]) route_a=([01]) route_b=([01])", line)
        require(state)
        if i == SWITCH - 1 or i >= END - 10:
            b = "1" if i < SWITCH or mode == "keep" else "0"
            medium = "0" if i < SWITCH and mode == "staged" else b
            require(state.groups() == ("1", b, "1", medium))

    replies = parse_replies(lines, require, keep=mode == "keep")
    return (initial, start, row["promoted_ms"], paths), replies, router


def parse_replies(lines, require, *, keep):
    replies = []
    for line in lines:
        if not line.startswith("transit "):
            continue
        match = re.fullmatch(r"transit id=(\d+) arrival_ms=(\d+) via=([AB-]) peer_ms=(-1|\d+)", line)
        require(match and int(match[1]) == len(replies) + 1)
        arrival, via, peer = int(match[2]), match[3], int(match[4])
        require((arrival == 0) == (via == "-"))
        require(peer == -1 or len(replies) * 1000 <= peer <= END * 1000)
        require(not arrival or 0 <= peer <= arrival <= END * 1000)
        require(keep or via != "B" or arrival < SWITCH * 1000)
        replies.append(Probe(arrival, via, peer))
    require(len(replies) == END)
    require(all(p.arrival for p in replies[-10:]))
    return replies


def before(trace, limit):
    # Compare only observations strictly before the first intervention.
    (initial, start, promotion, paths), replies, router = trace
    cutoff = limit * 1000
    observations = [(p.peer if p.peer < cutoff else -1,
                     (p.arrival, p.via) if p.arrival < cutoff else (0, "-"))
                    for p in replies[:limit]]
    roles = {node: ms for node, ms in router.items() if ms < cutoff}
    return initial, start, promotion, paths[:limit], observations, roles


def matched(build, seed):
    pair = {}
    for mode in MODES:
        path = build / "manager-transit" / f"{seed}-{mode}.log"
        with path.open("w") as stream:
            proc = subprocess.run([build / "openbr-manager-wire", "--settle-ms", "10",
                                   "--network-id-timeout", "30", "--isolate-s", "45",
                                   "--leader-omr", "shared", "--transit", mode],
                                  stdout=stream, stderr=subprocess.STDOUT, timeout=30,
                                  env=dict(os.environ, OT_NEXUS_SEED=str(seed)))
        if proc.returncode:
            raise RuntimeError(f"failed transit trial: {path}")
        pair[mode] = parse(path.read_text().splitlines(), mode, path)
        limit = SWITCH if mode == "withdraw" else LEAD
        if before(pair[mode], limit) != before(pair["keep"], limit):
            raise RuntimeError(f"unmatched pre-intervention transit: {path}")
    return pair


def spread(values):
    return f"{min(values)}/{median(values)}/{max(values)}" if values else "none"


def summarize(mode, traces):
    runs = [t[1] for t in traces]
    # Classify by send time. A temporal association does not prove a cause.
    misses = [(i * 1000, p.peer, router) for _, row, router in traces
              for i, p in enumerate(row) if i >= LEAD and not p.arrival]
    print(f"mode={mode} router_A_after_lead={sum(t[2]['a'] > LEAD * 1000 for t in traces)} "
          f"missing_peer_within_1s_of_peer_upgrade={sum(peer < 0 and 0 <= ms-r['peer'] < 1000 for ms, peer, r in misses)} "
          f"missing_reply_within_1s_of_A_upgrade={sum(peer >= 0 and 0 <= ms-r['a'] < 1000 for ms, peer, r in misses)}")
    for phase, start, end in (("isolated", 0, RESTORE), ("restored", RESTORE, LEAD),
                              ("lead", LEAD, SWITCH),
                              ("switched", SWITCH, END)):
        # Assign by request time. Late replies still count for their own probe.
        groups = [row[start:end] for row in runs]
        losses = [sum(not p.arrival for p in group) for group in groups]
        missing_peer = sum(p.peer == -1 for group in groups for p in group)
        first = [min(p.arrival for p in group if p.arrival) - start * 1000
                 for group, lost in zip(groups, losses) if lost < len(group)]
        print(f"mode={mode} phase={phase} probes={len(runs) * (end - start)} "
              f"lost={sum(losses)} missing_peer={missing_peer} missing_reply={sum(losses)-missing_peer} "
              f"losses_per_seed={spread(losses)} "
              f"seeds_with_reply={len(first)} first_arrival_ms={spread(first)}")
    # First arrival of the uninterrupted successful suffix, timed from
    # intervention. Count B by arrival time even for earlier requests.
    suffix = []
    for row in runs:
        last = max((i for i in range(SWITCH, END) if not row[i].arrival), default=SWITCH - 1)
        suffix.append(row[last + 1].arrival - SWITCH * 1000)
    late = [sum(p.via == "B" and p.arrival >= SWITCH * 1000 for p in row) for row in runs]
    print(f"mode={mode} successful_suffix_first_probe_arrival_ms={spread(suffix)} "
          f"B_at_or_after_switch={sum(late)} seeds_with_B={sum(bool(n) for n in late)} "
          f"final_10_replies={10 * len(runs)} final_10_via_A={sum(p.via == 'A' for row in runs for p in row[-10:])}")


def main(build):
    (build / "manager-transit").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        pairs = list(pool.map(lambda seed: matched(build, seed), range(1, 101)))
    print("Transit min/median/max, times relative to phase start, ingress B then A at 120 s")
    for mode in MODES:
        summarize(mode, [pair[mode] for pair in pairs])
    for mode, base in (("withdraw", "keep"), ("staged", "keep"), ("staged", "withdraw"),
                       ("promote", "withdraw"), ("promote", "keep")):
        delta = [sum(not p.arrival for p in pair[mode][1][LEAD:]) - sum(not p.arrival for p in pair[base][1][LEAD:])
                 for pair in pairs]
        print(f"losses from {LEAD}s {mode} minus {base}={spread(delta)} fewer={sum(n < 0 for n in delta)} "
              f"same={delta.count(0)} more={sum(n > 0 for n in delta)}")
    print("PASS  100 matched four-way shared-OMR transit trials with 10 final replies in each arm")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
