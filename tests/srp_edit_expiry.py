"""Replay immediate SRP edits with a 150 s router return and publisher expiry."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
import subprocess

from srp_pending import trial

EXPIRY = ("remaining", "expired", "warm_clear", "cold_clear")


def paired(build, seed, early):
    try:
        baseline = trial(build, seed, True, 180, early=early, returning=True, fixed=True)
        expiry = trial(build, seed, True, 180, early=early, returning=True, fixed=True, expiry=True)
        # Only the publisher's departure changes. Both observers and the
        # returned router must have the same preceding history for this seed.
        if (set(expiry) - set(baseline) != set(EXPIRY) or
                {k: v for k, v in expiry.items() if k not in EXPIRY} != baseline or
                baseline["power"] != 150000 or baseline["key_ms"] <= 0):
            raise ValueError("unmatched fixed-return history")
        return expiry
    except (AssertionError, KeyError, ValueError, OSError, subprocess.SubprocessError) as error:
        raise AssertionError(f"SRP expiry seed={seed} early={early}") from error


def summarize(label, rows):
    print(f"{label} waited={sum(row['settle'] > 0 for row in rows)} max_wait_ms={max(row['settle'] for row in rows)}")
    metrics = {name: [row[name] for row in rows] for name in EXPIRY}
    metrics["expired_minus_remaining"] = [row["expired"] - row["remaining"] for row in rows]
    for name in ("warm_clear", "cold_clear"):
        metrics[name + "_minus_expired"] = [row[name] - row["expired"] for row in rows]
    for name, values in metrics.items():
        print(f"{label} {name} ms min={min(values)} median={median(values)} max={max(values)}")


def compare(stock, retry, seeds):
    if seeds < 1:
        raise SystemExit("Specify a positive seed count")
    if (stock / "openbr-srp-handoff").samefile(retry / "openbr-srp-handoff"):
        raise SystemExit("Specify distinct stock and experimental binaries")
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [[pool.submit(paired, build, seed, early) for seed in range(1, seeds + 1)]
                for build, early in ((stock, False), (retry, True))]
        normal, experimental = ([job.result() for job in group] for group in jobs)
    if any(a["key_ms"] != b["key_ms"] for a, b in zip(normal, experimental)):
        raise ValueError("unmatched key leases across builds")
    summarize("stock", normal)
    summarize("retry", experimental)
    print(f"PASS  {2 * seeds} paired immediate SRP edits with 150 s power return and publisher expiry")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock", type=Path)
    parser.add_argument("retry", type=Path)
    parser.add_argument("--seeds", type=int, default=3)
    args = parser.parse_args()
    compare(args.stock.resolve(), args.retry.resolve(), args.seeds)
