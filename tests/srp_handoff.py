"""Run isolated OpenThread Nexus processes and summarize simulated elapsed milliseconds."""
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys


def run(build, mode, seeds):
    directory = build / ("srp-" + mode)
    directory.mkdir(exist_ok=True)
    command = [str(build / "openbr-srp-handoff")]
    if mode != "withdraw":
        command.append("--" + mode)
    marker = ("PASS  mDNS-only shutdown leaves SRP selection unchanged and restart republishes"
              if mode == "mdns-only" else "PASS  automatic SRP handoff and cold Ethernet resolution")
    results = []
    for seed in range(1, seeds + 1):
        log = directory / f"{seed}.log"
        with log.open("w") as stream:
            proc = subprocess.run(command, env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                  stdout=stream, stderr=subprocess.STDOUT, timeout=30)
        lines = log.read_text().splitlines()
        if proc.returncode or not lines or lines[-1] != marker:
            raise SystemExit(f"Nexus SRP {mode} failed for seed {seed}, see {log}")
        if mode == "mdns-only":
            continue
        rows = [re.fullmatch(r"removed=(\d+) selected=(\d+) committed=(\d+) resolved=(\d+)", line)
                for line in lines if line.startswith("removed=")]
        if len(rows) != 1 or not rows[0]:
            raise SystemExit(f"Missing handoff measurements in {log}")
        removed, selected, committed, resolved = map(int, rows[0].groups())
        if not 0 < removed == selected <= committed < resolved <= 600000:
            raise SystemExit(f"Unexpected SRP transition order in {log}")
        row = dict(removed=removed, selected=selected, committed=committed, resolved=resolved,
                   registration_after_selection=committed-selected, cold_browse=resolved-committed)
        if mode == "power-cut":
            restored = [int(line.split("=")[1]) for line in lines if line.startswith("router_restored=")]
            if len(restored) != 1 or not 0 < restored[0] <= 200000:
                raise SystemExit(f"Missing router recovery in {log}")
            row["router_restored"] = restored[0]
        results.append(row)
    if results:
        for field in results[0]:
            values = [row[field] for row in results]
            print(f"{mode} {field} min={min(values)} median={statistics.median(values)} max={max(values)} ms")
    print(f"PASS  Nexus SRP {mode}, {seeds} seeds", flush=True)


if __name__ == "__main__":
    for scenario in ("power-cut", "withdraw", "mdns-only"):
        run(Path(sys.argv[1]).resolve(), scenario, 100)
