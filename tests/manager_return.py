"""Match fixed and qualification-aware ingress after former-leader isolation."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys

from manager_transit import END, SWITCH, parse_replies, spread


def parse(log, checked, *, lines=None):
    if lines is None:
        lines = log.read_text().splitlines()

    def require(ok):
        if not ok:
            raise RuntimeError(f"invalid return trace: {log}")

    def single(prefix):
        matches = [line for line in lines if line.startswith(prefix)]
        require(len(matches) == 1)
        return matches[0]

    match = re.fullmatch(
        rf"qualification checked={int(checked)} router_ms=(\d+) qualified_ms=(\d+) installed_ms=(\d+) "
        r"published_ms=(\d+) committed_ms=(\d+) first_ms=(\d+) denied=(\d+) missed=(\d+) "
        r"via_a=(\d+) via_b=(\d+) retries=(\d+),(\d+),(\d+)", single("qualification "))
    require(match)
    router, qualified, installed, published, commit, first, denied, missed, a, b, *retry = map(int, match.groups())
    require(45000 < router <= qualified - 3000 and qualified <= installed <= published < END * 1000)
    require(qualified % 500 == 0 and single("router_a ") == f"router_a ms={router}")
    require(f"gate ms={qualified} running=1 role=3" in lines)
    require(single("leader_omr=") == "leader_omr=shared")
    replies = parse_replies(lines, require, keep=True)
    egress = {}
    for line in lines:
        if not line.startswith("return_blocked "):
            continue
        event = re.fullmatch(r"return_blocked id=(\d+) ms=(\d+)", line)
        require(event)
        index, time = int(event[1]) - 1, int(event[2])
        require(0 <= index < END and index not in egress)
        require(not replies[index].arrival and 0 <= replies[index].peer <= time < installed)
        egress[index] = time
    probes = [line for line in lines if line.startswith("return_probe ")]
    require(len(probes) == END)
    blocked = confirmed = 0
    arrivals = []
    for i, (line, reply) in enumerate(zip(probes, replies)):
        row = re.fullmatch(rf"return_probe id={i+1} ingress=([AB]) admit=([01]) witness=([01])", line)
        require(row)
        use_a, admit, witness = row[1] == "A", row[2] == "1", row[3] == "1"
        ms = i * 1000
        if i < SWITCH:
            require(not use_a and admit and not witness)
            continue
        if not admit:
            require(use_a and not checked and not reply.arrival and reply.peer == -1)
            blocked += 1
        if use_a and admit:
            require(ms >= installed)
        if checked:
            require(not use_a or ms >= published)
            require(witness == (use_a and not confirmed))
            if witness and 0 < reply.arrival <= ms + 1000:
                confirmed = ms + 1000
        else:
            require(use_a and not witness)
        if use_a and reply.arrival:
            arrivals.append(reply)
        if i >= END - 10:
            require(use_a)
    require(commit == confirmed and bool(commit) == checked)
    require(denied == blocked and missed == sum(not p.arrival for p in replies[SWITCH:]))
    require(arrivals and arrivals[0].arrival == first)
    require(a == sum(p.via == "A" for p in arrivals) and a + b == len(arrivals))
    # Ignore in-flight events that occur after the first possible intervention.
    limit = SWITCH * 1000
    history = [(p.peer if p.peer < limit else -1, (p.arrival, p.via) if 0 < p.arrival < limit else None)
               for p in replies[:SWITCH]]
    baseline = [single(k) for k in ("manager initial ", "start ", "promotion ", "timeout ")]
    baseline.extend((i, ms) for i, ms in egress.items() if ms < limit)
    peer_ms = int(single("router_peer ms=").split("=")[1])
    slot = (peer_ms + 999) // 1000
    require(0 < slot < END)
    mappings = []
    for line in lines:
        if line.startswith("mapping "):
            entry = re.fullmatch(r"mapping id=(\d+) child=(\d+) peer=(\d+) a=(-?\d+) b=(-?\d+)", line)
            require(entry and int(entry[1]) == slot + len(mappings) + 1)
            mappings.append(tuple(map(int, entry.groups()[1:])))
    require(len(mappings) == 3)
    diversion = [line for line in lines if line.startswith("divert ")]
    require(not diversion or diversion == [f"divert id={slot+1}"])
    losses = [i for i in range(SWITCH, END) if not replies[i].arrival]
    stats = dict(router=router, qualified=qualified, installed=installed, published=published,
                 commit=commit, first=first, denied=denied, missed=missed,
                 egress=sum(i >= SWITCH for i in egress), all_egress=len(egress),
                 near_peer=int(slot in losses), diverted=len(diversion),
                 via_a=a, via_b=b, retry_a=retry[0], retry_b=retry[1], retry_peer=retry[2])
    return (baseline, history), stats, (peer_ms, slot, probes, replies, mappings)


def compare_peer(checked, control, seed):
    peer_ms, slot, probes, replies, mappings = checked[2]
    _, _, alternate, responses, other = control[2]
    divert = slot >= SWITCH and "ingress=A" in probes[slot]
    if (peer_ms != control[2][0] or control[1]["diverted"] != divert or
            probes[:slot] != alternate[:slot] or replies[:slot] != responses[:slot]):
        raise RuntimeError(f"unmatched history before peer control: seed {seed}")
    if divert:
        if "ingress=B" not in alternate[slot]:
            raise RuntimeError(f"missing peer diversion: seed {seed}")
        child, peer, _, _ = mappings[0]
        # Compare the cached locator before each send with both observed roles.
        old, absent, current = [(child, peer, a, peer) for a in (child, -1, peer)]
        if (child == peer or mappings != [old, absent, current] or other != [old, old, absent] or
                replies[slot].peer != -1 or not replies[slot+1].arrival or
                not responses[slot].arrival or responses[slot+1].peer != -1 or
                "ingress=A" not in alternate[slot+1] or not responses[slot+2].arrival):
            raise RuntimeError(f"changed former-child mapping or loss sequence: seed {seed}")
    elif checked != control:
        raise RuntimeError(f"unexpected change without diversion: seed {seed}")


def run_mode(build, seed, mode):
    log = build / "manager-return" / f"{seed}-{mode}.log"
    binary = "openbr-manager-wire-contact" if mode.startswith(("leader-proof-", "leader-foreign-")) else "openbr-manager-wire"
    with log.open("w") as out:
        result = subprocess.run(
            [build / binary, "--settle-ms", "10", "--network-id-timeout", "30",
             "--isolate-s", "45", "--leader-omr", "shared", "--transit", mode],
            stdout=out, stderr=subprocess.STDOUT, env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
            timeout=30)
    if result.returncode:
        raise RuntimeError(f"failed return trial: {log}")
    return log


def run(build, seed):
    results = []
    for mode in ("fixed-return", "checked-return", "peer-return"):
        results.append(parse(run_mode(build, seed, mode), mode != "fixed-return"))
    if not results[0][0] == results[1][0] == results[2][0]:
        raise RuntimeError(f"unmatched history before switch: seed {seed}")
    compare_peer(results[1], results[2], seed)
    return tuple(result[1] for result in results)


def main(build):
    (build / "manager-return").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        trials = list(pool.map(lambda seed: run(build, seed), range(1, 101)))
    for mode, rows in zip(("fixed", "checked", "peer"), zip(*trials)):
        print(mode, "ms from isolation, min/median/max",
              *(f"{k}={spread([r[k] for r in rows])}" for k in
                ("router", "qualified", "installed", "published", "commit", "first")))
        print(mode, "totals", *(f"{k}={sum(r[k] for r in rows)}" for k in
                               ("denied", "missed", "egress", "all_egress", "near_peer", "diverted",
                                "via_a", "via_b", "retry_a", "retry_b", "retry_peer")))
    delta = [a["missed"] - b["missed"] for a, b, _ in trials]
    print("PASS  100 matched three-way former-leader returns",
          f"checked fewer/equal/more={sum(d > 0 for d in delta)}/{delta.count(0)}/{sum(d < 0 for d in delta)}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
