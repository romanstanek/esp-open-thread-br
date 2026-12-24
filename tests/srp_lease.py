"""Pair silent SRP cuts at a common 60 s DNS TTL in two radio-only builds."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
from statistics import median
import subprocess


def evidence(text, lease, early, delay, loss=False):
    keys = ("lease_s=", "cut_delay_ms=", "timeouts_before_selection=", "first_tx=",
            "removed=", "incomplete_ms=", "duplicates=", "miss=", "PASS ")
    expected = keys[:2] + (keys[6:8] if loss else keys[2:6]) + keys[-1:]
    lines = text.splitlines()
    rows = [line for line in lines if line.startswith(keys)]
    if (len(rows) != len(expected) or any(not line.startswith(key) for line, key in zip(rows, expected))
            or rows[-1] != lines[-1] or rows[1] != f"cut_delay_ms={delay * 1000}"):
        raise ValueError("missing or ambiguous renewal evidence")
    renewals, size, remaining = read(
        rows[0], rf"lease_s={lease} early={int(early)} renewals=(\d+) bytes=(\d+) remaining_ms=(\d+)")
    if not 0 < remaining <= lease * 1000 or not 0 < renewals < size:
        raise ValueError("invalid renewal counters")
    return renewals, size, remaining, rows[2:]


def read(row, pattern):
    match = re.fullmatch(pattern, row)
    if not match:
        raise ValueError(f"expected {pattern}")
    return tuple(map(int, match.groups()))


def parse(text, lease, early, delay):
    renewals, size, remaining, rows = evidence(text, lease, early, delay)
    (timeouts,) = read(rows[0], r"timeouts_before_selection=(\d+)")
    tx, zero, lost = read(rows[1], r"first_tx=(\d+) zero_out=(\d+) link_lost=(\d+)")
    removed, selected, committed, resolved = read(
        rows[2], r"removed=(\d+) selected=(\d+) committed=(\d+) resolved=(\d+)")
    gap, updated = read(rows[3], r"incomplete_ms=(\d+) first_update=(\d+)")
    times = (tx, zero, lost, removed, selected, committed, resolved, gap, updated)
    if (rows[4] != "PASS  measured SRP renewal traffic, takeover, UDP delivery and withdrawal" or
            not 0 < tx <= selected <= committed < updated <= resolved <= 600000 or
            not 0 < lost <= removed or zero > removed or not 0 <= gap <= resolved or any(t % 100 for t in times)):
        raise ValueError("invalid renewal or discovery evidence")
    if early:
        if timeouts != 3 or not resolved < removed <= 600000:
            raise ValueError("expected three timeouts and early takeover")
    elif selected != removed:
        raise ValueError("stock client switched outside removal sample")
    return dict(renewals=renewals, payload_bytes=size, remaining=remaining, timeouts=timeouts,
                first_tx=tx, zero_out=zero, link_lost=lost, removed=removed, selected=selected, updated=updated, incomplete=gap)


def loss_time(text, drops):
    _, _, _, rows = evidence(text, 60, True, 315, loss=True)
    (elapsed,) = read(rows[1], rf"miss={drops} remaining=0 timeouts={drops} switch=(\d+) "
                      r"overlap=0 gap=0 original=1 standby=0 registered=1")
    if (drops not in (2, 3) or elapsed > 360000 or bool(elapsed) != (drops == 3) or
            rows[0] != f"duplicates={int(drops == 3)} other=0 selected_first=1" or
            rows[2] != "PASS  transient response loss recovers on the original server"):
        raise ValueError("invalid response loss control")
    return elapsed


def run(build, seed, lease, early, delay, drops=0):
    command = [build / "openbr-srp-handoff", f"--lease-{lease}", str(delay)]
    if drops:
        command.append(f"--miss{drops}")
    proc = subprocess.run(command,
                          env=dict(os.environ, OT_NEXUS_SEED=str(seed)), timeout=30, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        if proc.returncode:
            raise ValueError(proc.stdout[-600:])
        if drops:
            return loss_time(proc.stdout, drops)
        return parse(proc.stdout, lease, early, delay)
    except ValueError as exc:
        raise ValueError(f"{build.name} seed={seed} lease={lease} delay={delay} drops={drops}: {exc}") from exc


def summary(values):
    return f"{min(values)}/{median(values)}/{max(values)}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock", type=Path)
    parser.add_argument("retry", type=Path)
    parser.add_argument("--seeds", type=int, default=100)
    args = parser.parse_args()
    if args.seeds < 1:
        parser.error("expected a positive seed count")
    with ThreadPoolExecutor(max_workers=3) as pool:
        for delay in (315, 330, 375):
            for early, build in enumerate((args.stock.resolve(), args.retry.resolve())):
                jobs = [(pool.submit(run, build, seed, 60, early, delay),
                         pool.submit(run, build, seed, 180, early, delay))
                        for seed in range(1, args.seeds + 1)]
                pairs = [(a.result(), b.result()) for a, b in jobs]
                if any(a["renewals"] <= b["renewals"] or a["payload_bytes"] <= b["payload_bytes"]
                       for a, b in pairs):
                    raise ValueError("short lease did not increase healthy renewal traffic")
                for index, lease in enumerate((60, 180)):
                    rows = [pair[index] for pair in pairs]
                    print(f"delay={delay} early={early} lease={lease}",
                          *(f"{k}={summary([r[k] for r in rows])}" for k in rows[0]),
                          "gaps=", sum(r["incomplete"] > 0 for r in rows), flush=True)
                    if any(not row["zero_out"] for row in rows):
                        print("no outbound quality zero sample", sum(not row["zero_out"] for row in rows))
                    else:
                        print("zero_out minus first_tx", summary([r["zero_out"] - r["first_tx"] for r in rows]),
                              "removed minus zero_out", summary([r["removed"] - r["zero_out"] for r in rows]))
                for key in ("updated", "incomplete"):
                    delta = [a[key] - b[key] for a, b in pairs]
                    print(f"paired 60 minus 180 {key}={summary(delta)} ms lower={sum(d < 0 for d in delta)}/{len(delta)}")
        for drops in (2, 3):
            jobs = [pool.submit(run, args.retry.resolve(), seed, 60, True, 315, drops)
                    for seed in range(1, args.seeds + 1)]
            times = [job.result() for job in jobs]
            print(f"missed={drops} false_switch_ms={summary(times)} attempts={sum(map(bool, times))}/{len(times)}")
    print("PASS  matched lease cadence, silent loss and discovery recovery")


if __name__ == "__main__":
    main()
