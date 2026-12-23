"""Read the isolated studio registration from the existing console owner."""
import json
import os
import time

from mdns_wire import require
from studio_service import service_leases

COMMAND = "ot srp server service"
SECOND = 10**9
FIELDS = {"command", "start_ns", "end_ns", "start_mono_ns", "end_mono_ns", "reply"}


def unique(items):
    row = dict(items)
    require(len(row) == len(items), "duplicate studio field")
    return row


def sample(row, peer, first, previous):
    require(type(row) is dict and row.keys() == FIELDS and row["command"] == COMMAND
            and type(row["reply"]) is str, "invalid studio exchange")
    require(all(type(row[key]) is int and row[key] > 0 for key in FIELDS - {"command", "reply"}),
            "invalid studio timestamp")
    if previous:
        require(previous["end_ns"] < row["start_ns"] and previous["end_mono_ns"] < row["start_mono_ns"],
                "overlapping studio queries")
        require(row["end_ns"] - previous["end_ns"] <= 12 * SECOND, "studio observation gap")
    for suffix in ("_ns", "_mono_ns"):
        require(0 < row["end" + suffix] - row["start" + suffix] < SECOND, "slow studio query")
    origin = first or row
    offset = origin["start_ns"] - origin["start_mono_ns"]
    for key in ("start", "end"):
        require(abs(row[key + "_ns"] - row[key + "_mono_ns"] - offset) <= SECOND // 4,
                "studio clock change")
    remaining, key = service_leases(row["reply"], peer)
    if remaining == "deleted" and previous:
        # On natural expiry the pinned server retains the name without
        # moving the key deadline. A fresh deregistration can reset it.
        _, old_key = service_leases(previous["reply"], peer)
        elapsed = row["end_ns"] - previous["end_ns"]
        require(abs(elapsed - (old_key - key) * 10**6) <= 1_250_000_000,
                "studio key deadline changed on deletion")
    return remaining


def replay(lines, peer, times):
    """Extract only completed commands. The Ethernet verifier checks grant timing."""
    first = previous = None
    samples = []
    deleted = False
    for line in lines:
        require(not deleted, "extra queries after studio deletion")
        row = json.loads(line, object_pairs_hook=unique)
        remaining = sample(row, peer, first, previous)
        require(times[4] < row["start_ns"] and row["end_ns"] < times[6], "query outside studio interval")
        first = first or row
        previous = row
        deleted = remaining == "deleted"
        samples.append(f'{row["end_ns"]} {remaining}')
    require(deleted, "studio deletion not observed")
    return samples


def collect(path, peer, exchange, *, clock=time, timeout_s=900):
    """Start after studio registers. The peer owner performs the marked silent clear."""
    require(type(timeout_s) is int and timeout_s > 0, "invalid observation limit")
    first = previous = None
    deadline = clock.monotonic_ns() + timeout_s * SECOND
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
        while clock.monotonic_ns() < deadline:
            row = dict(command=COMMAND, start_ns=clock.time_ns(), start_mono_ns=clock.monotonic_ns())
            row["reply"] = exchange(COMMAND)
            row.update(end_ns=clock.time_ns(), end_mono_ns=clock.monotonic_ns())
            print(json.dumps(row), file=out, flush=True)
            remaining = sample(row, peer, first, previous)
            if remaining == "deleted":
                require(previous, "studio already deleted")
                return
            first = first or row
            previous = row
            # Keep cadence measured from request launch, including serial time.
            interval = 1 if remaining <= 12000 else 9
            wake = min(deadline, row["start_mono_ns"] + interval * SECOND)
            clock.sleep(max(0, wake - clock.monotonic_ns()) / SECOND)
    raise ValueError("studio observation limit reached without deletion")
