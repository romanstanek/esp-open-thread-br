"""Compare identical 1 Hz probes with different simulated gateway choices."""
import argparse
from collections import Counter
import os
from pathlib import Path
import re
import subprocess


def run(build, seeds, timing=False, offsets=False):
    directory = build / "stop-path"
    directory.mkdir(exist_ok=True)
    # Pin one example of each return-path outcome even in the short run.
    examples = {1: "new-lookup", 4: "stale-return", 16: "old-lookup"}
    cases = [("ingress", 0), ("return", 0), ("settled", 100), ("staged", 0)]
    if timing:
        cases.extend(("return", ms) for ms in (1, 2, 5, 10, 20, 50))
    for mode, lead in cases:
        compare(directory, build, seeds, mode, lead, examples)
        compare(directory, build, seeds, mode, lead, examples, mtu=True)
    for mode in ("return", "staged"):
        compare(directory, build, seeds, mode, 0, examples, mtu=True, flight=True)
    # Stop after gateway acceptance, sampling request, reply and completed
    # exchanges. Keep one matched loss and its controls in the short run.
    for delay in range(0, 51, 5) if offsets else (10, 30, 50):
        for mode in ("ingress", "return", "staged"):
            compare(directory, build, seeds, mode, 0, examples, mtu=True, after=delay)


def compare(directory, build, seeds, mode, lead, examples, mtu=False, flight=False, after=None):
    extra = [str(lead)] if 0 < lead < 100 else []
    name = f"{mode}-{lead}ms" if extra else mode
    if flight:
        extra.append("--in-flight")
        name += "-in-flight"
    if after is not None:
        extra.extend(["--after", str(after)])
        name += f"-after-{after}ms"
    if mtu:
        extra.append("--mtu")
        name += "-mtu"
    outcomes, phases = Counter(), Counter()
    lost_us = []
    peer_ms, return_ms = [], []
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
        if after is not None:
            phase = re.fullmatch(rf"stop9 after_ms={after} phase=(request|reply|complete)",
                                 next((line for line in rows if line.startswith("stop9 ")), ""))
            if not phase:
                raise SystemExit(f"Missing stop phase in {log}")
            phases[phase[1]] += 1
            if phase[1] == "complete":
                expected = {"completed"}
            elif mode == "staged":
                expected = {"new-lookup"}
            elif phase[1] == "reply":
                expected = {"old-lookup", "stale-return"}
            else:
                expected = {"new-lookup", "old-lookup"}
            if after == 30 and (mode, seed) in (("ingress", 16), ("return", 2)):
                expected = {"stale-return"}
        elif mode == "return" and mtu:
            # Stopping just after request reassembly preserves the old
            # lookup, yet the reply exits via the survivor.
            expected = {"old-lookup" if flight else "new-lookup"}
        elif mode == "return" and not lead and seed in examples:
            expected = {examples[seed]}
        if result not in expected or (marker[2] == "23") != result.startswith("stale-") or int(marker[3]) > 100:
            raise SystemExit(f"Unexpected stop path result in {log}")
        if mode != "ingress" or after is not None:
            sample = re.fullmatch(rf"probe9 bytes={1280 if mtu else 56} peer_ms=(\d+) return_ms=(\d+)",
                                  next((line for line in rows if line.startswith("probe9 ")), ""))
            if not sample:
                raise SystemExit(f"Missing stop path timing in {log}")
            peer_ms.append(int(sample[1]))
            return_ms.append(int(sample[2]))
            if after is not None and result == "stale-return":
                delta = re.fullmatch(r"rejected after_us=(\d+)",
                                     next((line for line in rows if line.startswith("rejected ")), ""))
                if not delta or int(delta[1]) // 1000 != peer_ms[-1] + return_ms[-1] - after:
                    raise SystemExit(f"Wrong rejection time in {log}")
                lost_us.append(int(delta[1]))
        outcomes[result] += 1
    if phases:
        losses = f" rejected_after_us={min(lost_us)}..{max(lost_us)}" if lost_us else ""
        print(f"{name} at stop {dict(sorted(phases.items()))}{losses}")
    if peer_ms:
        print(f"{name} peer_ms={min(peer_ms)}..{max(peer_ms)} return_ms={min(return_ms)}..{max(return_ms)}")
    print(f"PASS  stop {name} ({len(seeds)} seeds) seq9 {dict(sorted(outcomes.items()))}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true", help="compare seeds 1-100")
    parser.add_argument("--timing", action="store_true", help="also stop 1 to 50 ms before survivor ingress")
    parser.add_argument("--offsets", action="store_true", help="stop every 5 ms from 0 to 50 ms after MTU ingress")
    args = parser.parse_args()
    run(args.build, range(1, 101) if args.sweep else (1, 4, 16), args.timing, args.offsets)
