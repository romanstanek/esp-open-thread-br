"""Pair normal and deferred millisecond alarm processing in pinned Nexus."""
import argparse
import os
from pathlib import Path
import re
import subprocess


def trial(build, seed, held):
    flag = "--alarm-held" if held else "--alarm-normal"
    text = subprocess.check_output([build / "openbr-echo-metrics", flag],
                                   env=dict(os.environ, OT_NEXUS_SEED=str(seed)), text=True, timeout=20)
    rows = [line for line in text.splitlines() if line.startswith("alarm ")]
    if len(rows) != 1:
        raise ValueError(f"missing or duplicate alarm record {seed=} {flag}")
    match = re.fullmatch(rf"alarm held={held} seq=(\d+) request=(\d+) reply=(\d+) received={held}", rows[0])
    if not match or not 0 <= int(match[2]) < 999 or not 1005 <= int(match[3]) < 1100:
        raise ValueError(f"unexpected alarm result {seed=} {flag} {rows}")
    return tuple(map(int, match.groups()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--seeds", type=int, default=5)
    args = parser.parse_args()
    if args.seeds < 1:
        parser.error("expected positive seed count")
    times = []
    identical = 0
    for seed in range(1, args.seeds + 1):
        normal, held = (trial(args.build, seed, flag) for flag in (0, 1))
        if normal[:2] != held[:2]:
            raise ValueError(f"unmatched callback timing {seed=} {normal=} {held=}")
        identical += normal == held
        times.extend((normal[2], held[2]))
    print(f"PASS  {args.seeds} alarm pairs, {identical} identical arrival times, replies {min(times)}-{max(times)} ms, only deferred alarms counted them")
