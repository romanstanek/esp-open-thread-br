"""Collect the four-board split registration without starting clients or adding services.

The console owner supplies complete, echo-free replies including OT's Done.
Only the original add receipts come from outside the live read-only exchange.
"""
from contextlib import redirect_stdout
from io import StringIO
from ipaddress import IPv6Address
import os
from pathlib import Path
import re

from mdns_wire import require
import split_publishers
from split_thread import PUBLISHERS, address
from split_trial import GATEWAYS, GROUP_STATUS, OBSERVERS, PERMISSIONS, check_idle, group_off, status, status_excerpt

CLIENT = ("ot ipaddr -v", "ot srp client state", "ot srp client server",
          "ot srp client host", "ot srp client service")
SERVER = ("ot ipaddr mleid", "lab srp status", "ot srp server service")


def receipts(adds):
    require(isinstance(adds, dict) and set(adds) == set(OBSERVERS), "need both original publisher receipts")
    result = {}
    for board, (label, (_, port, txt)) in zip(OBSERVERS, PUBLISHERS.items()):
        expected = f"ot srp client service add {label} _demo._udp {port} 0 0 03763d{txt}"
        pair = adds[board]
        require(isinstance(pair, tuple) and len(pair) == 2 and pair[0] == expected
                and isinstance(pair[1], str) and pair[1].splitlines() == ["Done"],
                "missing or inconsistent service add receipt")
        result[board] = [expected, "Done"]
    return result


def excerpt(command, reply, enabled):
    require(isinstance(reply, str), "missing command reply")
    lines = [line.strip() for line in reply.splitlines() if line.strip()]
    require(lines and not any(line.startswith(("Error", "open-br>", "ot ", "lab status", "lab srp status"))
                              for line in lines), "incomplete or echoed command")
    if command == "lab srp status":
        match = re.search(r" port=([1-9][0-9]{0,4}) ", lines[0])
        require(match, "missing unicast port")
        status(reply, int(match[1]), enabled=enabled, live=True)
        lines = lines[:1]
    else:
        require(lines[-1] == "Done" and lines.count("Done") == 1, "missing OT completion")
    return [command, *lines]


def recheck_lamp(exchange, server, peer, port):
    """Host removal affects every local service, so verify the whole client again."""
    lines = []
    for cmd in CLIENT:
        lines.extend(excerpt(cmd, exchange("waveshare", cmd), True))
    log = split_publishers.Excerpt("\n".join(lines))
    log.client(server, peer, "lamp", str(port))
    require(not log.lines, "extra registration records")


def collect(directory, servers, peers, root, exchange, adds, *, enabled=False, forwarding=None):
    """Return the verified unicast ports. Keep failed runs in their own directory."""
    require(type(enabled) is bool, "expected an explicit mDNS state")
    directory = Path(directory)
    endpoints = [*servers, *peers]
    require(len(servers) == len(peers) == 2 and all(isinstance(ip, IPv6Address)
            and address(str(ip)) == ip for ip in endpoints) and len(set(endpoints)) == 4,
            "expected four distinct endpoints")
    recorded = receipts(adds)
    if forwarding is None:
        forwarding = {}
    directory.mkdir(mode=0o700)
    for board in (*OBSERVERS, *GATEWAYS):
        path = directory / (board + ".log")
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
            group = group_off(exchange(board, GROUP_STATUS))
            rows = status_excerpt(exchange(board, "lab status")).splitlines()
            check_idle(board, group, rows[-len(PERMISSIONS):], forwarding)
            if board in recorded:
                print(*recorded[board], sep="\n", file=out)
            # Retain the standalone publisher format. Phase logs keep
            # the group and permission rows for independent replay.
            print("lab status", *rows[:-len(PERMISSIONS)], sep="\n", file=out)
            for command in (CLIENT if board in OBSERVERS else SERVER):
                print(*excerpt(command, exchange(board, command), enabled), sep="\n", file=out)
    try:
        with redirect_stdout(StringIO()):
            return split_publishers.verify(directory, list(servers), list(peers), Path(root))
    except SystemExit as error:
        raise ValueError("fleet verification failed") from error
