"""Compare an immediate SRP edit with the former server kept off or restored."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
import subprocess

from srp_pending import trial

RETURN = ("power", "router", "ready", "advertised")


def paired(build, seed, early):
    try:
        off = trial(build, seed, True, 180, early=early)
        returns = [trial(build, seed, True, 180, early=early, returning=True, fixed=fixed)
                   for fixed in (False, True)]
        # Selection, commitment, delivery and both browsers were measured
        # before the intervention. Removal can occur on either side of it.
        for on in returns:
            pending = {k: v for k, v in on.items() if k not in RETURN and k != "settle"}
            if pending != dict(off, removed=on["removed"]) or off["key_ms"] <= 0:
                raise ValueError("unmatched pending edit")
            if min(off["removed"], on["removed"]) <= on["power"] and off["removed"] != on["removed"]:
                raise ValueError("unmatched removal before power return")
        return off, *returns
    except (AssertionError, KeyError, ValueError, OSError, subprocess.SubprocessError) as error:
        raise AssertionError(f"SRP return seed={seed} early={early}") from error


def summarize(label, pairs):
    delta = [on["removed"] - off["removed"] for off, on in pairs]
    print(f"{label} removed earlier={sum(t < 0 for t in delta)} tied={delta.count(0)} "
          f"later={sum(t > 0 for t in delta)}")
    metrics = {"removed_off": [off["removed"] for off, _ in pairs],
               "removed_return": [on["removed"] for _, on in pairs],
               "removed_return_minus_off": delta}
    for key in RETURN[1:]:
        metrics[key + "_minus_power"] = [on[key] - on["power"] for _, on in pairs]
    for field, values in metrics.items():
        print(f"{label} {field} ms min={min(values)} median={median(values)} max={max(values)}")


def compare(stock, retry, seeds):
    if seeds < 1:
        raise SystemExit("Specify a positive seed count")
    if (stock / "openbr-srp-handoff").samefile(retry / "openbr-srp-handoff"):
        raise SystemExit("Specify distinct stock and experimental binaries")
    with ThreadPoolExecutor(max_workers=4) as pool:
        controls = []
        for label, build, early in (("stock", stock, False), ("retry", retry, True)):
            jobs = [pool.submit(paired, build, seed, early) for seed in range(1, seeds + 1)]
            pairs = [job.result() for job in jobs]
            leases = [off["key_ms"] for off, _, _ in pairs]
            if early and leases != controls:
                raise ValueError("unmatched key leases across builds")
            controls = leases
            for i, when in enumerate(("after_delivery", "at_150s"), 1):
                summarize(f"{label} {when}", [(row[0], row[i]) for row in pairs])
    print(f"PASS  {2 * seeds} paired immediate SRP edits with two return times and an outage control")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock", type=Path)
    parser.add_argument("retry", type=Path)
    parser.add_argument("--seeds", type=int, default=3)
    args = parser.parse_args()
    compare(args.stock.resolve(), args.retry.resolve(), args.seeds)
