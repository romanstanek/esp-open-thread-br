#!/usr/bin/env python3
"""Check a saved OpenThread CLI transcript for the two-publisher discovery trial."""
import argparse
from collections import deque
from ipaddress import IPv6Address
import re
from pathlib import Path

from mdns_wire import require

DOMAIN = "default.service.arpa."
SERVICE = "_demo._udp." + DOMAIN
PUBLISHERS = {"desk": ("left", 12345, "31"), "lamp": ("right", 12346, "32")}


def address(value):
    ip = IPv6Address(value)
    require(not ip.scope_id and (ip.packed[0] & 0xe0 == 0x20 or ip.packed[0] & 0xfe == 0xfc),
            "expected unscoped ULA or global address")
    return ip


def verify(text, servers, peers, phase="both"):
    """Require a browse and explicit resolutions through each named endpoint."""
    require(len(servers) == len(peers) == 2 and len(set(servers + peers)) == 4,
            "need two distinct server and publisher addresses")
    hosts = dict(zip(PUBLISHERS, peers))
    owners = dict(zip(PUBLISHERS, servers))
    expected = {
        "both": (set(PUBLISHERS), set(PUBLISHERS)),
        "subtypes": (set(PUBLISHERS), set(PUBLISHERS)),
        "local": ({"desk"}, {"lamp"}),
        "withdrawn": ({"desk"}, {"desk"}),
    }[phase]
    names = {(server, SERVICE): labels for server, labels in zip(servers, expected)}
    if phase == "subtypes":
        for server in servers:
            names[server, "_both._sub." + SERVICE] = set(PUBLISHERS)
            names[server, "_desk._sub." + SERVICE] = {"desk"}
    pending = {(server, service, None) for server, service in names}
    pending.update((server, SERVICE, label) for server in servers for label in names[server, SERVICE])
    lines = deque(line.strip() for line in text.splitlines() if line.strip())

    def take():
        return lines.popleft() if lines else ""

    def expect(value):
        require(take() == value, f"expected {value}")

    def match(pattern):
        result = re.fullmatch(pattern, take())
        require(result, "missing or invalid service record")
        return result

    def records(server, label):
        host, port, txt = PUBLISHERS[label]
        srv = match(rf"Port:{port}, Priority:0, Weight:0, TTL:([1-9][0-9]*)")
        expect("Host:" + host + "." + DOMAIN)
        aaaa = match(r"HostAddress:(\S+) TTL:([1-9][0-9]*)")
        require(address(aaaa[1]) == hosts[label], "publisher AAAA mismatch")
        data = match(rf"TXT:\[v={txt}\] TTL:([1-9][0-9]*)")
        # The pinned DiscoveryProxy caps SRV, TXT and AAAA independently.
        # A local SRP result can carry the full granted TTL.
        limit = 0xffffffff if owners[label] == server else 10
        require(all(int(ttl) <= limit for ttl in (srv[1], data[1], aaaa[2])), "unexpected record TTL")
        return f"TTLs SRV={srv[1]} TXT={data[1]} AAAA={aaaa[2]}"

    results = []
    while lines:
        command = take()
        words = command.split()
        require(words[:2] == ["ot", "dns"] and len(words) in (6, 7)
                and words[-1] == "53", "unexpected DNS command")
        service = words[-3]
        server = address(words[-2])
        label = words[3] if len(words) == 7 else None
        require(words[2] == ("servicehost" if label else "browse") and (server, service, label) in pending,
                "duplicate or unexpected query")
        pending.remove((server, service, label))
        if label is None:
            expect("DNS browse response for " + service)
            wanted = names[server, service]
            require({take() for _ in wanted} == wanted, "wrong browse result")
            if len(wanted) == 1:
                sole = next(iter(wanted))
                # ResolveBySrp appends service details for a single local
                # PTR. A remote browse can finish before proxy resolution.
                if owners[sole] == server or (lines and lines[0].startswith("Port:")):
                    records(server, sole)
        else:
            expect(f"DNS service resolution response for {label} for service {SERVICE}")
            results.append(f"{server} {label} {records(server, label)}")
        expect("Done")
    require(not pending, "incomplete two-server transcript")
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("transcript", type=Path)
    parser.add_argument("--phase", choices=("both", "local", "withdrawn", "subtypes"), default="both")
    parser.add_argument("servers", nargs=2, metavar="SERVER")
    parser.add_argument("peers", nargs=2, metavar="PUBLISHER")
    args = parser.parse_args()
    try:
        for line in verify(args.transcript.read_text(), list(map(address, args.servers)),
                           list(map(address, args.peers)), args.phase):
            print(line)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(f"PASS  both Thread CLI query sets returned expected {args.phase} records")
