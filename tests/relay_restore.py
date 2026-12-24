"""Pair bidirectional relay restoration timings with an uninterrupted control."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess

import relay_frames


TIMINGS = (1, 3, 4, 5, 6)
HEADER = re.compile(r"relay interval_ms=1000 lost=([0-9a-f]{4}) survivor=([0-9a-f]{4}) mode=both")
PROBE = re.compile(r"relay probe=(\d+) dest=([0-9a-f]{4}) mac=([0-9a-f]{4}) after=([0-9a-f]{4}) "
                   r"reply=(\d+) original_reply=(\d+) peer_delta=0 relay_delta=(\d+)")


def parse(output, restore, *, managed=False, timed_control=False):
    events = [line for line in output.splitlines() if line.startswith(("relay probe=", "restore both "))]
    if len(events) != 11 or events[restore - 1] != f"restore both probe={restore}":
        raise ValueError("missing or mistimed radio restoration")
    lines = [line for line in output.splitlines() if line.startswith("relay ")]
    hops = [line for line in output.splitlines() if line.startswith("hop ")]
    header = HEADER.fullmatch(lines[0]) if len(lines) == 11 else None
    if not header or len(hops) != 10:
        raise ValueError("expected one relay header and ten probes")
    lost, survivor = header.groups()
    gateways = {lost, survivor}
    route = lost
    hop = None
    delivered, switches, indirect = [], [], Counter()
    for i, line in enumerate(lines[1:], 1):
        match = PROBE.fullmatch(line)
        if not match:
            raise ValueError(f"invalid relay observation {line}")
        probe, dest, mac, after, reply, original, delta = match.groups()
        hop = hop or mac
        routers = gateways | {hop}
        if (len(routers) != 3 or any(int(addr, 16) not in range(0, 0xfc00, 1024) for addr in routers)
                or mac != hop or dest != route or after not in gateways):
            raise ValueError(f"invalid router or discontinuous path {line}")
        # Both gateway handlers must identify the current probe. A single
        # nonzero ID supplies the delivery evidence, independent of lookup.
        # Managed controls can switch between request injection and reply.
        # The caller verifies the receipt against the per-frame trace.
        switched = managed and dest == survivor and after == lost and i >= restore
        if (int(probe) != i or (int(reply), int(original)) not in ((0, 0), (i, 0), (0, i))
                or (int(reply) and dest != survivor) or (int(original) and ((dest != lost and not switched) or i < restore))):
            raise ValueError(f"invalid relay delivery {line}")
        delivered.append("survivor" if int(reply) else "original" if int(original) else "lost")
        path = re.fullmatch(rf"hop probe={i} relay_next=(direct|alternate|none|peer)", hops[i - 1])
        if not path:
            raise ValueError("missing relay lookup")
        if path[1] != "direct":
            # The 25 s manager control also saw a missing route at probe 7.
            late = timed_control and managed and restore == 5 and i == 7 and path[1] == "none"
            if (i not in (5, 6) and not late) or dest != lost or delivered[-1] != "lost":
                raise ValueError(f"unexpected indirect relay path {line}")
            indirect[i, path[1]] += 1
        elif i >= restore and delivered[-1] == "lost":
            raise ValueError(f"missing reply after direct path restored {line}")
        if after != dest:
            switches.append(i)
        route = after
        # Direct retry expiries are cumulative on the relay, including
        # other traffic. The pinned fixture reaches at most four.
        if int(delta) != min(i, restore - 1, 4):
            raise ValueError(f"unexpected relay expiry count {line}")

    first = next((i for i, receiver in enumerate(delivered, 1) if receiver != "lost"), None)
    if restore <= 4:
        if first != restore or switches:
            raise ValueError("early restoration failed to retain the original gateway")
    elif first not in ((5, 6, 7, 8) if timed_control else (5, 6, 7)) or len(switches) > 2 or any(i < 4 for i in switches):
        raise ValueError("unexpected recovery after four relay expiries")
    if "lost" in delivered[first - 1:]:
        raise ValueError("delivery failed after first recovery")
    return ((lost, survivor, hop), list(zip(lines[1:], hops)), Counter(delivered), int(delta), first, switches, indirect)


def paired(build, seed):
    trials = {}
    for restore in TIMINGS:
        try:
            output = subprocess.check_output([build / "openbr-return-path", "--relay-restore", str(restore)],
                                             env=dict(os.environ, OT_NEXUS_SEED=str(seed)), text=True, timeout=30)
            routers, rows, *metrics = parse(output, restore)
            traced = subprocess.check_output([build / "openbr-relay-trace", "--relay-restore", str(restore)],
                                             env=dict(os.environ, OT_NEXUS_SEED=str(seed)), text=True, timeout=30)
            if seed == 2 and restore == 5:
                relay_frames.negative_controls(output, traced, restore, routers, rows)
            rows, outcomes = relay_frames.check(output, traced, restore, routers, rows)
            metrics.append(outcomes)
            for earlier, (baseline, previous, _) in trials.items():
                if routers != baseline or rows[:earlier - 1] != previous[:earlier - 1]:
                    raise ValueError("mismatched pre-restoration histories")
            trials[restore] = routers, rows, metrics
        except (ValueError, subprocess.SubprocessError) as error:
            raise ValueError(f"{seed=} {restore=}: {error}") from error
    return {restore: metrics for restore, (_, _, metrics) in trials.items()}


def sweep(build):
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(pool.map(lambda seed: paired(build, seed), range(1, 101)))
    for restore in TIMINGS:
        totals, first, switches, at_probe = Counter(), Counter(), Counter(), Counter()
        indirect, outcomes = Counter(), Counter()
        expiries = 0
        for run in runs:
            deliveries, delta, recovered, changes, paths, results = run[restore]
            outcomes.update(results)
            indirect.update(paths)
            totals.update(deliveries)
            expiries += delta
            first[recovered] += 1
            switches[len(changes)] += 1
            at_probe.update(changes)
        print(f"restore={restore} original={totals['original']} survivor={totals['survivor']} "
              f"lost={totals['lost']} relay_expiries={expiries} first_reply={dict(sorted(first.items()))} "
              f"switches_per_trial={dict(sorted(switches.items()))} switches_after_probe={dict(sorted(at_probe.items()))} "
              f"indirect={dict(sorted(indirect.items()))} outcomes={dict(sorted(outcomes.items()))}")
    paired_first = Counter((run[5][2], run[6][2]) for run in runs)
    print(f"first reply with restoration at probes 5 and 6 {dict(sorted(paired_first.items()))}")
    print("PASS  100 paired relay seeds, uninterrupted control and four restoration timings")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    sweep(parser.parse_args().build)
