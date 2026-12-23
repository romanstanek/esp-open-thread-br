"""Correlate the collector's last failed Mac lookup with prior wired probes."""
from datetime import datetime, timedelta
import json

from soak_probes import wired_pair
from soak_report import MODES, require, timeline, unique_fields


def failure(directory, prefix, interface):
    with (directory / "failed-route.json").open() as stream:
        row = json.load(stream, object_pairs_hook=unique_fields)
    common = {"utc", "index", "peer"}
    require(isinstance(row, dict) and common <= row.keys() and row["peer"] in ("s", "w")
            and isinstance(row["utc"], str) and interface == "en0", "invalid lookup")
    if row.keys() == common | {"timeout"}:
        require(row["timeout"] is True, "invalid timeout")
        outcome = "timeout"
    else:
        require(row.keys() == common | {"hop", "code", "stdout", "stderr"}
                and row["hop"] in ("m", "p", "-") and type(row["code"]) is int
                and all(isinstance(row[k], str) for k in ("stdout", "stderr"))
                and (row["code"] or row["hop"] == "-"), "expected failed lookup")
        outcome = "command_failed" if row["code"] else "unrecognized_path"

    stamp = datetime.fromisoformat(row["utc"].replace("Z", "+00:00"))
    index = row["index"]
    require(type(index) is int and index > 0, "need a completed probe round")
    losses = {}
    with (directory / "timeline.jsonl").open() as stream:
        header = json.loads(stream.readline(), object_pairs_hook=unique_fields)
        require(isinstance(header, dict) and header.get("mode") in MODES, "unknown run")
        stream.seek(0)
        start, previous, samples, rounds = timeline(
            stream, header["mode"], progress=True, mesh_losses=losses, interrupted=index)
    require(stamp.utcoffset() == timedelta(0) and previous < stamp
            and index * 30 <= (stamp - start).total_seconds() < (index + 1) * 30,
            "failure outside scheduled round")

    # Each successful lookup is followed by exactly one ping6 transcript.
    # A failure on the second peer leaves the first pair in the partial round.
    targets = {}
    seen = set()
    host = None
    per_sample = MODES[header["mode"]][1] // 30
    with (directory / "wired.txt").open() as stream:
        for i, completed in enumerate([*rounds, stamp]):
            earliest = start + timedelta(seconds=i * 30 if i % per_sample else samples[i // per_sample])
            for key, size in zip("sw", (8, 1232) if i % 2 else (1232, 8)):
                if i == index and key == row["peer"]:
                    # Detection follows the collector's two-second lookup
                    # timeout. The lookup starts after any earlier wired pair.
                    if outcome == "timeout":
                        require(stamp - earliest >= timedelta(seconds=2),
                                "insufficient time for lookup timeout")
                    break
                source, target, _, _, earliest = wired_pair(
                    stream, size, seen, completed, earliest, nan_events=[], index=i)
                if host is None:
                    host = source
                require(host == source and target in prefix and targets.setdefault(key, target) == target,
                        "inconsistent wired endpoints")
            # Only completed rounds ran the two sequential mesh probes.
            # Each recorded loss costs one second after the final wired
            # reply. Match soak_probes' 5 ms allowance for timestamp skew.
            if i in losses:
                require(completed - earliest >= timedelta(milliseconds=1000 * len(losses[i]) - 5),
                        "insufficient time for mesh timeouts")
        require(len(set(targets.values())) == 2 and not stream.read(1), "incomplete or extra probes")
    return dict(round=index, peer={"s": "s3", "w": "waveshare"}[row["peer"]],
                outcome=outcome, prior_mesh_losses=sum(map(len, losses.values()))), stamp.isoformat(), targets[row["peer"]]
