"""Sample the studio server and record a guarded local clear on the isolated test peer."""
import json
import os
import time

from mdns_wire import require
from studio_service import service_leases

COMMAND = "ot srp server service"
PEER_STEPS = (
    ("ot srp client host", 'name:"lab-node", state:Registered, addrs:auto\nDone'),
    ("ot srp client service", 'instance:"studio", name:"_demo._udp", state:Registered, '
                              'port:12347, priority:0, weight:0\nDone'),
    ("ot srp client host clear", "Done"),
    ("ot srp client service", "Done"),
)
SECOND = 10**9
FIELDS = {"command", "start_ns", "end_ns", "start_mono_ns", "end_mono_ns", "reply"}


def unique(items):
    row = dict(items)
    require(len(row) == len(items), "duplicate studio field")
    return row


def validate_exchange(row, command, first, previous):
    require(type(row) is dict and row.keys() == FIELDS and row["command"] == command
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


def sample(row, peer, first, previous):
    validate_exchange(row, COMMAND, first, previous)
    remaining, key, ttl = service_leases(row["reply"], peer)
    if remaining == "deleted" and previous:
        # On natural expiry the pinned server retains the name without
        # moving the key deadline. A fresh deregistration can reset it.
        _, old_key, _ = service_leases(previous["reply"], peer)
        elapsed = row["end_ns"] - previous["end_ns"]
        require(abs(elapsed - (old_key - key) * 10**6) <= 1_250_000_000,
                "studio key deadline changed on deletion")
    return remaining, ttl


def peer_reply(row, expected):
    reply = row["reply"]
    require(type(reply) is str and reply.replace("\r\n", "\n").removesuffix("\n") == expected,
            "unexpected studio peer registration or clear reply")


def verify_peer_clear(lines, first, previous, following, marker):
    require(previous and previous["end_ns"] < marker, "no live sample before clear")
    rows = [json.loads(line, object_pairs_hook=unique) for line in lines]
    require(len(rows) == len(PEER_STEPS), "missing studio peer exchanges")
    for row, (command, expected) in zip(rows, PEER_STEPS):
        validate_exchange(row, command, first, previous)
        require(row["start_ns"] > marker, "peer exchange before clear marker")
        peer_reply(row, expected)
        previous = row
    validate_exchange(following, COMMAND, first, previous)
    return previous["end_ns"]


def replay(lines, peer, times, *, peer_lines=None):
    """Return completed lease samples and their common granted service TTL."""
    first = previous = None
    samples = []
    granted_ttl = None
    empty_ns = None
    deleted = False
    for line in lines:
        require(not deleted, "extra queries after studio deletion")
        row = json.loads(line, object_pairs_hook=unique)
        remaining, ttl = sample(row, peer, first, previous)
        if ttl is not None:
            require(granted_ttl in (None, ttl), "studio service TTL changed during trial")
            granted_ttl = ttl
        require(times[4] < row["start_ns"] and row["end_ns"] < times[6], "query outside studio interval")
        if peer_lines is not None and row["end_ns"] > times[5]:
            require(remaining != "deleted", "server not live after clear")
            empty_ns = verify_peer_clear(peer_lines, first, previous, row, times[5])
            peer_lines = None
        if empty_ns is not None and remaining != "deleted":
            # Each sample can tighten the lower bound on the grant time.
            grant_ns = row["end_ns"] + (remaining - 180000) * 10**6
            require(grant_ns <= empty_ns + 1_250_000_000, "studio grant after verified peer clear")
        first = first or row
        previous = row
        deleted = remaining == "deleted"
        samples.append(f'{row["end_ns"]} {remaining}')
    require(deleted, "studio deletion not observed")
    require(peer_lines is None, "missing server observation after peer clear")
    require(granted_ttl is not None, "missing live studio grant")
    return samples, granted_ttl


def timed_exchange(out, command, exchange, clock):
    row = dict(command=command, start_ns=clock.time_ns(), start_mono_ns=clock.monotonic_ns())
    row["reply"] = exchange(command)
    row.update(end_ns=clock.time_ns(), end_mono_ns=clock.monotonic_ns())
    print(json.dumps(row), file=out, flush=True)
    return row


def clear_peer(path, exchange, *, clock=time):
    """Run once on the isolated test peer immediately after marking clear."""
    first = previous = None
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
        for command, expected in PEER_STEPS:
            row = timed_exchange(out, command, exchange, clock)
            validate_exchange(row, command, first, previous)
            peer_reply(row, expected)
            first = first or row
            previous = row


def collect(path, peer, exchange, *, clock=time, timeout_s=900):
    """Start after studio registers. The peer owner performs the marked silent clear."""
    require(type(timeout_s) is int and timeout_s > 0, "invalid observation limit")
    first = previous = None
    deadline = clock.monotonic_ns() + timeout_s * SECOND
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
        while clock.monotonic_ns() < deadline:
            row = timed_exchange(out, COMMAND, exchange, clock)
            remaining, _ = sample(row, peer, first, previous)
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
