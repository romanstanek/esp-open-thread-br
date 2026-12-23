#!/usr/bin/env python3
"""Match four saved registration excerpts to the paired split-discovery trial."""
import argparse
from collections import deque
from ipaddress import IPv6Address, IPv6Network
from pathlib import Path
import re
import subprocess

from btmf_fleet import verify_fleet
from fleet_endurance import build_directory
from mdns_wire import require
from pair_preflight import router_identity
from split_thread import address, DOMAIN, SERVICE, PUBLISHERS
from verify import parse_uart_status, parse_usb_status, read_flags


class Excerpt:
    def __init__(self, text):
        self.lines = deque(line.strip() for line in text.splitlines() if line.strip())

    def take(self):
        require(self.lines, "incomplete registration excerpt")
        return self.lines.popleft()

    def match(self, pattern):
        result = re.fullmatch(pattern, self.take())
        require(result, "unexpected registration record")
        return result

    def expect(self, *values):
        for value in values:
            require(self.take() == value, "missing or mismatched registration record")

    def status(self, board, digest, flags, gateway):
        self.expect("lab status", "app_elf_sha256=" + digest)
        parse = parse_usb_status if board == "p4" else parse_uart_status
        role, channel, _ = parse(self.take(), flags)
        require(role in ("router", "leader") and 11 <= channel <= 26, "router attachment required")
        rloc, partition = router_identity(self.take())
        routes = None
        if gateway:
            match = self.match(r"routes ready ethernet=(\S+/64) thread=(\S+/64)")
            routes = tuple(map(IPv6Network, match.groups()))
            require(routes[0] != routes[1], "overlapping routes")
        self.match(rf"lab enabled={int(gateway)} requests=\d+ replies=\d+ denied=\d+")
        return (role, channel, rloc, partition), routes

    def server(self, server, peer, label):
        host, port, txt = PUBLISHERS[label]
        self.expect("ot ipaddr mleid")
        require(address(self.take()) == server, "wrong server mesh-local address")
        self.expect("Done", "lab srp status")
        srp = self.match(r"srp state=running owned=1 port=([1-9]\d*) mode=unicast hosts=1 services=1")
        require(int(srp[1]) <= 65535, "invalid SRP port")
        self.expect("ot srp server service", f"{label}.{SERVICE}", "deleted: false",
                    "subtypes: (null)", f"port: {port}", "priority: 0", "weight: 0")
        for field in ("ttl", "lease", "key-lease"):
            self.match(rf"{field}: [1-9]\d*")
        for field in ("lease", "key-lease"):
            remaining = self.match(rf"remaining {field}: (\d+\.\d{{3}})")
            require(float(remaining[1]) > 0, "expired registration")
        self.expect(f"TXT: [v={txt}]", f"host: {host}.{DOMAIN}")
        require(address(self.match(r"addresses: \[(\S+)\]")[1]) == peer, "wrong server AAAA")
        self.expect("Done")
        return srp[1]

    def client(self, server, peer, label, srp_port):
        host, port, _ = PUBLISHERS[label]
        self.expect("ot ipaddr -v")
        found = 0
        while self.lines and self.lines[0] != "Done":
            row = self.match(r"(\S+) origin:(thread|slaac|dhcp6|manual) plen:(\d+) preferred:([01]) valid:([01])")
            if IPv6Address(row[1]) == peer:
                require(row.groups()[1:] == ("slaac", "64", "1", "1"), "expected preferred OMR SLAAC address")
                found += 1
        require(found == 1, "missing or duplicate publisher OMR")
        self.expect("Done", "ot srp client state", "Enabled", "Done", "ot srp client server")
        sock = self.match(r"\[(\S+)\]:([1-9]\d*)")
        require(address(sock[1]) == server and sock[2] == srp_port, "wrong selected SRP endpoint")
        self.expect("Done", "ot srp client host")
        row = self.match(rf'name:"{host}", state:Registered, addrs:\[(\S+)\]')
        require(address(row[1]) == peer, "wrong registered host address")
        self.expect("Done", "ot srp client service",
                    f'instance:"{label}", name:"_demo._udp", state:Registered, port:{port}, priority:0, weight:0',
                    "Done")


def verify(directory, servers, peers, root):
    require(len(servers) == len(peers) == 2 and len(set(servers + peers)) == 4,
            "need four distinct endpoints")
    identities = verify_fleet(root)
    routers, prefixes = [], []
    for gateway, publisher, label, server, peer in zip(("mp10", "p4"), ("s3", "waveshare"),
                                                        PUBLISHERS, servers, peers):
        for board in (gateway, publisher):
            log = Excerpt((directory / f"{board}.log").read_text())
            if board == publisher:
                _, port, txt = PUBLISHERS[label]
                log.expect(f"ot srp client service add {label} _demo._udp {port} 0 0 03763d{txt}", "Done")
            flags = read_flags(root / build_directory(board, btmf=True))
            router, routes = log.status(board, identities[board], flags, board == gateway)
            routers.append(router)
            if board == gateway:
                prefixes.append(routes)
                require(peer in routes[1] and all(server not in network for network in routes),
                        "wrong OMR or mesh-local network")
                srp_port = log.server(server, peer, label)
            else:
                log.client(server, peer, label, srp_port)
            require(not log.lines, "extra registration records")
    roles, channels, locators, partitions = zip(*routers)
    require(roles.count("leader") == 1 and len(set(channels)) == len(set(partitions)) == 1
            and len(set(locators)) == 4, "expected four distinct routers in one partition")
    require(prefixes[0] == prefixes[1] and int(servers[0]) >> 64 == int(servers[1]) >> 64,
            "inconsistent gateway prefixes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("servers", nargs=2, type=address, metavar="SERVER")
    parser.add_argument("peers", nargs=2, type=address, metavar="PUBLISHER")
    args = parser.parse_args()
    try:
        verify(args.directory, args.servers, args.peers, Path(__file__).resolve().parents[1])
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print("PASS  S3 desk on MP10 and Waveshare lamp on P4 registered on one Thread partition")
