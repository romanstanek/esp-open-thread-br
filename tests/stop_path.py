"""Compare identical 1 Hz probes with different simulated gateway choices."""
import argparse
from collections import Counter
import os
from pathlib import Path
import re
import subprocess


def run(build, seeds, timing=False):
    directory = build / "stop-path"
    directory.mkdir(exist_ok=True)
    # Pin one example of each return-path outcome even in the short run.
    examples = {1: "new-lookup", 4: "stale-return", 16: "old-lookup"}
    cases = [("ingress", 0), ("return", 0), ("settled", 100), ("staged", 0)]
    if timing:
        cases.extend(("return", ms) for ms in (1, 2, 5, 10, 20, 50))
    for mode, lead in cases:
        extra = [str(lead)] if 0 < lead < 100 else []
        name = f"{mode}-{lead}ms" if extra else mode
        outcomes = Counter()
        for seed in seeds:
            log = directory / f"{name}-{seed}.log"
            with log.open("w") as stream:
                process = subprocess.run([build / "openbr-stop-path", mode, *extra],
                                         env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                         stdout=stream, stderr=subprocess.STDOUT, timeout=30)
            rows = log.read_text().splitlines()
            marker = re.fullmatch(rf"PASS  stop mode={mode} seq9=([a-z-]+) delivered=(23|24)/24 rio_ms=([0-9]+) lead_ms={lead}",
                                  rows[-1]) if rows else None
            if process.returncode or not marker:
                raise SystemExit(f"Stop path failure in {log}")
            result = marker[1]
            expected = {"ingress": {"stale-ingress"}, "return": set(examples.values()),
                        "settled": {"new-lookup"}, "staged": {"new-lookup"}}[mode]
            if mode == "return" and not lead and seed in examples:
                expected = {examples[seed]}
            if result not in expected or (marker[2] == "23") != result.startswith("stale-") or int(marker[3]) > 100:
                raise SystemExit(f"Unexpected stop path result in {log}")
            outcomes[result] += 1
        print(f"PASS  stop {name} ({len(seeds)} seeds) seq9 {dict(sorted(outcomes.items()))}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true", help="compare seeds 1-100")
    parser.add_argument("--timing", action="store_true", help="also stop 1 to 50 ms before survivor ingress")
    args = parser.parse_args()
    run(args.build, range(1, 101) if args.sweep else (1, 4, 16), args.timing)
