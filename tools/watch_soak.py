"""Observe one already-running soak and its follow-up from files only.

This observer never opens a device, launches a workload or changes a capture.
The output directory must be new. Only final.json can establish a paired pass.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time

from fleet_endurance import PROFILES
from soak_boot import inspect
from soak_report import MODES, diagnostic, expected_probe_results, report, transition, unique_fields


INPUTS = ("timeline.jsonl", "wired.txt", "mesh.txt", *(board + ".log" for board in PROFILES))


PROBE_NAMES = {
    "m": "MP10 to P4", "p": "P4 to MP10",
    "s8": "wired S3 8 bytes", "s1232": "wired S3 1232 bytes",
    "w8": "wired Waveshare 8 bytes", "w1232": "wired Waveshare 1232 bytes",
}


class CaptureHistory:
    """Bind replays to one append-only capture, without locking its writer."""

    def __init__(self, directory):
        self.directory = directory
        self.files = {}
        self.sealed = False

    def check(self, *, seal=False):
        for name in INPUTS:
            path = self.directory / name
            with path.open("rb") as stream:
                info = os.fstat(stream.fileno())
                identity = info.st_dev, info.st_ino
                size = info.st_size
                digest = hashlib.sha256()
                old, length, expected = self.files.get(name, (identity, 0, digest.digest()))
                if identity != old or size < length or (self.sealed and size != length):
                    raise ValueError(f"capture changed or replaced: {name}")
                # Read exactly the initial size. A growing file may already
                # have another partial line while we check the saved prefix.
                for end in (length, size):
                    while stream.tell() < end:
                        chunk = stream.read(min(end - stream.tell(), 1024 * 1024))
                        if not chunk:
                            raise ValueError(f"capture truncated: {name}")
                        digest.update(chunk)
                    if end == length and digest.digest() != expected:
                        raise ValueError(f"capture history changed: {name}")
                self.files[name] = identity, size, digest.digest()
        self.sealed |= seal


def save(directory, name, result):
    pending = directory / (name + ".tmp")
    with pending.open("x") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
        stream.write("\n")
    pending.rename(directory / (name + ".json"))
    print(datetime.now(timezone.utc).isoformat(), name, flush=True)


def wait_for(directory, deadline, *, first_interval=False, prior_loss=None):
    # Scan each complete timeline line once. Markers only trigger replay.
    path = directory / "timeline.jsonl"
    offset = 0
    identity = None
    last_advance = None
    while True:
        if path.exists():
            with path.open("rb") as stream:
                current = os.fstat(stream.fileno())
                key = current.st_dev, current.st_ino
                if identity is not None and key != identity:
                    raise ValueError("collector timeline replaced")
                identity = key
                if current.st_size < offset:
                    raise ValueError("collector timeline truncated")
                previous = offset
                stream.seek(offset)
                for line in stream:
                    if not line.endswith(b"\n"):
                        break
                    offset += len(line)
                    event = json.loads(line, object_pairs_hook=unique_fields)
                    if not isinstance(event, dict):
                        raise ValueError("invalid timeline event")
                    # Progress replay ends at a closed health interval. A
                    # failed round after it already rules out qualification.
                    if "probes" in event or "results" in event:
                        index = event.get("probes")
                        expected = expected_probe_results(index)
                        results = event.get("results")
                        if not isinstance(results, dict) or results.keys() != expected.keys():
                            raise ValueError("invalid collector probe")
                        if prior_loss in ((index, "m"), (index, "p")):
                            expected[prior_loss[1]] = False
                            prior_loss = None  # Only the previously verified loss.
                        # Only print known labels, never raw capture values.
                        if any(type(value) is not bool for value in results.values()):
                            raise ValueError(f"invalid collector probe result at round {index}")
                        mismatches = [PROBE_NAMES[key] + (" failed" if ok else " unexpectedly passed")
                                      for key, ok in expected.items() if results[key] is not ok]
                        if mismatches:
                            raise ValueError(f"collector probe mismatch at round {index}: " + ", ".join(mismatches))
                    if event.get("completed") is True or (first_interval and event.get("sample") == 1):
                        stamp = datetime.fromisoformat(str(event.get("utc")).replace("Z", "+00:00"))
                        if stamp.tzinfo is None or stamp.timestamp() > deadline:
                            raise ValueError("late or undated collector event")
                        return stamp
            # A partial line or a touched file is not evidence of progress.
            now = time.monotonic()
            if last_advance is None or offset != previous:
                last_advance = now
            if time.time() - current.st_mtime > 330 or now - last_advance > 330:
                raise ValueError("collector timeline stopped advancing")
        elif identity is not None or not first_interval:
            # Only a future stage may not have created its timeline yet.
            raise ValueError("collector timeline disappeared")
        if time.time() > deadline:
            raise ValueError("expected timeline event did not arrive")
        time.sleep(30)


def wait_for_retry(prior, soak, directory, root, *, btmf=False):
    """Observe a single mesh timeout, then a separate collector's fresh soak.

    Never turn diagnostic replay of the failed run into a qualifying stage.
    """
    def snapshot():
        result = diagnostic(prior, lambda: report(prior, root, "soak", progress=True,
                                                  diagnose_loss=True, btmf=btmf))
        losses = result["probes"].get("mesh_losses", [])
        if (result["health_issues"] or len(losses) != 1 or result["passed"]
                or not result["diagnostic_only"]):
            raise ValueError("expected one isolated mesh loss in failed soak")
        return result, (losses[0]["round"], losses[0]["direction"])

    history = CaptureHistory(prior)
    history.check()
    initial, loss = snapshot()
    history.check()
    save(directory, "prior-checkpoint", initial)
    start = datetime.fromisoformat(initial["start"])
    span, interval = MODES["soak"]
    end = wait_for(prior, start.timestamp() + span + 330, prior_loss=loss)
    history.check(seal=True)
    final, confirmed = snapshot()
    # Diagnostic replay ends at the last sample. Check the actual collector
    # footer separately, including its anomaly count and position.
    with (prior / "timeline.jsonl").open() as stream:
        lines = stream.readlines()
    footer = json.loads(lines[-1], object_pairs_hook=unique_fields) if lines else None
    if (confirmed != loss or initial["start"] != final["start"]
            or final["samples"] != span // interval + 1 or final["observed_span_s"] < span
            or any(clock["uptime_span_s"] < span for clock in final["clocks"].values())
            or len(lines) != 3 + span // interval + span // 30
            or not isinstance(footer, dict) or set(footer) != {"utc", "completed", "probe_anomalies"}
            or footer["completed"] is not True or type(footer["probe_anomalies"]) is not int
            or footer["probe_anomalies"] != 1 or not isinstance(footer["utc"], str)
            or datetime.fromisoformat(footer["utc"].replace("Z", "+00:00")) != end
            or end <= datetime.fromisoformat(final["end"])):
        raise ValueError("inconsistent failed soak completion")
    history.check()
    save(directory, "prior-failed", final)
    # Allow the retry collector five minutes to start, one interval to
    # collect the first ten rounds and thirty seconds to close the sample.
    wait_for(soak, end.timestamp() + 300 + interval + 30, first_interval=True)
    return end


def observe(soak, followup, directory, root, *, btmf=False, after_loss=None, require_boot_ids=False):
    captures = (soak, followup) if after_loss is None else (after_loss, soak, followup)
    if len({path.resolve() for path in captures}) != len(captures):
        raise ValueError("provide distinct capture directories")
    for capture in captures:
        if directory.resolve().is_relative_to(capture.resolve()):
            raise ValueError("keep observer output outside the capture directories")
    directory.mkdir(mode=0o700)
    if after_loss is not None:
        end = wait_for_retry(after_loss, soak, directory, root, btmf=btmf)

    def replay(*, paired=False, progress=False):
        if require_boot_ids:
            result = inspect(soak, root, "soak", followup=followup if paired else None,
                             progress=progress, btmf=btmf)
            # Diagnostic progress always has passed=False. Require positive
            # evidence on every host before committing to another long wait.
            if result.get("boot_id_coverage") != dict.fromkeys(PROFILES, True):
                raise ValueError("incomplete host boot ID coverage")
            return result
        if paired:
            return transition(soak, followup, root, btmf=btmf, progress=progress)
        return report(soak, root, "soak", progress=progress, btmf=btmf)

    # Check the existing stream immediately, without consuming its writer lock.
    baseline = CaptureHistory(soak)
    baseline.check()
    snapshot = diagnostic(soak, lambda: replay(progress=True))
    if snapshot["health_issues"]:
        raise ValueError("current soak has health issues")
    if after_loss is not None:
        delay = (datetime.fromisoformat(snapshot["start"]) - end).total_seconds()
        if not 0 <= delay < 300:
            raise ValueError("retry overlaps prior run or started too late")
    baseline.check()
    save(directory, "checkpoint", snapshot)
    start = datetime.fromisoformat(snapshot["start"]).timestamp()
    soak_end = start + MODES["soak"][0]
    wait_for(soak, soak_end + 330)
    # Stop here on a failed retry, even if no follow-up ever starts.
    baseline.check(seal=True)
    qualified = replay()
    if not qualified["passed"] or qualified["diagnostic_only"] or qualified["start"] != snapshot["start"]:
        raise ValueError("completed soak did not qualify or changed identity")
    baseline.check()
    save(directory, "soak", qualified)
    # Paired replay stores boot coverage at the top level only.
    qualified = {k: v for k, v in qualified.items() if k != "boot_id_coverage"}
    # Allow for the handoff and one full five-minute sample interval.
    wait_for(followup, soak_end + 990, first_interval=True)
    week = CaptureHistory(followup)
    week.check()
    handoff = diagnostic(followup, lambda: replay(paired=True, progress=True))
    if handoff["soak"] != qualified:
        raise ValueError("soak evidence changed at handoff")
    baseline.check()
    week.check()
    save(directory, "handoff", handoff)
    next_start = datetime.fromisoformat(handoff["endurance"]["start"]).timestamp()
    wait_for(followup, next_start + MODES["endurance"][0] + 330)
    week.check(seal=True)
    baseline.check()
    final = replay(paired=True)
    if not final["passed"] or final["diagnostic_only"]:
        raise ValueError("paired replay did not qualify")
    if final["soak"] != qualified or final["endurance"]["start"] != handoff["endurance"]["start"]:
        raise ValueError("paired evidence changed after handoff")
    baseline.check()
    week.check()
    save(directory, "final", final)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("soak", type=Path)
    parser.add_argument("followup", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--require-boot-ids", action="store_true",
                        help="require continuous boot IDs on all four boards at each replay checkpoint")
    parser.add_argument("--after-loss", type=Path, metavar="PRIOR_SOAK",
                        help="first observe a separate 48-hour attempt with one confirmed mesh timeout")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        observe(args.soak, args.followup, args.output, args.build_root, btmf=args.btmf,
                after_loss=args.after_loss, require_boot_ids=args.require_boot_ids)
    except OSError as error:
        parser.exit(2, f"Observer stopped: {type(error).__name__} (errno {error.errno})\n")
    except (ValueError, OverflowError) as error:
        parser.exit(2, f"Observer stopped: {error}\n")
