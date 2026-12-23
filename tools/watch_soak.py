"""Observe one already-running soak and its follow-up from files only.

This observer never opens a device, launches a workload or changes a capture.
The output directory must be new. Only final.json can establish a paired pass.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time

from soak_report import MODES, report, transition


def save(directory, name, result):
    pending = directory / (name + ".tmp")
    with pending.open("x") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
        stream.write("\n")
    pending.rename(directory / (name + ".json"))
    print(datetime.now(timezone.utc).isoformat(), name, flush=True)


def wait_for(directory, deadline, *, first_interval=False):
    # Scan each complete timeline line once. Markers only trigger replay.
    path = directory / "timeline.jsonl"
    offset = 0
    while True:
        if path.exists():
            current = path.stat()
            if current.st_size < offset:
                raise ValueError("collector timeline truncated")
            with path.open("rb") as stream:
                stream.seek(offset)
                for line in stream:
                    if not line.endswith(b"\n"):
                        break
                    offset += len(line)
                    event = json.loads(line)
                    if event.get("completed") is True or (first_interval and event.get("sample") == 1):
                        stamp = datetime.fromisoformat(str(event.get("utc")).replace("Z", "+00:00"))
                        if stamp.tzinfo is None or stamp.timestamp() > deadline:
                            raise ValueError("late or undated collector event")
                        return
            if time.time() - current.st_mtime > 330:
                raise ValueError("collector timeline stopped advancing")
        if time.time() > deadline:
            raise ValueError("expected timeline event did not arrive")
        time.sleep(30)


def diagnostic(directory, replay):
    # Board files are appended sequentially before the timeline sample.
    def samples():
        with (directory / "timeline.jsonl").open("rb") as stream:
            return sum(b'"sample"' in line and line.endswith(b"\n") for line in stream)

    count = samples()
    try:
        return replay()
    except ValueError:
        time.sleep(31)
        if samples() <= count:
            raise
    return replay()


def observe(soak, followup, directory, root, *, btmf=False):
    for capture in (soak, followup):
        if directory.resolve().is_relative_to(capture.resolve()):
            raise ValueError("keep observer output outside the capture directories")
    directory.mkdir(mode=0o700)
    # Check the existing stream immediately, without consuming its writer lock.
    snapshot = diagnostic(soak, lambda: report(soak, root, "soak", progress=True, btmf=btmf))
    if snapshot["health_issues"]:
        raise ValueError("current soak has health issues")
    save(directory, "checkpoint", snapshot)
    start = datetime.fromisoformat(snapshot["start"]).timestamp()
    soak_end = start + MODES["soak"][0]
    wait_for(soak, soak_end + 330)
    # Allow for the handoff and one full five-minute sample interval.
    wait_for(followup, soak_end + 990, first_interval=True)
    handoff = diagnostic(followup, lambda: transition(soak, followup, root, btmf=btmf, progress=True))
    save(directory, "handoff", handoff)
    next_start = datetime.fromisoformat(handoff["endurance"]["start"]).timestamp()
    wait_for(followup, next_start + MODES["endurance"][0] + 330)
    final = transition(soak, followup, root, btmf=btmf)
    if not final["passed"] or final["diagnostic_only"]:
        raise ValueError("paired replay did not qualify")
    save(directory, "final", final)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("soak", type=Path)
    parser.add_argument("followup", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--btmf", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        observe(args.soak, args.followup, args.output, args.build_root, btmf=args.btmf)
    except (OSError, ValueError, OverflowError) as error:
        parser.exit(2, f"Observer stopped: {error}\n")
