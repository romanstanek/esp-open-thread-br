"""Compare the same lost mDNS removal across two lamp TTLs in Nexus."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
from statistics import median
import subprocess


def run(build, seed, ttl):
    directory = build / f"split-expiry-{ttl}"
    directory.mkdir(exist_ok=True)
    log = directory / f"{seed}.log"
    mode = "--miss-goodbye" if ttl == 180 else "--miss-goodbye-30"
    with log.open("w") as out:
        result = subprocess.run([build / "openbr-srp-split", mode], timeout=30,
                                env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                stdout=out, stderr=subprocess.STDOUT)
    text = log.read_text()
    marker = "PASS  lost lamp goodbye ages out of the LAN browser while desk renews"
    durations = re.findall(rf"^lost goodbye mask=15 ttl={ttl} retained_ms=(\d+) skew_ms=0$", text, re.M)
    counts = re.findall(r"^lamp ptr_count=(\d+)$", text, re.M)
    if result.returncode or text.splitlines().count(marker) != 1 or len(durations) != 1 or len(counts) != 1:
        raise ValueError(f"Missing expiry evidence in {log}")
    duration, count = int(durations[0]), int(counts[0])
    if not 0 < duration <= ttl * 1000 or not count:
        raise ValueError(f"Inconsistent lifetime or missing PTR in {log}")
    queries = re.findall(r"^during_loss at=(\d+) server=(\d) thread=(\d) lan=3 lamp_ttl=(\d+)$", text, re.M)
    expected = [t for t in (1000, 6000, 16000, 31000, 61000, 91000) if t + 5000 < duration]
    if [int(q[0]) for q in queries] != expected or expected[:2] != [1000, 6000]:
        raise ValueError(f"Incomplete stale-cache queries in {log}")
    for stamp, server, mask, answer_ttl in queries:
        owner = stamp == "6000"
        if int(server) != int(owner) or mask != ("1" if owner else "3"):
            raise ValueError(f"Changed split browse behavior at {stamp} in {log}")
        if not owner and not 0 < int(answer_ttl) <= min(10, (duration - int(stamp) + 999) // 1000):
            raise ValueError(f"Remote PTR exceeds cache lifetime at {stamp} in {log}")
    return duration, count


def pair(build, seed):
    return run(build, seed, 180), run(build, seed, 30)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    args = parser.parse_args()
    build = args.build.resolve()
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda seed: pair(build, seed), range(1, 101)))
    for i, ttl in enumerate((180, 30)):
        for j, field in enumerate(("retained_ms", "ptr_count")):
            values = [row[i][j] for row in results]
            print(f"lamp ttl={ttl} {field} min={min(values)} median={median(values)} max={max(values)}")
    if any(short[0] >= long[0] for long, short in results):
        raise ValueError("Shorter TTL did not reduce stale time for every paired seed")
    print("PASS  missed lamp goodbye and natural PTR expiry (100 paired seeds)")


if __name__ == "__main__":
    main()
