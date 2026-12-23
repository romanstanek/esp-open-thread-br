#!/usr/bin/env python3
"""Check one independent Thread client's controller lookup during a cold trial.

python3 tools/matter_dns.py TRANSCRIPT EXPECTED_JSON

The private JSON object specifies instance, server, mac (colon notation),
ipv6 and port. Save just the unprefixed command and response:

ot dns servicehost INSTANCE _matter._tcp.default.service.arpa. SERVER 53

An empty CLI TXT list does not prove the raw TXT bytes. This check cannot
establish that a sleepy device resolved the service or sent a Check-In.
"""
from argparse import RawDescriptionHelpFormatter
from ipaddress import IPv6Address
import json
from pathlib import Path
import re

from matter_ports import _mac
from reverse_thread import DOMAIN, PrivateParser, address


SERVICE = "_matter._tcp." + DOMAIN
# The pinned OpenThread DiscoveryProxy caps forwarded record TTLs at 10 s.
TTL = r"([1-9]|10)"


def require(condition):
    if not condition:
        raise ValueError("invalid controller resolution evidence")


def verify(text, instance, server, mac, ipv6, port):
    """Return the observed SRV, AAAA and TXT lifetimes in seconds."""
    require(isinstance(instance, str) and re.fullmatch("[0-9A-F]{16}-[0-9A-F]{16}", instance))
    require(type(port) is int and 1024 <= port <= 65535 and port not in (5353, 5540))
    require(all(isinstance(item, (str, IPv6Address)) for item in (server, ipv6)))
    server, controller = address(server), address(ipv6)
    require(server != controller)
    host = _mac(mac).hex() + "." + DOMAIN

    require(isinstance(text, str) and text.isascii())
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    require(len(lines) == 7)
    words = lines[0].split()
    require(len(words) == 7 and words[:5] == ["ot", "dns", "servicehost", instance, SERVICE])
    require(address(words[5]) == server and words[6] == "53")
    require(lines[1] == f"DNS service resolution response for {instance} for service {SERVICE}")
    srv = re.fullmatch(f"Port:{port}, Priority:0, Weight:0, TTL:" + TTL, lines[2])
    require(lines[3].startswith("Host:") and lines[3][5:].lower() == host)
    aaaa = re.fullmatch(r"HostAddress:(\S+) TTL:" + TTL, lines[4])
    # cli_utils.cpp encloses the entries in brackets. The TXT iterator
    # skips the publisher's single zero-length character string.
    txt = re.fullmatch(r"TXT:\[\] TTL:" + TTL, lines[5])
    require(srv and aaaa and txt and address(aaaa[1]) == controller and lines[6] == "Done")
    return dict(srv=int(srv[1]), aaaa=int(aaaa[2]), txt=int(txt[1]))


def expected(pairs):
    fields = dict(pairs)
    require(len(fields) == len(pairs) and fields.keys() == {"instance", "server", "mac", "ipv6", "port"})
    return fields


def main():
    parser = PrivateParser(description=__doc__, formatter_class=RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("transcript", type=Path)
    parser.add_argument("expected_json", type=Path)
    args = parser.parse_args()
    try:
        fields = json.loads(args.expected_json.read_text(encoding="utf-8"), object_pairs_hook=expected)
        require(isinstance(fields, dict))
        verify(args.transcript.read_text(encoding="utf-8"), **fields)
    except (ValueError, OSError, RecursionError):
        parser.exit(2, "Cannot verify controller resolution evidence.\n")
    print("PASS  Thread client resolved the expected Matter controller")


if __name__ == "__main__":
    main()
