"""Compare connected withdrawal with abrupt OMR publisher loss in Nexus."""
import os
from pathlib import Path
import subprocess
import sys


def run(build, cut):
    mode = "power-cut" if cut else "renumber"
    directory = build / mode
    directory.mkdir(exist_ok=True)
    command = [build / "openbr-renumber"]
    if cut:
        command.append("--power-cut")
    markers = (["PASS  silent power cut replaces the OMR and restores sleepy peer reachability without withdrawal"]
               if cut else ["PASS  two border routers replace the OMR, withdraw RIOs and renumber a sleepy child",
                            "PASS  sleepy child answers both OMR addresses during overlap and only the new address after expiry"])
    keys = "new_rio old_rio_low old_rio_zero new_slaac old_slaac_low old_slaac_gone".split()
    keys += "link_lost released unpublished last_rio_remaining".split() if cut else ["withdrawal"]
    results = {key: [] for key in keys}
    for seed in range(1, 101):
        log = directory / f"{seed}.log"
        with log.open("w") as out:
            result = subprocess.run(command, env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                    stdout=out, stderr=subprocess.STDOUT, timeout=30)
        lines = log.read_text().splitlines()
        if result.returncode or any(lines.count(marker) != 1 for marker in markers):
            raise SystemExit(f"Nexus {mode} failed for seed {seed}, see {log}")
        for line in lines:
            if line.startswith(f"{mode} ms ") or (cut and line.startswith("detection ms ")):
                for item in line.split()[2:]:
                    key, value = item.split("=")
                    results[key].append(int(value))
        if any(len(values) != seed for values in results.values()):
            raise SystemExit(f"Missing or repeated timing for seed {seed}, see {log}")
    for key, values in results.items():
        print(f"{mode} {key} min={min(values)} max={max(values)} ms")
    for marker in markers:
        print(f"{marker} (100 seeds)", flush=True)


if __name__ == "__main__":
    for silent in (False, True):
        run(Path(sys.argv[1]).resolve(), silent)
