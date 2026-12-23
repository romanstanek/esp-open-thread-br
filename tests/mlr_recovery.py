"""Run the same Nexus seeds with no probes, one sender, two senders and live controls."""
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys


def check(log, mode):
    lines = log.read_text().splitlines()

    def require(ok, reason):
        if not ok:
            raise SystemExit(f"{reason} in {log}")

    def time(prefix):
        values = [int(m[1]) for line in lines if (m := re.fullmatch(prefix + r" by (\d+) ms", line))]
        require(len(values) == 1, f"Missing or duplicate {prefix}")
        return values[0]

    age = {"periodic-30": 30000, "periodic-90": 90000}.get(mode, 2000)
    if mode.startswith("periodic-"):
        expected = f"periodic age={age} sent={age // 5000 + 4} retry_expiries=4,4"
        require([s for s in lines if s.startswith("periodic ")] == [expected], "Unexpected periodic probes")
    elif mode != "power-cut":
        expected = {"healthy-probe": "15,15 retry_expiries=0,0",
                    "leader-probe": "0,0 retry_expiries=4,0"}.get(mode, "0,0 retry_expiries=4,4")
        require([s for s in lines if s.startswith("probe replies=")] == ["probe replies=" + expected],
                "Unexpected echo or retry counters")
    if mode in ("healthy-probe", "asymmetric-probe"):
        require(lines[-1:] == ["PASS  live primary retained during probe control"], "Control failed")
        return None
    require(lines[-3:] == ["PASS  regrant after restoration drops the old queued packet and delivers the fresh packet once",
                           "PASS  restored router stays secondary and sleepy delivery uses the survivor",
                           "PASS  sleepy proxy recovers after abrupt primary power cut"], "Recovery failed")
    primary = time("standby primary")
    registered = time("original registration observed")
    automatic = not any(line.startswith("explicit rearm") for line in lines)
    ready = time("standby joined" if automatic else "explicit rearm")
    delivered = time("standby delivered" if automatic else "rearmed delivered")
    restored = time("restored router")
    receipt = time("restored delivery")
    require(0 < primary <= registered <= ready < delivered <= ready + 20000, "Invalid handoff timing")
    deadline = 300000 - age
    require(ready < deadline if automatic else ready >= deadline + 5000, "Invalid reservation deadline")
    require(0 < restored <= 200000 and 0 < receipt <= 20000, "Invalid power return timing")
    return dict(automatic=automatic, primary=primary, registration=registered, delivery=delivered,
                router_return=restored, post_return_receipt=receipt)


def run(build, mode, seeds):
    directory = build / mode
    directory.mkdir(exist_ok=True)
    results = []
    for seed in range(1, seeds + 1):
        log = directory / f"{seed}.log"
        with log.open("w") as stream:
            proc = subprocess.run([str(build / "openbr-mlr"), "--" + mode],
                                  env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                  stdout=stream, stderr=subprocess.STDOUT, timeout=30)
        if proc.returncode:
            raise SystemExit(f"Nexus {mode} failed for seed {seed}, see {log}")
        row = check(log, mode)
        if row:
            results.append(row)
    if results:
        automatic = sum(row["automatic"] for row in results)
        if mode in ("both-probe", "periodic-30") and automatic != seeds:
            raise SystemExit(f"{mode} trial required rearming")
        if mode == "power-cut" and seeds >= 100 and automatic in (0, seeds):
            raise SystemExit("Passive trials must cover both grant outcomes")
        print(f"{mode} automatic={automatic} rearmed={seeds - automatic}")
        for field in ("primary", "registration", "delivery", "router_return", "post_return_receipt"):
            for auto in (True, False):
                values = [row[field] for row in results if row["automatic"] == auto]
                if values:
                    print(f"{mode} automatic={auto} {field} min={min(values)} "
                          f"median={statistics.median(values)} max={max(values)} ms")
    print(f"PASS  Nexus {mode}, {seeds} seeds", flush=True)


if __name__ == "__main__":
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 100
    if count < 1:
        raise SystemExit("Specify a positive seed count")
    for scenario in ("power-cut", "leader-probe", "both-probe", "healthy-probe", "asymmetric-probe",
                     "periodic-30", "periodic-90"):
        run(Path(sys.argv[1]).resolve(), scenario, count)
