"""Compare observer clearance after SRP expiry with and without multicast goodbyes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
import subprocess

from srp_pending import trial

CLEAR = ("warm_clear", "cold_clear")


def paired(build, seed, early):
    try:
        options = dict(early=early, returning=True, fixed=True, expiry=True)
        control = trial(build, seed, True, 180, **options)
        rows = [control]
        for count in (1, 2, 3):
            missed = trial(build, seed, True, 180, missed=count, **options)
            # Only the two browser observations may change after expiry.
            expected = dict(control, drops=count)
            for name in ("warm", "cold"):
                expected[name + "_first"] = missed[name + "_first"]
                expected[name + "_clear"] = missed[name + "_clear"]
            if missed != expected or control["power"] != 150000 or control["key_ms"] <= 0:
                raise ValueError("unmatched expiry history")
            rows.append(missed)
        return rows
    except (AssertionError, KeyError, ValueError, OSError, subprocess.SubprocessError) as error:
        raise AssertionError(f"SRP goodbye seed={seed} early={early}") from error


def summarize(label, pairs):
    for count, rows in enumerate(zip(*pairs)):
        for key in CLEAR:
            first = key.replace("_clear", "_first")
            complete = [row.get(first, row[key]) - row["expired"] for row in rows]
            empty = [row[key] - row["expired"] for row in rows]
            partial = sum(a != b for a, b in zip(complete, empty))
            print(f"{label} drops={count} {key} partial={partial} "
                  f"first_missing_ms={min(complete)}/{median(complete)}/{max(complete)} "
                  f"empty_ms={min(empty)}/{median(empty)}/{max(empty)}")


def compare(stock, retry, seeds):
    if seeds < 1:
        raise SystemExit("Specify a positive seed count")
    if (stock / "openbr-srp-handoff").samefile(retry / "openbr-srp-handoff"):
        raise SystemExit("Specify distinct stock and experimental binaries")
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [[pool.submit(paired, build, seed, early) for seed in range(1, seeds + 1)]
                for build, early in ((stock, False), (retry, True))]
        normal, experimental = ([job.result() for job in group] for group in jobs)
    if any(a[0]["key_ms"] != b[0]["key_ms"] for a, b in zip(normal, experimental)):
        raise ValueError("unmatched key leases across builds")
    summarize("stock", normal)
    summarize("retry", experimental)
    print(f"PASS  {2 * seeds} paired SRP expiries with and without multicast goodbyes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock", type=Path)
    parser.add_argument("retry", type=Path)
    parser.add_argument("--seeds", type=int, default=3)
    args = parser.parse_args()
    compare(args.stock.resolve(), args.retry.resolve(), args.seeds)
