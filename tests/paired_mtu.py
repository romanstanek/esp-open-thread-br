"""Compare full-size overlapping and sequential peer probes across a staged handoff."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from leader_wire import decode_echo

PHASES = ("baseline", "split", "steered", "stopped", "restored", "reverse")
ROUTES = ("AA", "AA", "BB", "BB", None, "AA")
START_MS = (0, 6000, 22000, 28100, 94100, 110100)
PAYLOAD = {seq: bytes((seq + i) % 256 for i in range(48, 1280)) for seq in range(1, 37)}


def check_taps(lines, rows, delay):
    nodes = [line.split()[1:] for line in lines if line.startswith("nodes ")]
    if len(nodes) != 2 or nodes[0] != nodes[1] or len(set(nodes[0])) != 3:
        raise ValueError("inconsistent host and gateway identities")
    host, a, b = nodes[0]
    gateways = {"A": a, "B": b}
    ingress = (a, b, b, b, a, a)
    requests, replies, peers = {}, set(), {}
    last = -1
    for line in lines:
        if not line.startswith("tap "):
            continue
        _, stamp, src, dst, data = line.split()
        us, ip = int(stamp), bytes.fromhex(data)
        if us < last or len(ip) < 48:
            raise ValueError("invalid tap timestamp or packet")
        last = us
        if ip[40] == 134:
            continue  # Route advertisements are outside the echo comparison.
        request = ip[40] == 128
        ident, seq, payload = decode_echo(ip, request)
        if ident != 123 or payload != PAYLOAD.get(seq):
            raise ValueError("unexpected MTU echo identity or data")
        phase, pos = divmod(seq - 1, 6)
        if delay == 3000:
            stream, slot = divmod(pos, 3)
        else:
            slot, stream = divmod(pos, 2)
        row = rows[phase * 3 + slot]
        if request:
            if seq != len(requests) + 1 or src != host or dst != ingress[phase]:
                raise ValueError(f"unexpected request order or ingress {seq}")
            if seq == 1:
                origin, local = us, ip[8:24]
            if us != origin + (START_MS[phase] + slot * 1000 + stream * delay) * 1000:
                raise ValueError(f"unexpected request time {seq}")
            if (ip[8:24] != local or ip[24:32] != bytes.fromhex("fd11123400000000")
                    or local[:8] == ip[24:32] or peers.setdefault(stream, ip[24:40]) != ip[24:40]):
                raise ValueError(f"unexpected stream addresses {seq}")
            requests[seq] = us
        else:
            if (seq not in requests or seq in replies or dst != host or src != gateways[row[3][stream]]
                    or ip[8:24] != peers[stream] or ip[24:40] != local or us != requests[seq] + row[stream]):
                raise ValueError(f"unmatched reply time, path or identity {seq}")
            replies.add(seq)
    if replies != PAYLOAD.keys() or len(set(peers.values())) != 2:
        raise ValueError("incomplete two-peer MTU trace")


def capture(build, seed, order, delay, mode):
    command = [build / "openbr-stop-path", f"--paired-{mode}", order, str(delay)]
    result = subprocess.run(command, env=dict(os.environ, OT_NEXUS_SEED=str(seed), OPENBR_STOP_TAP="1"),
                            capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise ValueError(f"{mode} seed {seed} {order} {delay}: {result.stderr[-500:]}")
    return result.stdout.splitlines()


def parse(trace, delay, mode):
    lines = [line for line in trace if line.startswith("mtu ")]
    if len(lines) != 3 * len(PHASES) or "PASS  paired MTU probes through staged handoff" not in trace:
        raise ValueError("incomplete MTU summary")
    rows = []
    phases, routes = list(PHASES), list(ROUTES)
    if mode != "stop":
        phases[3] = "held"
    if mode == "equal":
        phases[2] = "equal"
        routes[2:4] = ["AA", "AA"]
    for index, line in enumerate(lines):
        phase, seq = divmod(index, 3)
        match = re.fullmatch(rf"mtu phase={phases[phase]} seq={seq} first_us=(\d+) second_us=(\d+) "
                             r"overlap_us=(\d+) returns=([AB]{2})", line)
        if not match or routes[phase] and match[4] != routes[phase]:
            raise ValueError(line)
        first, second, overlap = map(int, match.groups()[:3])
        if not (0 < first < 1000000 and 0 < second < 1000000
                and overlap == max(0, min(first - delay * 1000, second))):
            raise ValueError(line)
        if (delay < 1000) != (overlap > 0):
            raise ValueError(f"unexpected overlap at {delay} ms: {line}")
        rows.append((first, second, overlap, match[4]))
    check_taps(trace, rows, delay)
    return rows


def trial(build, seed, order, delay, mode):
    return parse(capture(build, seed, order, delay, mode), delay, mode)


def compare(build, count):
    offsets = (3000, 5, 68)

    def run(job):
        results = {}
        for delay in offsets:
            stop = trial(build, *job, delay, "stop")
            held = trial(build, *job, delay, "rollback")
            equal = trial(build, *job, delay, "equal")
            if stop[:9] != held[:9] or stop[:6] != equal[:6]:
                raise ValueError(f"unmatched pre-stop trials {job} delay {delay}")
            results[delay] = stop
            results[delay, "rollback"] = held
            results[delay, "equal"] = equal
        return results

    jobs = [(seed, order) for seed in range(1, count + 1) for order in ("x-first", "y-first")]
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(pool.map(run, jobs))
    for i, phase in enumerate(PHASES):
        for delay in offsets:
            pairs = [(run[delay][j], run[3000][j]) for run in runs for j in range(i * 3, i * 3 + 3)]
            changes = [a[k] - b[k] for a, b in pairs for k in (0, 1)]
            print(phase, delay, "returns", dict(Counter(a[3] for a, _ in pairs)),
                  "overlap", sum(a[2] > 0 for a, _ in pairs),
                  "later_slower", sum(a[1] > a[0] for a, _ in pairs),
                  "median_change_us", median(changes), "max_us", max(max(a[:2]) for a, _ in pairs))
    restored = PHASES.index("restored") * 3
    for delay in offsets:
        paths = Counter((r[delay][i][3], r[delay, "rollback"][i][3], r[delay, "equal"][i][3])
                        for r in runs for i in range(restored, restored + 3))
        print("restored stop / rollback / equal", delay, dict(paths))
    print(f"PASS  paired MTU handoff and restoration, {count} seeds, both peer orders and three offsets")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    compare(args.build, 100 if args.sweep else 5)
