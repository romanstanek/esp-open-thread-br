"""Decode one echo-free 'ot srp server service' reply in the studio trial."""
from collections import deque
from ipaddress import IPv6Address
import re
from typing import Literal

from mdns_wire import require
from split_thread import address, SERVICE


def remaining_ms(line, field, grant):
    match = re.fullmatch(rf"    remaining {field}: (0|[1-9][0-9]{{0,2}})\.([0-9]{{3}})", line)
    require(match, "invalid remaining lease")
    value = int(match[1]) * 1000 + int(match[2])
    require(0 < value <= grant * 1000, "expired or inconsistent lease")
    return value


def service_leases(reply: str, peer: IPv6Address):
    """Require one studio record and at most one retired bench name."""
    require(isinstance(reply, str) and isinstance(peer, IPv6Address), "invalid service sample")
    address(peer)  # Validate the supplied peer even when only a retained key is visible.
    lines = deque(reply.replace("\r\n", "\n").removesuffix("\n").split("\n"))
    require(lines.pop() == "Done", "incomplete server service reply")

    def take():
        require(lines, "incomplete service record")
        return lines.popleft()

    def expect(*fields):
        for field in fields:
            require(take() == "    " + field, "unexpected service field")

    studio = "studio." + SERVICE
    records = {}
    while lines:
        name = take()
        require(name in (studio, "bench." + SERVICE) and name not in records,
                "unexpected or repeated service")
        deleted = take()
        if deleted == "    deleted: true":
            expect("key-lease: 900")
            records[name] = "deleted", remaining_ms(take(), "key-lease", 900), None
            continue
        require(name == studio and deleted == "    deleted: false", "unexpected live service")
        expect("subtypes: (null)", "port: 12347", "priority: 0", "weight: 0")
        # The client defaults to the lease but may request a shorter TTL.
        ttl = re.fullmatch(r"    ttl: ([1-9][0-9]{1,2})", take())
        require(ttl and 30 <= int(ttl[1]) <= 180, "invalid granted TTL")
        expect("lease: 180", "key-lease: 900")
        lease = remaining_ms(take(), "lease", 180)
        key = remaining_ms(take(), "key-lease", 900)
        # LeaseTracker obtains both remaining durations using one timestamp.
        require(180_000 - lease == 900_000 - key, "inconsistent lease ages")
        expect("TXT: [v=33]", "host: lab-node.default.service.arpa.")
        match = re.fullmatch(r"    addresses: \[([0-9a-fA-F:]+)\]", take())
        require(match and IPv6Address(match[1]) == peer, "wrong studio peer")
        records[name] = lease, key, int(ttl[1])
    require(studio in records, "missing studio registration")
    return records[studio]


def parse_service(reply: str, peer: IPv6Address) -> int | Literal["deleted"]:
    return service_leases(reply, peer)[0]
