"""Compare fresh peer checks after a cut and a transient X-to-survivor outage."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess

POLICIES = ("miss-first", "heartbeat-only", "retry-first", "prompt-first", "early-first")
HOST = {"host-now": 0, "host-one": 2, "host-three": 6, "host-six": 12, "host-sticky": 36, "host-delay": 0}
GAPS = {f"host-gap{seq}-{rule}": seq for seq in (10, 11) for rule in ("reset", "keep")}


@dataclass
class Outcome:
    prefix: list
    decision: int | None
    timely: set
    both_ms: int | None
    before_promotion: list
    check_pairs: int
    lan: set
    host_trace: tuple


def trial(build, seed, order, policy, mirror=False):
    label = f"{seed=} {order=} {policy=} {mirror=}"
    proc = subprocess.run([build / "openbr-stop-path", "--mesh-load", policy, "detect-y" if mirror else "detect", order],
                          env=dict(os.environ, OT_NEXUS_SEED=str(seed)), timeout=30,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines = proc.stdout.splitlines()
    rows = [line.split() for line in lines if line.startswith(
        ("cut_", "monitor", "witness", "peer_fade", "peer_sent", "late ", "offline "))]
    if proc.returncode or not rows or rows[-1] != lines[-1].split():
        raise ValueError(f"{label} incomplete trial {proc.stdout[-400:]}")
    stagger = policy.startswith("stagger-")
    gated = policy.startswith("gated-")
    policy = policy.removeprefix("stagger-").removeprefix("gated-")
    cadence, _, base = policy.partition("-")
    one_hz = cadence in ("early", "late", "single") and base.startswith("host-")
    phase = int(one_hz and cadence == "late")
    if one_hz:
        policy = base
    gap = GAPS.get(policy) if one_hz else None
    host = policy in HOST or policy == "host-six-plus" or gap is not None
    lan = policy.startswith("lan-") or host
    if host:
        routes, = [line.split() for line in lines if line.startswith("host_routes ")]
        if len(routes) != 3 or not all(18000 < int(t) <= 1800000 for t in routes[1:]):
            raise ValueError(f"{label} missing routes for the observation window")
        admissions = [line.split() for line in lines if line.startswith("host_route ")]
        sends = [line.split() for line in lines if line.startswith("host_send ")]
        fallback_us = 6000001 if policy == "host-six-plus" else HOST["host-three" if gap else policy] * 500000
        if len(admissions) != (18 if one_hz else 36) or len(sends) != (18 if one_hz else 0):
            raise ValueError(f"{label} incomplete host evidence")
    adaptive = policy in ("follow-small", "lan-small")
    follow = policy in ("follow", "follow-quiet", "follow-extend") or adaptive or lan
    ticks = 36 if follow else 24
    slots = ticks // 2 if one_hz else ticks
    end = rows.pop()
    if len(end) != 3 or end[:2] != ["cut_restored", str(slots + 8)] or not 0 < int(end[2]) <= 210000:
        raise ValueError(f"{label} missing restoration")
    rounds = 4 if policy == "miss-first" else 8
    decision = None
    first = {}
    streak = [0, 0]
    timely, missing, rejected = set(), set(), set()
    masks = [0, 0]
    dispatches = [line.split() for line in lines if line.startswith("peer_dispatch ")]
    expected_dispatches = []
    # Pair the runs through the first decision with the same actual radio fault.
    prefix = [row for row in rows if row[0] != "cut_size"][:13 if follow else 11]
    pairs = 0
    trace = list(rows)
    boundary = None
    for tick in range(ticks):
        if tick % 3 == 0:
            ready = not gated or tick == 3 or min(streak) >= 2
        if not one_hz or tick % 2 == phase:
            slot = tick // 2 if one_hz else tick
            expected_peer = (0 if cadence == "single" else slot % 2) ^ (order == "y-first")
            if adaptive:
                size = 56 if 6 <= slot < 24 and decision is None else 1280
                if rows.pop(0) != ["cut_size", str(slot + 5), str(size)]:
                    raise ValueError(f"{label} unexpected probe size at slot {slot}")
            probe = rows.pop(0)
            seq, peer, route, retries, rtt = map(int, probe[1:])
            if (probe[0] != "cut_probe" or seq != slot + 5 or peer != expected_peer
                    or route not in (0, 1, 2) or retries < 0 or not 0 <= rtt <= 500):
                raise ValueError(f"{label} bad probe {probe}")
            if route == 2:
                missing.add(seq)
            if rtt:
                if route != 1 or decision is None:
                    raise ValueError(f"{label} unexpected return {probe}")
                timely.add(seq)
                if tick < 24:
                    first.setdefault(peer, tick * 500 + rtt)
            selected = not host or tick * 500000 >= fallback_us
            admitted = selected and seq != gap
            if not admitted:
                rejected.add(seq)
            elif one_hz:
                masks[peer] |= 1 << seq
            if one_hz and sends[slot] != ["host_send", str(seq), str(peer), str(tick * 500000)]:
                raise ValueError(f"{label} unexpected host send {sends[slot]}")
            if host:
                delay = "100000" if policy == "host-delay" else "0"
                if (admissions[slot] != ["host_route", str(seq), str(int(selected)), str(int(admitted)), delay]
                        or (not admitted and (route != 2 or rtt))):
                    raise ValueError(f"{label} invalid ingress for {seq=}")
            if seq != gap or policy.endswith("-reset"):
                streak[peer] = streak[peer] + 1 if admitted and not rtt else 0
        if tick == 4:
            fade = rows.pop(0)
            if fade[:3] != ["peer_fade", "1", str(int(mirror))] or int(fade[3]) <= 0:
                raise ValueError(f"{label} missing impairment")
        index = tick // 3
        extend = policy == "follow-extend" and decision is None
        if (index >= rounds and not extend) or tick % 3 != 2:
            continue
        if follow:
            scheduled = ready and index > 0 and (decision is None or (policy == "follow" and index % 2))
            sent = 3 if scheduled else 0
            if rows.pop(0) != ["peer_sent", str(index), str(sent)]:
                raise ValueError(f"{label} unexpected peer check schedule")
            pairs += int(bool(scheduled))
            if scheduled and stagger and index >= 2:
                for i in range(2):
                    tick_id = index * 3 + i
                    target = (tick_id % 2) ^ (order == "y-first") ^ 1
                    expected_dispatches.append(["peer_dispatch", str(index), str(target),
                                                str(tick_id * 500000 + 250000)])
        witness = rows.pop(0)
        mask = int(witness[-1])
        extra = policy not in ("miss-first", "heartbeat-only", "retry-first") and index and decision is None
        if (witness[:-1] != ["witness", str(index), *map(str, streak)] or not 0 <= mask <= 3
                or (index == 1 and mask != (1 if mirror else 2)) or (not index % 2 and not extra and mask)
                or (follow and mask & ~sent)
                or (policy == "heartbeat-only" and index >= 4 and mask)):
            raise ValueError(f"{label} unexpected peer evidence {witness}")
        if decision is None and mask == 3 and min(streak) >= 3:
            decision = (index + 1) * 1500
        if rows.pop(0) != ["monitor", str(index), "0", str(int(decision is not None))]:
            raise ValueError(f"{label} unexpected promotion at round {index}")
        if boundary is None and (index == 7 or decision is not None):
            boundary = len(trace) - len(rows)
    if dispatches != expected_dispatches:
        raise ValueError(f"{label} incorrect peer dispatch timing or target")
    if one_hz:
        observations = [line for line in lines if line.startswith("host_admit ")]
        if observations != [f"host_admit x={masks[0]:016x} y={masks[1]:016x} elapsed_us=18000000"]:
            raise ValueError(f"{label} survivor trace disagrees with expected admissions")
    # Later observations cannot retroactively satisfy a 500 ms deadline.
    delayed, offline = set(), set()
    for row in rows:
        seq = int(row[1])
        if not 5 <= seq <= slots + 4 or seq in timely or seq in rejected:
            raise ValueError(f"{label} unmatched delayed observation {row}")
        if row[0] == "offline" and seq not in offline and int(row[2]) >= 0:
            offline.add(seq)
        elif row[0] == "late" and seq not in delayed:
            request, reply = map(int, row[2:])
            if ((seq in missing) != (request > 500) or request <= 0 or max(request, reply) <= 500
                    or (reply and (reply <= request or seq in offline))):
                raise ValueError(f"{label} inconsistent timing {row}")
            delayed.add(seq)
        else:
            raise ValueError(f"{label} extra observation {row}")
    if (seed, order, policy, mirror) == (86, "x-first", "phase250", False):
        if 24 not in missing or ["late", "24", "501", "673"] not in rows:
            raise ValueError("lost sub-millisecond deadline regression")
    if adaptive:
        # No small request may count. Every full-size request from
        # promotion onward must return within its original wired slot.
        if decision is None or len(first) != 2 or timely != set(range(5 + decision // 500, 5 + slots)):
            raise ValueError(f"{label} incomplete full-size recovery {decision=} {timely=}")
    receipts = set()
    if lan:
        results = [line.split() for line in lines if line.startswith("lan_result ")]
        if len(results) != slots:
            raise ValueError(f"{label} incomplete LAN observations")
        for seq, row in enumerate(results, 5):
            number, size, emitted, received = map(int, row[1:])
            small = adaptive and 11 <= seq <= 28 and (decision is None or (seq - 5)*500 < decision)
            sent_tick = 2 * (seq - 5) + phase if one_hz else seq - 5
            if (number != seq or size != (56 if small else 1280)
                    or (seq in rejected and (emitted or received))
                    or (seq in timely) != (0 < emitted <= 500000)
                    or not 0 <= emitted <= (36 - sent_tick)*500000):
                raise ValueError(f"{label} inconsistent gateway output {row}")
            expected = emitted
            if seq == 39 and policy in ("lan-drop", "lan-at", "lan-late"):
                if seq not in timely:
                    raise ValueError("missing control packet")
                expected = {"lan-drop": 0, "lan-at": 500000, "lan-late": 500001}[policy]
            if received != expected:
                raise ValueError(f"{label} inconsistent LAN delivery {row}")
            if 0 < received <= 500000:
                receipts.add(seq)
    evidence = tuple(line for line in lines if line.startswith(
        ("cut_", "monitor", "witness", "peer_", "late ", "offline ", "lan_result ", "host_"))) if host else ()
    return Outcome(prefix, decision, timely, max(first.values()) if len(first) == 2 else None,
                   trace[:boundary] if follow else [], pairs, receipts, evidence)


def sweep(build, seeds, policies=POLICIES, mirror=False):
    pairs = [(seed, order) for seed in seeds for order in ("x-first", "y-first")]
    baseline = None
    delivered = {}
    reference = None
    with ThreadPoolExecutor(max_workers=4) as pool:
        for policy in policies:
            jobs = [pool.submit(trial, build, seed, order, policy, mirror) for seed, order in pairs]
            outcomes = [job.result() for job in jobs]
            prefix = [r.prefix for r in outcomes]
            decisions = [r.decision for r in outcomes]
            timely = [len(r.timely) for r in outcomes]
            both = [r.both_ms for r in outcomes]
            if baseline is None:
                baseline = prefix
            if prefix != baseline:
                raise ValueError("different probe outcomes before the policies diverge")
            receipts = [t for t in both if t is not None]
            delivered[policy] = len(receipts)
            if policy == "early-first":
                reference = both
            changes = ""
            if reference is not None:
                gains = sum(a is None and b is not None for a, b in zip(reference, both))
                losses = sum(a is not None and b is None for a, b in zip(reference, both))
                changes = f"paired gains {gains} losses {losses}"
            print("Y" if mirror else "X", policy, "no promotion", decisions.count(None),
                  "at deadline", decisions.count(12000),
                  "timely", sum(timely), "both", len(receipts), "range ms",
                  (min(receipts), max(receipts)) if receipts else None, changes, flush=True)
    if policies == POLICIES and (delivered["retry-first"] <= delivered["heartbeat-only"]
                                or delivered["early-first"] <= delivered["miss-first"]):
        raise ValueError("fresh peer checks did not improve two-peer recovery")
    print(f"PASS  {len(pairs)} matched cuts per schedule with restored forwarding")


def follow_pair(build, seed, order, mirror):
    normal, quiet = (trial(build, seed, order, policy, mirror) for policy in ("follow", "follow-quiet"))
    if normal.before_promotion != quiet.before_promotion or normal.decision != quiet.decision:
        raise ValueError(f"{seed=} {order=} {mirror=} different traffic before promotion")
    adaptive = trial(build, seed, order, "follow-small", mirror)
    if adaptive.prefix != quiet.prefix:
        raise ValueError("different radio fault before reducing the wired payload")
    extended = None
    if quiet.decision is None:
        extended = trial(build, seed, order, "follow-extend", mirror)
        if extended.before_promotion != quiet.before_promotion or extended.both_ms is not None:
            raise ValueError("late check changed the original decision window")
    return normal, quiet, adaptive, extended


def followup(build, seeds, mirror):
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(follow_pair, build, seed, order, mirror)
                for seed in seeds for order in ("x-first", "y-first")]
        normal, quiet, adaptive, extended = zip(*(job.result() for job in jobs))
    for label, runs in (("normal", normal), ("quiet", quiet), ("adaptive", adaptive)):
        both = [r.both_ms for r in runs if r.both_ms is not None]
        print("Y" if mirror else "X", label, "pairs", sum(r.check_pairs for r in runs),
              "promotions", sum(r.decision is not None for r in runs),
              "both", len(both), "range", (min(both), max(both)) if both else None,
              "timely", sum(len(r.timely & set(range(5, 29))) for r in runs),
              "last four", sum(set(range(25, 29)) <= r.timely for r in runs),
              "follow-up replies", sum(len(r.timely & set(range(29, 41))) for r in runs),
              "unbroken follow-up", sum(set(range(29, 41)) <= r.timely for r in runs), flush=True)
    for window in (set(range(25, 29)), set(range(29, 41))):
        gains = sum(not window <= n.timely and window <= q.timely for n, q in zip(normal, quiet))
        losses = sum(window <= n.timely and not window <= q.timely for n, q in zip(normal, quiet))
        print("paired", len(window), "slots gained", gains, "lost", losses)
    extra = [r for r in extended if r is not None]
    print("unpromoted at 12s", len(extra), "late promotions", [r.decision for r in extra],
          "final four complete", sum(set(range(37, 41)) <= r.timely for r in extra))
    print(f"PASS  {len(normal)} matched promotion histories and restored pairs")


def lan_sweep(build, seeds):
    for policy in ("lan-drop", "lan-at", "lan-late"):
        control = trial(build, 401, "x-first", policy)
        if control.timely - control.lan != (set() if policy == "lan-at" else {39}):
            raise ValueError("gateway output mistaken for a LAN receipt")
    with ThreadPoolExecutor(max_workers=4) as pool:
        for mirror in (False, True):
            baseline = None
            for policy in ("lan-full", "lan-high", "lan-small"):
                jobs = [pool.submit(trial, build, seed, order, policy, mirror)
                        for seed in seeds for order in ("x-first", "y-first")]
                runs = [job.result() for job in jobs]
                if baseline is None:
                    baseline = [r.prefix for r in runs]
                if baseline != [r.prefix for r in runs]:
                    raise ValueError("different initial outage")
                # Alternating targets make even and odd sequences distinct peers.
                recovered = [len({s % 2 for s in r.lan if s <= 28}) == 2 for r in runs]
                if policy == "lan-full":
                    reference = recovered
                gains = sum(b and not a for a, b in zip(reference, recovered))
                losses = sum(a and not b for a, b in zip(reference, recovered))
                print("Y" if mirror else "X", policy, "promoted", sum(r.decision is not None for r in runs),
                      "both", sum(recovered), "paired gains", gains, "losses", losses,
                      "last four", sum(set(range(25, 29)) <= r.lan for r in runs),
                      "complete tail", sum(set(range(29, 41)) <= r.lan for r in runs),
                      "timely", sum(len(r.lan) for r in runs), flush=True)
    print(f"PASS  {len(seeds)*4} cuts per LAN schedule and three receipt controls")


def host_sweep(build, seeds, policies=HOST):
    with ThreadPoolExecutor(max_workers=4) as pool:
        for policy in policies:
            jobs = [pool.submit(trial, build, seed, order, policy, mirror)
                    for seed in seeds for order in ("x-first", "y-first") for mirror in (False, True)]
            runs = [job.result() for job in jobs]
            promotions = [r.decision for r in runs if r.decision is not None]
            if policy == "host-sticky" and (promotions or any(r.lan for r in runs)):
                raise ValueError("stale first hop credited as survivor traffic")
            if any(t < HOST[policy] * 500 + 3000 for t in promotions):
                raise ValueError("promotion before six accepted probes")
            unbroken = sum(r.decision is not None and
                           r.lan == set(range(5 + r.decision // 500, 41)) for r in runs)
            # The three-second control first admits sequence 11. At
            # second six it has exactly three misses per peer. Require
            # every slot starting with sequence 17, including the tail.
            if policy == "host-three" and any(
                    r.decision != 6000 or r.lan != set(range(17, 41)) for r in runs):
                raise ValueError("three-second control lost continuous full-size recovery")
            print(policy, "promoted", len(promotions), "range ms",
                  (min(promotions), max(promotions)) if promotions else None,
                  "both", sum(len({s % 2 for s in r.lan if s <= 28}) == 2 for r in runs),
                  "tail", sum(set(range(29, 41)) <= r.lan for r in runs),
                  "unbroken", unbroken,
                  "timely", sum(len(r.lan) for r in runs), flush=True)
    print(f"PASS  {len(seeds)*4} simulated cuts per host schedule, both routes observed")


def cadence_sweep(build, seeds, candidate=None):
    # Fallback at 6 s admits six probes before the last decision. One
    # microsecond later only the half-second phase still has six.
    cases = [(phase, policy) for policy in ("three", "six", "six-plus")
             for phase in ("early", "late")] + [("single", "now")]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for phase, policy in cases:
            name = f"{phase}-host-{policy}"
            prefixes = ("", candidate + "-") if candidate else ("",)
            jobs = [pool.submit(trial, build, seed, order, prefix + name, mirror)
                    for seed in seeds for order in ("x-first", "y-first") for mirror in (False, True)
                    for prefix in prefixes]
            runs = [job.result() for job in jobs]
            original = runs[::len(prefixes)]
            if policy == "three" and 704 in seeds:
                # X first, Y fade. Alternating successful checks in
                # different rounds must never form one fresh pair.
                case = original[4 * seeds.index(704) + 1]
                masks = [int(row[-1]) for row in case.before_promotion if row[0] == "witness"][5:]
                expected = (9000, [3]) if phase == "early" else (None, [1, 2, 0])
                if (case.decision, masks) != expected:
                    raise ValueError(f"{name} changed seed 704 peer-check evidence")
            blocked = phase == "single" or (phase, policy) == ("early", "six-plus")
            earliest = 9000 if policy == "three" else 12000
            if any(r.decision is not None and (blocked or r.decision < earliest) for r in runs):
                raise ValueError(f"{name} promoted without three admitted misses per peer")
            if phase == "late":
                if policy == "six":
                    reference = runs
                elif policy == "six-plus" and runs != reference:
                    raise ValueError("identical admission schedules diverged")
            if blocked and any(r.lan for r in runs):
                raise ValueError("unpromoted survivor returned traffic")
            if candidate:
                compare_schedules(candidate, name, earliest, original, runs[1::2])
                continue
            promoted = sum(r.decision is not None for r in runs)
            if not blocked and not promoted:
                raise ValueError(f"{name} failed to promote any survivor")
            complete = sum(r.lan == set(range(5 + earliest // 1000, 23)) for r in runs)
            print(name, "trials", len(runs), "promoted", promoted, "continuous from", earliest,
                  complete, "timely", sum(len(r.lan) for r in runs),
                  "last pair", sum({21, 22} <= r.lan for r in runs),
                  "decisions", dict(Counter(r.decision for r in runs)), flush=True)
    print("PASS  1 Hz paired checks (original, candidate, gains, losses)" if candidate else
          "PASS  1 Hz host probes with fixed decision clock and single-peer control")


def gap_sweep(build, seeds):
    """Drop one selected request before survivor admission, at 1 Hz total."""
    cuts = [(seed, order, mirror) for seed in seeds for order in ("x-first", "y-first")
            for mirror in (False, True)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for phase in ("early", "late"):
            for gap in (10, 11):
                name = f"{phase}-host-gap{gap}"
                jobs = [pool.submit(trial, build, seed, order, f"{name}-{rule}", mirror)
                        for seed, order, mirror in cuts for rule in ("reset", "keep")]
                runs = [job.result() for job in jobs]
                reset, keep = runs[::2], runs[1::2]
                for cut, a, b in zip(cuts, reset, keep, strict=True):
                    # The gap itself is the same up to and including the
                    # missed request. Only the following streak update differs.
                    stop = next(i for i, line in enumerate(a.host_trace)
                                if line.startswith(f"cut_probe {gap} ")) + 1
                    if a.host_trace[:stop] != b.host_trace[:stop]:
                        raise ValueError(f"{name} {cut} unmatched gap")
                    # Until the first promotion, both runs have identical
                    # traffic and fresh check masks despite different streaks.
                    n = min(len(a.before_promotion), len(b.before_promotion))
                    for x, y in zip(a.before_promotion[:n-1], b.before_promotion[:n-1], strict=True):
                        if x != y and not (x[0] == y[0] == "witness" and x[-1] == y[-1]):
                            raise ValueError(f"{name} {cut} changed evidence before promotion")
                for rule, group in (("reset", reset), ("keep", keep)):
                    # Independent bounds from the third remaining visit to
                    # the affected peer, rounded up to the next 1.5 s tick.
                    earliest = (12000 if gap == 10 else 13500) if rule == "reset" else (
                        12000 if gap == 11 and phase == "late" else 10500)
                    if any(r.decision is not None and r.decision < earliest for r in group):
                        raise ValueError(f"{name} {rule} promoted before {earliest} ms")
                    print(name, rule, "trials", len(group),
                          "promoted", sum(r.decision is not None for r in group),
                          "decisions ms", dict(Counter(r.decision for r in group)),
                          "timely", sum(len(r.lan) for r in group),
                          "last pair", sum({21, 22} <= r.lan for r in group), flush=True)
                pairs = [({21, 22} <= a.lan, {21, 22} <= b.lan) for a, b in zip(reset, keep)]
                print(name, "last pair gains", pairs.count((False, True)),
                      "losses", pairs.count((True, False)), flush=True)
    print(f"PASS  {len(cuts)} matched cuts per phase and gap, reset versus retained streak")


def compare_schedules(candidate, name, earliest, original, changed):
    """Require identical initial radio faults before varying the retry schedule."""
    pairs = list(zip(original, changed, strict=True))
    for a, b in pairs:
        stop = a.host_trace.index("monitor 1 0 0") + 1
        if a.host_trace[:stop] != b.host_trace[:stop]:
            raise ValueError(f"{name} unmatched initial fault")

    def compare(metric):
        scores = [(metric(a), metric(b)) for a, b in pairs]
        return (sum(a for a, b in scores), sum(b for a, b in scores),
                sum(b and not a for a, b in scores), sum(a and not b for a, b in scores))

    full = set(range(5 + earliest // 1000, 23))
    print(candidate, name, "pairs sent", sum(a.check_pairs for a in original),
          sum(b.check_pairs for b in changed), "paired", len(pairs),
          "promoted", compare(lambda r: r.decision is not None),
          "earliest", compare(lambda r: r.decision == earliest),
          "continuous", compare(lambda r: r.lan == full),
          "last pair", compare(lambda r: {21, 22} <= r.lan), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--spacing", action="store_true", help="compare dispatch and peer order, then fresh seeds")
    modes.add_argument("--followup", action="store_true", help="compare traffic after promotion")
    modes.add_argument("--confirm", action="store_true", help="check adaptive recovery on separate seeds")
    modes.add_argument("--lan", action="store_true", help="measure receipt at the simulated wired host")
    modes.add_argument("--host", action="store_true", help="model host fallback using captured route lifetimes")
    modes.add_argument("--host-confirm", action="store_true", help="repeat early fallback on separate seeds")
    modes.add_argument("--cadence", action="store_true", help="alternate peers at 1 Hz total")
    modes.add_argument("--stagger", action="store_true", help="compare 1 Hz checks offset by 250 ms")
    modes.add_argument("--gated", action="store_true", help="defer retry pairs until each peer has two misses")
    modes.add_argument("--gap", action="store_true", help="reset or retain misses on one unadmitted request")
    args = parser.parse_args()
    if args.gap:
        gap_sweep(args.build, range(801, 826) if args.sweep else (701, 702, 704))
    elif args.stagger or args.gated:
        cadence_sweep(args.build, range(801, 826) if args.sweep else (701, 702, 704),
                      "stagger" if args.stagger else "gated")
    elif args.cadence:
        cadence_sweep(args.build, range(701, 801) if args.sweep else (701, 702, 704))
    elif args.host_confirm:
        host_sweep(args.build, range(601, 701) if args.sweep else (601, 602),
                   ("host-now", "host-one", "host-three"))
    elif args.host:
        host_sweep(args.build, range(501, 601) if args.sweep else (501, 502))
    elif args.lan:
        lan_sweep(args.build, range(401, 501) if args.sweep else (401, 402))
    elif args.confirm:
        seeds = range(301, 401) if args.sweep else (301, 302)
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = [pool.submit(trial, args.build, seed, order, "follow-small", mirror)
                    for seed in seeds for order in ("x-first", "y-first") for mirror in (False, True)]
            runs = [job.result() for job in jobs]
            print("PASS  adaptive full-size recovery", len(runs), "trials",
                  sum(len(r.timely) for r in runs), "timely replies, both by ms",
                  max(r.both_ms for r in runs))
    elif args.followup:
        for mirror in (False, True):
            followup(args.build, range(201, 301) if args.sweep else (201, 205), mirror)
    elif args.spacing:
        compare = ("early-first", "phase250", "opposite", "opposite250")
        sweep(args.build, range(1, 101) if args.sweep else (1, 68, 86),
              compare + ("phase125", "phase375"))
        for mirror in (False, True):
            sweep(args.build, range(101, 201) if args.sweep else (101, 102), compare, mirror)
    else:
        sweep(args.build, range(1, 101) if args.sweep else (1, 4, 21, 62))
