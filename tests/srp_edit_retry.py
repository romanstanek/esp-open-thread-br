"""Compare SRP edit recovery under stock and experimental retry timing."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from pathlib import Path
from statistics import median
import subprocess

from srp_pending import trial

CELLS = tuple(product((180, 60), (True, False)))


def paired(stock, retry, seed):
    rows = {}
    key_ms = None
    for ttl, immediate in CELLS:
        try:
            baseline = trial(stock, seed, immediate, ttl)
            early = trial(retry, seed, immediate, ttl, early=True)
            if key_ms is None:
                key_ms = baseline["key_ms"]
            if not baseline["key_ms"] == early["key_ms"] == key_ms > 0:
                raise ValueError("unmatched key lease")
            rows[ttl, immediate] = baseline, early
        except (AssertionError, KeyError, ValueError, OSError, subprocess.SubprocessError) as error:
            raise AssertionError(f"SRP edit seed={seed} TTL={ttl} immediate={immediate}") from error
    return rows


def bounds(values):
    return f"{min(values)}/{median(values)}/{max(values)}"


def compare(stock, retry, seeds):
    if seeds < 1:
        raise SystemExit("Specify a positive seed count")
    if (stock / "openbr-srp-handoff").samefile(retry / "openbr-srp-handoff"):
        raise SystemExit("Specify distinct stock and experimental binaries")
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(paired, stock, retry, seed) for seed in range(1, seeds + 1)]
        results = [job.result() for job in jobs]
    for ttl, immediate in CELLS:
        label = f"ttl={ttl} edit={'pending' if immediate else 'deferred'}"
        pairs = [rows[ttl, immediate] for rows in results]
        # A positive difference means the warm observer recovered sooner.
        improvement = [a["warm"] - b["warm"] for a, b in pairs]
        print(f"{label} warm_improvement_ms min/median/max={bounds(improvement)} "
              f"earlier={sum(n > 0 for n in improvement)} tied={improvement.count(0)} "
              f"later={sum(n < 0 for n in improvement)}")
        for mode, rows in zip(("stock", "retry"), zip(*pairs)):
            before = sum(row["selected"] < row["removed"] for row in rows)
            fields = ("selected", "committed", "warm", "empty", "removed")
            print(f"{label} {mode} selected_before_removal={before}/{seeds} min/median/max_ms",
                  *(f"{key}={bounds([row[key] for row in rows])}" for key in fields), flush=True)
    print(f"PASS  {seeds * len(CELLS)} paired SRP edit trials across both TTLs and edit schedules")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock", type=Path)
    parser.add_argument("retry", type=Path)
    parser.add_argument("--seeds", type=int, default=3)
    args = parser.parse_args()
    compare(args.stock.resolve(), args.retry.resolve(), args.seeds)
