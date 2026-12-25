"""Pair silent cache expiry with same-key SRP re-registration after loss of all goodbyes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
import subprocess

from srp_pending import trial


def paired(build, seed, early):
    try:
        options = dict(early=early, returning=True, fixed=True, expiry=True, missed=3)
        control = trial(build, seed, True, 180, **options)
        history, times = trial(build, seed, True, 180, reclaim=True, **options)
        for name in ("warm", "cold"):
            for suffix in ("_first", "_clear"):
                if control.pop(name + suffix) <= control["expired"] + 5000:
                    raise ValueError("control already expired")
        if history != control:
            raise ValueError("pre-restart history differs")
        return times
    except (AssertionError, KeyError, ValueError, subprocess.SubprocessError) as error:
        raise AssertionError(f"SRP reclaim seed={seed} early={early}") from error


def compare(build, early, seeds):
    with ThreadPoolExecutor(max_workers=4) as pool:
        times = list(pool.map(lambda seed: paired(build, seed, early), seeds))
    for field, values in zip(("commit", "warm", "cold"), zip(*times)):
        print(field, "ms", min(values), median(values), max(values))
    print(f"PASS  {len(times)} matched SRP reclaims, early={early}, "
          f"same sample={sum(a == b == c for a, b, c in times)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock", type=Path)
    parser.add_argument("retry", type=Path, nargs="?")
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    seeds = range(1, 101) if args.sweep else (1, 4, 16, 46)
    compare(args.stock, False, seeds)
    if args.retry:
        compare(args.retry, True, seeds)
