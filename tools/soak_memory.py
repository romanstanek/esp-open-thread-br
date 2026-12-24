"""Inspect post-warmup internal heap trends from one mixed traffic run. Diagnostic only."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import linear_regression, median

from endurance import snapshots
from fleet_endurance import fleet
from soak_boot import boot_identity
from soak_report import MODES, PROFILES, diagnostic, report, require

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


def inspect(directory, root, mode, *, progress=False, btmf=False, diagnose_loss=False):
    require(mode in ("soak", "endurance"), "need a five-minute mixed workload")
    require(not diagnose_loss or progress, "--diagnose-loss requires --progress")
    paths = {b: directory / (b + ".log") for b in PROFILES}
    # A collector may append while the mixed-workload validator is running.
    # Reparse only byte-identical board logs, never a trimmed sample prefix.
    hashes = {b: hashlib.sha256(p.read_bytes()).digest() for b, p in paths.items()}
    boundary = None if diagnose_loss else {}
    result = report(directory, root, mode, progress=progress, btmf=btmf, boundary=boundary,
                    diagnose_loss=diagnose_loss)
    require(not result["health_issues"], "health issues require separate review")
    if diagnose_loss:
        # Loss diagnostics cannot supply a transition boundary. Recover the
        # segments independently under the same progress span and gap limits.
        minimum = max(1, int(result["observed_span_s"]) - 10)
        boundary = fleet(paths, root, minimum, MODES[mode][1] + 30, btmf=btmf)
        require(not boundary["boards_with_issues"], "health issues require separate review")
    losses = [dict(round=e["round"], direction={"p": "p4_to_mp10", "m": "mp10_to_p4"}[e["direction"]],
                   sample_bounds=e["sample_bounds"], boards={}) for e in result["probes"].get("mesh_losses", [])]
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
        for event in losses:
            start, end = event["sample_bounds"]
            require(0 <= start < end < len(rows) and end == start + 1, "invalid loss interval")
            event["boards"][board] = {key: [rows[i]["heap"][key] for i in (start, end)]
                                      for key in ("free", "min_free", "largest")}
        observed = boot_identity(lines, board, len(rows)) is not None
        boards[board] = dict(trend(rows), boot_id_observed=observed,
                             uart_boot_id_observed=observed and board != "p4")
    return dict(diagnostic_only=True, mode=mode, samples=result["samples"], start=result["start"],
                end=result["end"], warmup_polls=HOUR, boards=boards,
                mesh_losses=len(losses), loss_intervals=losses)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=("soak", "endurance"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--progress", action="store_true", help="use closed intervals from a running collector")
    parser.add_argument("--diagnose-loss", action="store_true",
                        help="include corroborated mesh timeouts in --progress diagnostics")
    parser.add_argument("--btmf", action="store_true")
    args = parser.parse_args()

    def replay():
        return inspect(args.directory, args.build_root, args.mode, progress=args.progress, btmf=args.btmf,
                       diagnose_loss=args.diagnose_loss)

    try:
        print(json.dumps(diagnostic(args.directory, replay) if args.progress else replay(), indent=2))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
