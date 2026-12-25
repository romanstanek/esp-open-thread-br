#!/usr/bin/env python3
"""Replay four independent health logs against trusted local firmware ELFs.

Each board needs a continuous 48-hour run with at most 900 seconds between
samples, bidirectional IP progress in every interval, and no Thread role
or partition changes during the steady workload. Weaker settings
produce diagnostics only. Uptime clocks do not establish simultaneous
coverage or independent end-to-end delivery. No device access.
Legacy captures support the topology checks with zero Spinel coverage.
When present, any Spinel error or recovery increase fails the run.
Optional fragment histories must match the image and every sample.
Coverage counts only intervals with a complete retained history.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

import endurance
from soak_fragments import fragment_intervals


PROFILES = {"s3": "w5500", "waveshare": "w5500", "mp10": "ch390", "p4": "p4-usb"}
# Fixed lab status prefixes shared by handoff and endurance captures.
HOST_LINKS = {
    "s3": "host=esp32s3 uart=1 rx=17 tx=18 baud=460800",
    "waveshare": "host=esp32s3 uart=1 rx=17 tx=18 baud=460800",
    "mp10": "host=esp32s3 uart=1 rx=18 tx=17 baud=460800",
    "p4": "host=esp32p4 usb_cdc=303a:831a baud=460800",
}
SPAN = 48 * 3600
GAP = 900


def build_directory(board, btmf=False):
    if board not in PROFILES:
        raise ValueError("unknown board")
    if board == "p4":
        return "build-p4-btmf" if btmf else "build-p4-router"
    return ("build-btmf-" if btmf else "build-") + board


def router_history(image):
    markers = [b" router_events=%" in image, b" router_log=" in image]
    if markers[0] != markers[1]:
        raise ValueError("incomplete router history markers")
    return markers[0]


def extended_mac(image):
    markers = [b" " + key.encode() + b"=%" in image for key in endurance.MAC_EXTRA]
    if any(markers) != all(markers):
        raise ValueError("incomplete MAC counter markers")
    return all(markers)


def fleet(logs, root, min_span=SPAN, max_gap=GAP, require_ip_progress=True, *, mac_intervals=None,
          rcp_intervals=None, ip_intervals=None, echo_intervals=None, frag_intervals=None,
          frag_history=None, queue_history=None, btmf=False):
    if set(logs) != set(PROFILES) or min_span <= 0 or max_gap <= 0:
        raise ValueError("require all four boards and positive span and gap")
    captures, digests, reports = set(), set(), {}
    for board, profile in PROFILES.items():
        elf = root / build_directory(board, btmf) / "open_br_ping.elf"
        log = logs[board]
        try:
            if not log.is_file() or not elf.is_file() or not elf.stat().st_size:
                raise ValueError("expected a regular capture and nonempty firmware ELF")
            info = log.stat()
            key = (info.st_dev, info.st_ino)
            if key in captures:
                raise ValueError("reused capture")
            captures.add(key)
            image = elf.read_bytes()
            digest = hashlib.sha256(image).hexdigest()
            if digest in digests:
                raise ValueError("reused firmware identity")
            digests.add(digest)
            intervals = [] if mac_intervals is not None else None
            radio = [] if rcp_intervals is not None else None
            ip = [] if ip_intervals is not None else None
            echo = [] if echo_intervals is not None else None
            with log.open(encoding="utf-8", errors="replace") as lines:
                if frag_intervals is not None:
                    # Use the same captured records for the identity checks and
                    # optional history. Older consoles have no fragment rows.
                    lines = list(lines)
                    windows = None
                    if any("frag_timeout" in line or "echo_queue" in line for line in lines):
                        rows = list(endurance.snapshots(lines, expected_elf=digest))
                        history = frag_history.setdefault(board, []) if frag_history is not None else None
                        queue = queue_history.setdefault(board, []) if queue_history is not None else None
                        windows = fragment_intervals(lines, rows, image, max_gap, history=history,
                                                     queue_history=queue)
                report = endurance.summarize(lines, min_span, max_gap, expected_elf=digest,
                                             require_ip_progress=require_ip_progress, mac_intervals=intervals,
                                             rcp_intervals=radio, ip_intervals=ip, echo_intervals=echo,
                                             require_stable_topology=require_ip_progress,
                                             expected_echo_layout=endurance.echo_layout(image),
                                             expected_router_events=router_history(image),
                                             expected_echo_outcomes=endurance.echo_outcome_layout(image),
                                             expected_mac_extra=extended_mac(image))
            if report["task_profile"] != profile or not report["sample_uptime_checked"]:
                raise ValueError("wrong board task profile or missing sample uptime")
            if mac_intervals is not None:
                mac_intervals[board] = intervals
            if rcp_intervals is not None:
                rcp_intervals[board] = radio
            if ip_intervals is not None:
                ip_intervals[board] = ip
            if frag_intervals is not None:
                frag_intervals[board] = windows
            if echo_intervals is not None:
                echo_intervals[board] = echo
            reports[board] = report
        except OSError as error:
            raise ValueError(f"{board}: cannot read capture or ELF") from error
        except ValueError as error:
            raise ValueError(f"{board}: {error}") from error
    diagnostic = min_span < SPAN or max_gap > GAP or not require_ip_progress
    failed = [board for board, report in reports.items() if report["issues"]]
    return dict(build_profile="btmf" if btmf else "baseline",
                rcp_intervals_observed={board: row["rcp_intervals_observed"] for board, row in reports.items()},
                rcp_coverage_complete=all(row["samples"] > 1 and row["rcp_intervals_observed"] == row["samples"] - 1
                                          for row in reports.values()),
                health_checks_passed=not diagnostic and not failed, diagnostic_only=diagnostic,
                boards_with_issues=failed, boards=reports)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for board in PROFILES:
        parser.add_argument("--" + board, required=True, type=Path, metavar="LOG")
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--btmf", action="store_true", help="use the isolated BTMF firmware ELFs for all boards")
    parser.add_argument("--min-span-s", type=int, default=SPAN)
    parser.add_argument("--max-gap-s", type=int, default=GAP)
    parser.add_argument("--allow-idle", action="store_true", help="diagnostic only, relax IP progress")
    args = parser.parse_args()
    fragments = {}
    try:
        result = fleet({b: getattr(args, b) for b in PROFILES}, args.build_root,
                       args.min_span_s, args.max_gap_s, not args.allow_idle, frag_intervals=fragments, btmf=args.btmf)
    except ValueError as error:
        parser.error(str(error))
    result["frag_intervals_observed"] = {
        board: sum(window is not None for window in windows or ())
        for board, windows in fragments.items()}
    print(json.dumps(result, sort_keys=True, indent=2))
    return int(not result["health_checks_passed"])


if __name__ == "__main__":
    sys.exit(main())
