"""Optional host call timing for the single-owner collector and offline replay."""
import argparse
from datetime import datetime, timedelta, timezone
from itertools import chain
import json
from pathlib import Path
from time import monotonic_ns

from soak_report import MODES, require, unique_fields
from soak_routes import diagnostic_pairs


ORDER = ("s3", "waveshare", "mp10", "p4")
SKEW = timedelta(milliseconds=5)
US = timedelta(microseconds=1)


def stamp():
    return [datetime.now(timezone.utc).isoformat(), monotonic_ns()]


class Round:
    """Wrap existing calls once. Never retry, record arguments or issue probes."""

    def __init__(self, index):
        self.index = index
        self.calls = {}
        self.closed = False

    def run(self, board, function, *args, **kwargs):
        require(not self.closed and len(self.calls) < 4 and board == ORDER[len(self.calls)], "unexpected call")
        self.closed = True  # A raised exception leaves this round unusable.
        start = stamp()
        result = function(*args, **kwargs)
        end = stamp()
        self.calls[board] = [start, end]
        if board in ORDER[:2]:
            self.calls[board].append(result.returncode)
        self.closed = False
        return result

    def finish(self, stream):
        require(not self.closed and tuple(self.calls) == ORDER, "incomplete or repeated round")
        self.closed = True
        done = stamp()
        print(json.dumps(dict(index=self.index, calls=self.calls, done=done)), file=stream, flush=True)
        return done[0]  # Use this exact UTC instant for the timeline probe event.


def validate(row, index, pairs, mesh, completed, previous):
    require(type(row) is dict and set(row) == {"index", "calls", "done"} and
            type(row["index"]) is int and row["index"] == index and
            type(row["calls"]) is dict and set(row["calls"]) == set(ORDER), "wrong timing record")
    prior = previous
    anchor = None

    def read(point):
        nonlocal prior, anchor
        require(type(point) is list and len(point) == 2 and type(point[0]) is str and
                type(point[1]) is int and point[1] >= 0, "invalid clock sample")
        wall, mono = datetime.fromisoformat(point[0]), point[1]
        require(wall.utcoffset() == timedelta(0) and
                (prior is None or (wall >= prior[0] and mono >= prior[1])), "clock went backwards")
        if anchor is None:
            anchor = wall, mono
        require(abs(((wall - anchor[0]) // US) * 1000 - (mono - anchor[1])) <= 5_000_000,
                "clocks disagree within round")
        prior = wall, mono
        return wall

    summary = {}
    last = None
    for j, board in enumerate(ORDER):
        call = row["calls"][board]
        require(type(call) is list and len(call) == (3 if j < 2 else 2), "invalid call record")
        start, end = read(call[0]), read(call[1])
        metrics = dict(duration_us=(end - start) // US)
        if last is not None:
            metrics["since_previous_return_us"] = (start - last) // US
        if j < 2:
            pair = pairs[j]
            rc = call[2]
            lost = pair.rtts[0] is None
            require(type(rc) is int and (rc == 0 or (lost and 0 < rc <= 255)), "inconsistent ping exit")
            receipt = max(pair.received.values())
            first = (pair.received[1] - timedelta(milliseconds=pair.rtts[1] + 1000)
                     if lost else pair.sent[0])
            require(pair.earliest <= start <= first + SKEW and receipt <= end,
                    "ping call does not contain the observed exchange")
            metrics.update(returncode=rc, after_receipt_us=(end - receipt) // US)
        else:
            rtt = mesh[j-2]
            require(end - start + SKEW >= timedelta(milliseconds=1000 if rtt is None else rtt),
                    "mesh wait shorter than observed exchange")
        summary[board] = metrics
        last = end
    require(read(row["done"]) == completed, "wrong timeline completion")
    summary["after_mesh_us"] = (completed - last) // US
    return summary, prior


def analyze(directory, root, mode, *, btmf=False):
    mesh = []
    result, pairs, rounds = diagnostic_pairs(directory, root, mode, btmf, mesh_rtts=mesh, allow_wired_loss=True)
    require(len(mesh) == len(rounds), "mesh length mismatch")
    events = []
    previous = None
    with (directory / "calls.jsonl").open() as stream:
        # The collector can have newer rounds beyond the last closed poll.
        for i, completed in enumerate(rounds):
            line = stream.readline(4096)
            require(line.endswith("\n"), "missing call record")
            row = json.loads(line, object_pairs_hook=unique_fields)
            wired = pairs[2*i:2*i+2]
            timings, previous = validate(row, i, wired, mesh[i], completed, previous)
            if any(ms is None or ms >= 1000 for ms in chain(wired[0].rtts, wired[1].rtts, mesh[i])):
                events.append(dict(round=i, timings=timings))
    return dict(diagnostic_only=True, passed=False, rounds=len(rounds),
                health_issues=result["health_issues"], events=events)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--btmf", action="store_true")
    args = parser.parse_args()
    try:
        summary = analyze(args.directory, args.build_root, args.mode, btmf=args.btmf)
    except (OSError, ValueError, OverflowError, RecursionError):
        parser.error("check call records, completed samples and build evidence")
    print(json.dumps(summary, indent=2))
