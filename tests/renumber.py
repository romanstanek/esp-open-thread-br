"""Compare connected withdrawal, cable loss, silent OMR loss and neighbor probes in Nexus."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from statistics import median
import subprocess
import sys


def run(build, mode, radio):
    label = ("radio-" if radio else "trel-") + mode
    directory = build / ("omr-" + label)
    directory.mkdir(exist_ok=True)
    command = [build / "openbr-renumber"]
    if radio:
        command.append("--radio-only")
    if mode != "renumber":
        command.append("--" + mode)
    healthy = mode in ("healthy", "five-live", "stagger-live")
    keys = "new_rio old_rio_low old_rio_zero new_slaac old_slaac_low old_slaac_gone".split()
    if mode.startswith("cable"):
        markers = ["PASS  cable"]
        keys = "takeover deprecated preferred restored returned expired zero".split()
        if mode.endswith("-wired"):
            keys += ["winner_on_b", "reply_at"]
            markers.append("PASS  wired cable reclaim rejects the in-flight reply from NEW"
                           if mode == "cable-high-wired" else
                           "PASS  wired cable automatic return delivers the in-flight reply from NEW")
    elif mode == "one-way":
        markers = ["PASS  live publisher survives 25 seconds of one-way radio loss"]
        keys = ["leader_zero", "survivor_zero"]
    elif healthy:
        markers = ["PASS  bounded probes from each neighbor keep the live publisher and sleepy address intact"]
        keys = []
    elif mode == "renumber":
        markers = ["PASS  two border routers replace the OMR, withdraw RIOs and renumber a sleepy child",
                   "PASS  sleepy child answers both OMR addresses during overlap and only the new address after expiry"]
        keys.append("withdrawal")
    else:
        markers = ["PASS  silent power cut replaces the OMR and restores sleepy peer reachability without withdrawal"]
        keys += "link_lost released unpublished last_rio_remaining leader_zero survivor_zero".split()
        keys += ["leader_retries", "survivor_retries"]
    results = {key: [] for key in keys}
    for seed in range(1, 101):
        log = directory / f"{seed}.log"
        with log.open("w") as out:
            result = subprocess.run(command, env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                    stdout=out, stderr=subprocess.STDOUT, timeout=30)
        lines = log.read_text().splitlines()
        if result.returncode or any(lines.count(marker) != 1 for marker in markers):
            raise SystemExit(f"Nexus {label} failed for seed {seed}, see {log}")
        for line in lines:
            if line.startswith(("renumber ms ", "cable ms ", "crossing ms ", "power-cut ms ", "detection ms ",
                                "quality ms ", "retry counts ", "one-way quality ")):
                for item in line.split()[2:]:
                    key, value = item.split("=")
                    results[key].append(int(value))
        if any(len(values) != seed for values in results.values()):
            raise SystemExit(f"Missing or repeated timing for seed {seed}, see {log}")
    for key, values in results.items():
        # Release may precede an observable change to the Link flag.
        if key == "link_lost":
            print(f"{label} released with no prior Link=0 sample: {values.count(0)}")
            values = [v for v in values if v]
            if not values:
                continue
        units = "count" if key.endswith("_retries") else "ms"
        print(f"{label} {key} min={min(values)} median={median(values)} max={max(values)} {units}")
    for marker in markers:
        print(f"{marker} ({label}, 100 seeds)", flush=True)
    return results


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[2:] not in ([], ["--radio-only"]):
        raise SystemExit("Usage: renumber.py BUILD [--radio-only]")
    build = Path(sys.argv[1]).resolve()
    modes = ["renumber", "healthy", "five-live", "stagger-live", "power-cut",
             "leader", "survivor", "both", "five", "stagger"]
    # Every simulator runs in its own process, with independent logs and clocks.
    with ThreadPoolExecutor(max_workers=4) as pool:
        for radio in ([True] if sys.argv[2:] else [False, True]):
            cases = modes + (["one-way", "cable", "cable-high", "cable-wired", "cable-high-wired"] if radio else [])
            runs = {mode: pool.submit(run, build, mode, radio) for mode in cases}
            results = {mode: job.result() for mode, job in runs.items()}
            for mode in ("five", "stagger"):
                for metric in ("new_rio", "new_slaac"):
                    if max(results[mode][metric]) >= min(results["power-cut"][metric]):
                        raise SystemExit(f"{mode} no longer separates {metric} from passive loss")
