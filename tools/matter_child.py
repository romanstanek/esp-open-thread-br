"""Read-only Thread parent observations for a pinned two-light Matter command trial."""
import json
import os
import time

from fleet_endurance import HOST_LINKS
from handoff_peers import boot_capable, peer_build, qualified_candidate
from handoff_topology import parse_status
from matter_grants import MS, TOLERANCE
from power_survivor import SECOND, check_records
from sleepy_child import require, snapshot
from soak_report import unique_fields

COMMANDS = ("lab status", "ot child table", "ot childip", "ot child table", "lab status")


def collect(path, board, exchange, *, clock=time):
    """Use the existing console owner. Replies omit prompts and echoes but retain Done."""
    require(board in HOST_LINKS)
    rows = []
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        for command in COMMANDS:
            start = [clock.time_ns(), clock.monotonic_ns()]
            reply = exchange(board, command)
            row = dict(board=board, command=command, reply=reply, start=start,
                       end=[clock.time_ns(), clock.monotonic_ns()])
            print(json.dumps(row), file=out, flush=True)
            rows.append(row)
    check_records(rows, [(board, cmd) for cmd in COMMANDS])


def observation(path, pair, gateways, endpoints, images, *, first_command=None, grant_offset=None):
    with open(path, encoding="utf-8") as stream:
        rows = [json.loads(line, object_pairs_hook=unique_fields) for line in stream]
    require(rows and isinstance(rows[0], dict))
    board = rows[0].get("board")
    require(isinstance(board, str) and board in HOST_LINKS)
    check_records(rows, [(board, cmd) for cmd in COMMANDS])
    if grant_offset is not None:
        for row in rows:
            for wall, mono in (row["start"], row["end"]):
                require(abs(wall - mono - grant_offset) <= TOLERANCE)
    build = peer_build(pair.builds, board, True)
    require(build[0] == images[board] and boot_capable(pair.builds, board, True))
    excerpt = []
    parent = None
    for row in rows:
        excerpt.append(row["command"])
        text = row["reply"]
        if row["command"] != "lab status":
            excerpt.append(text.strip())
            continue
        current = parse_status(text)
        require(current.elf == build[0] and current.host == HOST_LINKS[board] and current.boot_id)
        if parent is None:
            parent = current
        require(current.router == parent.router)
        for label, (gateway, _) in gateways.items():
            require(current.channel == gateway.channel and current.partition == gateway.partition)
            # An attached third or fourth router can parent a light while
            # Ethernet forwarding is idle. Check any advertised routes.
            if current.routes:
                require(current.routes == gateway.routes)
            if pair.boards[label] == board:
                require(current.router == gateway.router)
            else:
                require(current.locator != gateway.locator and
                        not (current.role == gateway.role == "leader"))
        excerpt.extend(line for line in text.splitlines() if line.startswith(
            ("app_elf_sha256=", "host=", "thread_router ")))
    child = snapshot("\n".join(excerpt), build, endpoints[2], parent.partition, parent.channel,
                     always_on=endpoints[1])
    # Age is truncated to seconds. Use the earliest possible closing
    # table read and allow for the whole unseen fraction of its last second.
    # Cover the closing status and, before the trial, the first command's
    # start millisecond. This cannot prove attachment between observations.
    _, _, age, timeout, _ = child
    elapsed = max(end - start for start, end in zip(rows[-2]["start"], rows[-1]["end"]))
    if first_command is not None:
        elapsed = max(elapsed, first_command + MS - rows[-2]["start"][0])
    require(elapsed <= (timeout - age - 1) * SECOND)
    return board, parent, child, rows[0]["start"], rows[-1]["end"]


def review(paths, pair, gateways, endpoints, commands, identities):
    """Correlate the same endpoints, clock, firmware, channel and partition. Return no IDs."""
    require(len(paths) == 2 and set(gateways) == {"a", "b"})
    images = qualified_candidate(pair.builds, pair.pin)["app_elf_sha256"]
    # Command results truncate to milliseconds. Exclude both boundary milliseconds.
    start = commands[0]["started_ms"] * MS
    end = (commands[-1]["completed_ms"] + 1) * MS
    before, after = [observation(path, pair, gateways, endpoints, images,
                                 first_command=boundary, grant_offset=identities.get("grant_offset"))
                     for path, boundary in zip(paths, (start, None))]
    require(0 < start - before[4][0] <= 30 * SECOND and 0 <= after[3][0] - end <= 30 * SECOND)
    require(abs((after[3][0] - before[4][0]) - (after[3][1] - before[4][1])) <= TOLERANCE)
    if "parent_end" in identities:
        require(before[3][0] > identities["parent_end"])
    if before[0] == after[0]:
        require(before[1].router == after[1].router)
    result = {"parent_changed": before[0] != after[0], "locator_changed": before[2][1] != after[2][1]}
    for phase, (board, _, child, _, _) in zip(("before", "after"), (before, after)):
        mac, _, age, timeout, awake = child
        require(identities.setdefault("sleepy", mac) == mac)
        if awake is not None:
            require(identities.setdefault("always_on", awake) == awake and awake != mac)
        result[phase] = dict(board=board, age_s=age, timeout_s=timeout, always_on_seen=awake is not None)
    identities["parent_end"] = after[4][0]
    return result
