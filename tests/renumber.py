"""Compare connected withdrawal, cable loss, silent OMR loss and neighbor probes in Nexus."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from statistics import median
import subprocess
import sys


def run(build, mode, radio, *, offset=None, seeds=range(1, 101)):
    label = ("radio-" if radio else "trel-") + mode
    if offset is not None:
        label += f"-offset-{offset}"
    directory = build / ("omr-" + label)
    directory.mkdir(exist_ok=True)
    command = [build / "openbr-renumber"]
    if radio:
        command.append("--radio-only")
    if mode != "renumber":
        command.append("--" + mode)
    if offset is not None:
        command += ["--offset-ms", str(offset)]
    healthy = mode in ("healthy", "five-live", "stagger-live")
    keys = "new_rio old_rio_low old_rio_zero new_slaac old_slaac_low old_slaac_gone".split()
    if mode in ("rio-loss", "rio-solicit"):
        markers = ["PASS  " + ("passive" if mode == "rio-loss" else "solicited") +
                   " recovery after missed RIO refreshes"]
        keys = ["expiry", "readmit", "outage"]
    elif mode.startswith("cable"):
        markers = ["PASS  cable"]
        keys = "takeover deprecated preferred restored returned expired zero".split()
        if mode.endswith("-wired"):
            keys += ["winner_on_b", "reply_at"]
            markers.append("PASS  wired cable offset" if offset else
                           "PASS  wired cable reclaim rejects the in-flight reply from NEW"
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
    outcomes = Counter()
    for index, seed in enumerate(seeds, 1):
        log = directory / f"{seed}.log"
        with log.open("w") as out:
            result = subprocess.run(command, env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                    stdout=out, stderr=subprocess.STDOUT, timeout=30)
        lines = log.read_text().splitlines()
        if result.returncode or any(lines.count(marker) != 1 for marker in markers):
            raise SystemExit(f"Nexus {label} failed for seed {seed}, see {log}")
        for line in lines:
            if line.startswith(("renumber ms ", "cable ms ", "rio ms ", "crossing ms ", "power-cut ms ", "detection ms ",
                                "quality ms ", "retry counts ", "one-way quality ")):
                for item in line.split()[2:]:
                    key, value = item.split("=")
                    results[key].append(int(value))
        if any(len(values) != index for values in results.values()):
            raise SystemExit(f"Missing or repeated timing for seed {seed}, see {log}")
        if offset is not None:
            prefix = f"offset_ms={offset} outcome="
            outcome, = [line[len(prefix):] for line in lines if line.startswith(prefix)]
            outcomes[outcome] += 1
    if offset is not None:
        # These bounds describe this fixed poll phase and topology only.
        if mode == "cable-wired" or offset <= -1700:
            expected = {"delivered"}
        elif offset >= 500:
            expected = {"ingress-drop"}
        elif offset >= -900:
            expected = {"reply-drop"}
        else:
            expected = {"delivered", "reply-drop"}
        if set(outcomes) != expected:
            raise SystemExit(f"Unexpected cable results for {label}: {outcomes}")
        print(f"PASS  {label} {dict(sorted(outcomes.items()))}", flush=True)
        return outcomes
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
        print(f"{marker} ({label}, {len(seeds)} seeds)", flush=True)
    return results


def rio_compare(build, pool, seeds=range(1, 101)):
    trials = [pool.submit(run, build, mode, True, seeds=seeds) for mode in ("rio-loss", "rio-solicit")]
    passive, solicit = [trial.result() for trial in trials]
    if passive["expiry"] != solicit["expiry"] or median(solicit["readmit"]) >= median(passive["readmit"]):
        raise SystemExit("Unmatched RIO loss or no median benefit from soliciting a refresh")


if __name__ == "__main__":
    sweep = sys.argv[2:] == ["--radio-only", "--offsets"]
    if len(sys.argv) < 2 or not sweep and sys.argv[2:] not in ([], ["--radio-only"]):
        raise SystemExit("Usage: renumber.py BUILD [--radio-only [--offsets]]")
    build = Path(sys.argv[1]).resolve()
    modes = ["renumber", "healthy", "five-live", "stagger-live", "power-cut",
             "leader", "survivor", "both", "five", "stagger"]
    # Every simulator runs in its own process, with independent logs and clocks.
    with ThreadPoolExecutor(max_workers=4) as pool:
        # Isolate each send time. Multiple outstanding requests would change
        # the sleeping child's poll schedule and the next packet's fate.
        offsets = (-1700, -1600, -1500, -1400, -1300, -1200, -1100, -1000, -900, -100, 0, 400, 500, 2000) if sweep else (-1700, 400, 500)
        jobs = [pool.submit(run, build, mode, True, offset=delay, seeds=range(1, 101) if sweep else (1, 4, 16))
                for delay in offsets for mode in ("cable-wired", "cable-high-wired")]
        for job in jobs:
            job.result()
        if sweep:
            sys.exit(0)
        rio_compare(build, pool, seeds=range(1, 6))
        for radio in ([True] if sys.argv[2:] else [False, True]):
            cases = modes + (["one-way", "cable", "cable-high", "cable-wired", "cable-high-wired"] if radio else [])
            runs = {mode: pool.submit(run, build, mode, radio) for mode in cases}
            results = {mode: job.result() for mode, job in runs.items()}
            for mode in ("five", "stagger"):
                for metric in ("new_rio", "new_slaac"):
                    if max(results[mode][metric]) >= min(results["power-cut"][metric]):
                        raise SystemExit(f"{mode} no longer separates {metric} from passive loss")
