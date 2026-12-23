"""Inspect post-warmup internal heap trends from one mixed traffic run. Diagnostic only."""
import argparse
import hashlib
import json
from pathlib import Path
import re
from statistics import linear_regression, median

from endurance import snapshots
from soak_report import PROFILES, diagnostic, report, require

HOUR = 12  # Scheduled five-minute polls.
FIELDS = ("free", "alloc", "largest", "free_blocks", "alloc_blocks", "min_free")


def trend(rows):
    require(len(rows) >= 2 * HOUR + 1, "need two hours including warmup")
    require(all(0 < b["t"] - a["t"] <= 330 for a, b in zip(rows, rows[1:])),
            "discontinuous sample times")
    steady = rows[HOUR:]
    hours = [(row["t"] - steady[0]["t"]) / 3600 for row in steady]
    metrics = {}
    for field in FIELDS:
        values = [row["heap"][field] for row in steady]
        metrics[field] = dict(slope_per_hour=linear_regression(hours, values).slope,
                              change=values[-1] - values[0], minimum=min(values), maximum=max(values),
                              median_change=median(values[-HOUR:]) - median(values[:HOUR]))
    # Anchor complete, non-overlapping windows at the end. Leave any
    # partial first window in the regression but out of the hourly series.
    hourly = []
    for i in range(len(steady) % HOUR, len(steady), HOUR):
        window = steady[i:i + HOUR]
        hourly.append(dict(last_sample=HOUR + i + HOUR - 1,
                           **{key: median(s["heap"][key] for s in window) for key in FIELDS}))
    return dict(samples=len(steady), hours=hours[-1], metrics=metrics, hourly_medians=hourly,
                median_windows_overlap=len(steady) < 2 * HOUR)


def inspect(directory, root, mode, *, progress=False, btmf=False):
    require(mode in ("soak", "endurance"), "need a five-minute mixed workload")
    paths = {b: directory / (b + ".log") for b in PROFILES}
    # A collector may append while the mixed-workload validator is running.
    # Reparse only byte-identical board logs, never a trimmed sample prefix.
    hashes = {b: hashlib.sha256(p.read_bytes()).digest() for b, p in paths.items()}
    boundary = {}
    result = report(directory, root, mode, progress=progress, btmf=btmf, boundary=boundary)
    require(not result["health_issues"], "health issues require separate review")
    boards = {}
    for board, path in paths.items():
        data = path.read_bytes()
        require(hashlib.sha256(data).digest() == hashes[board], "health log changed during replay")
        lines = data.decode().splitlines()
        rows = list(snapshots(lines))
        segments = boundary["boards"][board]["segments"]
        require(len(segments) == 1, "multiple boots")
        segment = segments[0]
        require(len(rows) == result["samples"] == segment["samples"] and
                rows[0]["t"] == segment["start_s"] and rows[-1]["t"] == segment["end_s"] and
                segment["sampled_s"] == segment["complete_ot_s"] == segment["span_s"],
                "incomplete boot coverage")
        ids = [line for line in lines if "uart_boot_id" in line]
        if ids:
            require(len(ids) == 2 * len(rows) and len(set(ids)) == 1 and
                    re.fullmatch(r"uart_boot_id=[0-9a-f]{16}", ids[0]), "inconsistent UART boot identity")
        boards[board] = dict(trend(rows), uart_boot_id_observed=bool(ids))
    return dict(diagnostic_only=True, mode=mode, samples=result["samples"], start=result["start"],
                end=result["end"], warmup_polls=HOUR, boards=boards)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=("soak", "endurance"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--progress", action="store_true", help="use closed intervals from a running collector")
    parser.add_argument("--btmf", action="store_true")
    args = parser.parse_args()

    def replay():
        return inspect(args.directory, args.build_root, args.mode, progress=args.progress, btmf=args.btmf)

    try:
        print(json.dumps(diagnostic(args.directory, replay) if args.progress else replay(), indent=2))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
