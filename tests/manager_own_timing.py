"""Compare immediate and held traffic after a role-gated leader restores its own OMR."""
import argparse
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from manager_renumber import gate_trace, parse


SEEDS = (16, 23, 55, 57, 85)
# First local route observation after installation, in seed order.
DELAYS = {500: (400, 1100, 1000, 2700, 2200), 100: (600, 1200, 1000, 3000, 2400)}


def require(ok, context):
    if not ok:
        raise ValueError(f"unexpected own-prefix timing: {context}")


def run(binary, seed, interval, wait, phase=None):
    command = [binary, "--settle-ms", "10", "--network-id-timeout", "30", "--isolate-s", "45",
               "--role-gate", "--leader-omr", "own", "--renumber" if interval == 500 else "--renumber-fast"]
    if wait:
        command.append("--wait-route")
    if phase is not None:
        command.extend(["--send-phase", str(phase)])
    with TemporaryDirectory() as tmp:
        output = subprocess.check_output(command, cwd=tmp, env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                         text=True, timeout=30)
    lines = output.splitlines()
    tag = f"seed={seed} interval={interval} wait={wait} phase={phase}"
    # Check the custom setting separately. The ordinary non-shared parser
    # validates the same single publisher, two address phases and wire IDs.
    require([s for s in lines if s.startswith("leader_omr=")] == ["leader_omr=own"], tag)
    cut, first, _, early = parse([s for s in lines if s != "leader_omr=own"], False, tag,
                                 gap=45, timeout=30, interval=interval, wait=wait, phase_index=phase)
    require(first and early and early["route_ms"] == DELAYS[interval][SEEDS.index(seed)], tag)
    route = early["route_ms"]
    baseline = cut, gate_trace(lines), first["changed"], first["fresh"], first["installed"] + route
    offset = 0 if phase is None else (-first["installed"]) % 500 + phase * 100
    # The shared parser verifies the actual release tick, queued ID range,
    # receipt order per ID, route at the peer and egress at the gateway.
    late = []
    late_ids = set()
    for line in lines:
        if not line.startswith("early "):
            continue
        fields = dict(item.split("=") for item in line.split()[1:])
        sent = offset + (int(fields["id"]) - 1) * 1000
        arrival = int(fields["arrival_ms"])
        if arrival - sent >= 1000:
            peer = int(fields["peer_ms"])
            require(wait and route - sent >= 1000 and fields["via"] == "A", tag)
            late_ids.add(int(fields["id"]))
            late.append((route - sent, peer - route, arrival - peer))
    require(early["timely"] + len(late) == early["replies"], tag)
    early["late_ids"] = late_ids
    return baseline, early, late


def grid(build):
    binary = (build / "openbr-manager-wire").resolve()
    totals = {False: [0, 0, 0], True: [0, 0, 0]}
    for seed in SEEDS:
        for phase in range(10):
            baseline = None
            for wait in (False, True):
                outcomes = []
                for interval in (500, 100):
                    trace, early, late = run(binary, seed, interval, wait, phase)
                    if baseline is None:
                        baseline = trace
                    require(baseline == trace, (seed, phase, interval, wait))
                    outcomes.append((early["timely"], early["late_ids"], early["missing"]))
                require(outcomes[0] == outcomes[1], (seed, phase, wait, outcomes))
                timely, late_ids, missing = outcomes[0]
                if not wait:
                    lost = missing
                else:
                    require(not missing and late_ids <= lost, (seed, phase))
                for i, count in enumerate((timely, len(late_ids), len(missing))):
                    totals[wait][i] += count
    require(totals == {False: [1426, 0, 74], True: [1466, 34, 0]}, totals)
    print("PASS  matched 1 Hz schedules per interval, timely/late/missing", totals)


def compare(build):
    binary = (build / "openbr-manager-wire").resolve()
    for seed in SEEDS:
        for interval in (500, 100):
            baseline, immediate, _ = run(binary, seed, interval, False)
            paired, held, late = run(binary, seed, interval, True)
            if interval == 500:
                reference = baseline
            tag = f"seed={seed} interval={interval}"
            require(reference == baseline == paired, tag)
            if seed == 57:
                require(baseline[-1] == 66700, tag)
            expected = set(range(1, (held["route_ms"] + 999) // 1000 + 1))
            expired = {1} if seed == 57 and interval == 100 else set()
            require(immediate["missing"] == expected and immediate["no_route"] == len(expected), tag)
            require(held["missing"] == expired and held["expired"] == len(expired)
                    and held["held"] == len(expected) and not held["no_route"], tag)
            yield interval, immediate, held, late


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--grid", action="store_true")
    args = parser.parse_args()
    if args.grid:
        grid(args.build)
        return
    trials = list(compare(args.build))
    for interval, expected in ((500, (140, 150, 144)), (100, (140, 149, 143))):
        rows = [(a, b, late) for ms, a, b, late in trials if ms == interval]
        totals = (sum(a["timely"] for a, _, _ in rows), sum(b["replies"] for _, b, _ in rows),
                  sum(b["timely"] for _, b, _ in rows))
        require(totals == expected, interval)
        stages = [times for _, _, late in rows for times in late]
        ranges = [(min(stage), max(stage)) for stage in zip(*stages)]
        require(len(stages) == 6 and ranges == [(1000, 2700 if interval == 500 else 2400), (2, 6), (2, 10)],
                interval)
        print(f"sample_ms={interval} immediate_timely={totals[0]} wait_replies={totals[1]} "
              f"wait_timely={totals[2]} late={len(stages)} queue_peer_return_ms={ranges}")
    print("PASS  five matched own-prefix replacements, including seed 57 expiry at 3000 ms")


if __name__ == "__main__":
    main()
