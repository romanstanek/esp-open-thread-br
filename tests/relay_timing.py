"""Pair fixed-time cuts at the endpoints of the planned handoff window."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys

from relay_steer import require, run


ARMS = (0, 22000, "low-22", 25000, "low-25")


def compare(build, seed):
    results = {}
    for arm in ARMS:
        try:
            result = run(build, seed, arm, managed=True)
            expected = arm if isinstance(arm, int) else int(arm.split("-")[1]) * 1000
            require(result["delay"] == expected, "incorrect cut time")
            if results:
                require(result["identity"] == results[0]["identity"], "different initial topology")
            if isinstance(arm, int):
                require(result["misses"] >= 4 and result["expiry"] == 4, "control did not lose first four probes")
            else:
                require(result["misses"] == result["expiry"] == 0, "loss after timed demotion")
            del result["prefix"]
            results[arm] = result
        except Exception as error:
            raise ValueError(f"timed relay seed {seed} arm {arm}: {error}") from error
    return results


def sweep(build):
    with ThreadPoolExecutor(max_workers=4) as pool:
        trials = list(pool.map(lambda seed: compare(build, seed), range(1, 101)))
    for arm in ARMS:
        rows = [trial[arm] for trial in trials]
        print(f"arm={arm} misses={sum(row['misses'] for row in rows)} "
              f"expiries={sum(row['expiry'] for row in rows)} "
              f"max_rollback_ms={max(row['rollback'] for row in rows)}")
    require(trials[88][25000]["misses"] == 7 and trials[88][25000]["cleared"] == 1, "missing seed 89 late recovery control")
    for delay in (22000, 25000):
        delta = [trial[delay]["misses"] - trial[0]["misses"] for trial in trials]
        print(f"equal_ms={delay} fewer={sum(d < 0 for d in delta)} same={delta.count(0)} "
              f"more={sum(d > 0 for d in delta)}")
    print("PASS  100 matched relay manager cuts with and without timed demotion")


if __name__ == "__main__":
    sweep(Path(sys.argv[1]))
