"""Compare identical 1 Hz probes with different simulated gateway choices."""
import argparse
from collections import Counter
import os
from pathlib import Path
import re
import subprocess


def run(build, seeds):
    directory = build / "stop-path"
    directory.mkdir(exist_ok=True)
    # Pin one example of each return-path outcome even in the short run.
    examples = {1: "new-lookup", 4: "stale-return", 16: "old-lookup"}
    for mode in ("ingress", "return", "settled", "staged"):
        outcomes = Counter()
        for seed in seeds:
            log = directory / f"{mode}-{seed}.log"
            with log.open("w") as stream:
                process = subprocess.run([build / "openbr-stop-path", mode],
                                         env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                         stdout=stream, stderr=subprocess.STDOUT, timeout=30)
            rows = log.read_text().splitlines()
            marker = re.fullmatch(rf"PASS  stop mode={mode} seq9=([a-z-]+) delivered=(23|24)/24 rio_ms=([0-9]+)",
                                  rows[-1]) if rows else None
            if process.returncode or not marker:
                raise SystemExit(f"Stop path failure in {log}")
            result = marker[1]
            expected = {"ingress": {"stale-ingress"}, "return": set(examples.values()),
                        "settled": {"new-lookup"}, "staged": {"new-lookup"}}[mode]
            if mode == "return" and seed in examples:
                expected = {examples[seed]}
            if result not in expected or (marker[2] == "23") != result.startswith("stale-") or int(marker[3]) > 100:
                raise SystemExit(f"Unexpected stop path result in {log}")
            outcomes[result] += 1
        print(f"PASS  stop {mode} ({len(seeds)} seeds) seq9 {dict(sorted(outcomes.items()))}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true", help="compare seeds 1-100")
    args = parser.parse_args()
    run(args.build, range(1, 101) if args.sweep else (1, 4, 16))
