"""Compare A forwarding rejection with downstream LAN loss while both gateways stay powered."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess


@dataclass
class Outcome:
    before: list
    before_rtts: dict
    promoted: bool
    outputs: list
    received: dict
    decisions: list
    rejected: dict


def compare_outage(case, loss, outage):
    if loss.before != outage.before or outage.before_rtts.items() - loss.before_rtts.items():
        raise ValueError(f"{case} unmatched gateway arrival through 9 s")
    if loss.received != outage.received or loss.decisions != outage.decisions:
        raise ValueError(f"{case} different host receipts or monitor decisions")


def trial(build, seed, order, mode, rule):
    policy = "early-host-gap11-" + rule
    label = f"{seed=} {order=} {mode=} {rule=}"
    proc = subprocess.run([build / "openbr-stop-path", "--mesh-load", policy, mode, order],
                          env=dict(os.environ, OT_NEXUS_SEED=str(seed)), timeout=30,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines = proc.stdout.splitlines()
    if proc.returncode or not lines or lines[-1] != "monitor_healthy 26":
        raise ValueError(f"{label} missing healthy baseline {proc.stdout[-500:]}")

    def require(condition, reason):
        if not condition:
            raise ValueError(f"{label} {reason}")

    def rows(name, count):
        items = [line.split()[1:] for line in lines if line.startswith(name + " ")]
        require(len(items) == count, f"expected {count} {name} records")
        return items

    require(not any(s.startswith(("late ", "offline ", "peer_fade ", "cut_restored ", "peer_dispatch "))
                    for s in lines), "unexpected impairment, reboot or late packet")
    routes, = rows("host_routes", 1)
    require(len(routes) == 2 and all(18000 < int(ms) <= 1800000 for ms in routes), "short route lifetime")
    sends = rows("host_send", 18)
    admissions = rows("host_route", 18)
    probes = rows("cut_probe", 18)
    returns = rows("host_return", 18)
    lan = rows("lan_result", 18)
    checks = rows("peer_sent", 8)
    witnesses = rows("witness", 8)
    monitors = rows("monitor", 8)
    masks = [0, 0]
    streak = [0, 0]
    drops = {7, 8, 9, 10}
    if mode in ("healthy-loss", "healthy-outage"):
        drops.update((12, 13))
    rejected = {}
    refused = sorted(drops) if mode == "healthy-outage" else []
    for seq, event, local in zip(refused, rows("host_reject", len(refused)),
                                 rows("rejected", len(refused)), strict=True):
        number, elapsed = map(int, event)
        arrival = elapsed - (seq - 7) * 1000000
        require(number == seq and 0 < arrival <= 500000 and local == [f"after_us={elapsed}"],
                f"bad gateway rejection {seq}")
        rejected[seq] = arrival
    high = False
    received = {}
    outputs = []
    before = [routes]
    before_rtts = {}
    # The only round with two missing heartbeats ends at 9 s. Before
    # that decision compare arrivals at A even when its forwarding is off.
    for tick in range(36):
        if tick % 2 == 0:
            i = tick // 2
            seq = i + 5
            peer = (i % 2) ^ (order == "y-first")
            accepted = seq != 11
            require(sends[i] == [str(seq), str(peer), str(i * 1000000)], f"bad send {seq}")
            require(admissions[i] == [str(seq), "1", str(int(accepted)), "0"], f"bad ingress {seq}")
            number, target, route, retries, rtt = map(int, probes[i])
            require(number == seq and target == peer and retries >= 0, f"bad probe {seq}")
            number, size, emitted, receipt = map(int, lan[i])
            require(number == seq and size == 1280, f"bad LAN probe {seq}")
            if not accepted:
                require((route, rtt, emitted, receipt) == (2, 0, 0, 0) and returns[i] == ["11", "-"],
                        "traffic for unadmitted request")
                if rule == "reset":
                    streak[peer] = 0
            else:
                masks[peer] |= 1 << seq
                require(route in (0, 1) and (high or route == 0) and returns[i] == [str(seq), "AB"[route]],
                        f"unexpected reply path {seq}")
                if seq in rejected:
                    require(route == 0 and (rtt, emitted, receipt) == (0, 0, 0),
                            f"output for rejected reply {seq}")
                else:
                    outputs.append("AB"[route])
                    require(0 < emitted <= 500000 and 0 < rtt <= 500 and abs(rtt * 1000 - emitted) < 1000,
                            f"bad gateway output time {seq}")
                require(receipt == (0 if seq in drops else emitted), f"unexpected LAN receipt {seq}")
                if receipt:
                    received[seq] = receipt
                streak[peer] = 0 if receipt else streak[peer] + 1
            if tick < 18:
                before.append((probes[i][:-1], returns[i], rejected.get(seq, emitted)))
                if seq not in rejected:
                    before_rtts[seq] = rtt
        if tick % 3 != 2 or tick >= 24:
            continue
        index = tick // 3
        sent = 3 if index and not high else 0
        require(checks[index] == [str(index), str(sent)], f"bad check schedule {index}")
        number, x, y, mask = map(int, witnesses[index])
        require(number == index and [x, y] == streak and 0 <= mask <= sent, f"bad witness {index}")
        heartbeat = int(index not in (4, 5))
        if index <= 5:
            before.append((sent, mask, heartbeat))
        high |= index == 5 and min(streak) >= 3 and mask == 3
        require(monitors[index] == [str(index), str(heartbeat), str(int(high))], f"bad decision {index}")
    require(rows("host_admit", 1) == [[f"x={masks[0]:016x}", f"y={masks[1]:016x}", "elapsed_us=18000000"]],
            "survivor admission mask mismatch")
    return Outcome(before, before_rtts, high, outputs, received, list(zip(checks, witnesses, monitors)), rejected)


def sweep(build, seeds):
    cuts = [(seed, order) for seed in seeds for order in ("x-first", "y-first")]
    reference = None
    losses = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for mode in ("healthy-clear", "healthy-loss", "healthy-outage"):
            for rule in ("reset", "keep"):
                jobs = [pool.submit(trial, build, seed, order, mode, rule) for seed, order in cuts]
                runs = [job.result() for job in jobs]
                if reference is None:
                    reference = runs
                if mode == "healthy-loss":
                    losses[rule] = runs
                if mode == "healthy-outage":
                    for case, loss, outage in zip(cuts, losses[rule], runs, strict=True):
                        compare_outage((case, rule), loss, outage)
                for case, base, run in zip(cuts, reference, runs, strict=True):
                    if run.before != base.before or (mode != "healthy-outage" and run.before_rtts != base.before_rtts):
                        raise ValueError(f"{case} {mode} {rule} unmatched evidence through 9 s")
                print(mode, rule, "trials", len(runs), "promoted without cut", sum(r.promoted for r in runs),
                      "B admissions", 17 * len(runs), "A outputs", sum(r.outputs.count("A") for r in runs),
                      "B outputs", sum(r.outputs.count("B") for r in runs),
                      "A rejections", sum(len(r.rejected) for r in runs),
                      "LAN receipts", sum(len(r.received) for r in runs),
                      "last pair", sum({21, 22} <= r.received.keys() for r in runs), flush=True)
    print(f"PASS  {len(cuts)} matched no-cut cases per arm with a selected but unadmitted request")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    sweep(args.build, range(801, 826) if args.sweep else (701, 702, 704))
