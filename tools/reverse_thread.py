#!/usr/bin/env python3
"""Check saved Thread-side DNS-SD responses for an isolated Mac publisher.

python3 tools/reverse_thread.py [--update] TRANSCRIPT TOKEN SERVER IPV6

Use one unprefixed OpenBR CLI transcript. For _obrbench._udp.default.service.arpa.
browse and resolve desk-TOKEN, then browse and resolve lamp-TOKEN, then
browse once after removal. Use explicit SERVER and port 53 for each command.
With --update, repeat the desk browse and resolution after changing just
TXT from v=1 to v=3, before the rename to lamp (v=2).
The final named response must contain no instances and end in Done.
Proxy shutdown can also complete a pending browse with an empty response.
Verify continuous proxy operation and LAN withdrawal separately.
"""
import argparse
from collections import deque
from ipaddress import IPv6Address
from pathlib import Path
import re

from mdns_wire import require

DOMAIN = "default.service.arpa."
SERVICE = "_obrbench._udp." + DOMAIN
TTL = r"([1-9][0-9]{0,9})"


def address(value):
    try:
        ip = IPv6Address(value)
    except ValueError:
        raise ValueError("invalid trial address") from None
    require(ip.scope_id is None and ip.packed[0] == 0xfd and any(ip.packed[8:]),
            "expected an unscoped fd00::/8 host")
    return ip


def verify(text, token, server, ipv6, *, update=False):
    """Return the explicit resolution TTL sets in trial order."""
    require(isinstance(token, str) and re.fullmatch("[0-9a-f]{8}", token), "invalid trial token")
    server, publisher = address(server), address(ipv6)
    require(server != publisher, "server and publisher must differ")
    lines = deque(line.strip() for line in text.splitlines() if line.strip())

    def take():
        require(lines, "incomplete transcript")
        return lines.popleft()

    def expect(expected):
        require(take() == expected, "unexpected DNS response")

    def query(*args):
        words = take().split()
        require(words[:-2] == ["ot", "dns", *args, SERVICE] and words[-1] == "53" and
                address(words[-2]) == server, "unexpected DNS command or server")

    def browse():
        query("browse")
        expect("DNS browse response for " + SERVICE)

    def record(prefix):
        match = re.fullmatch(re.escape(prefix) + TTL, take())
        require(match and int(match[1]) <= 0xffffffff, "invalid DNS record or TTL")
        return int(match[1])

    def details(port, version):
        srv = record(f"Port:{port}, Priority:0, Weight:0, TTL:")
        expect(f"Host:obr-{token}.{DOMAIN}")
        host = re.fullmatch(r"HostAddress:(\S+) TTL:" + TTL, take())
        require(host and address(host[1]) == publisher and int(host[2]) <= 0xffffffff,
                "invalid publisher address or TTL")
        # OpenThread prints the TXT value bytes in hexadecimal.
        txt = record(f"TXT:[v=3{version}] TTL:")
        return dict(srv=srv, txt=txt, aaaa=int(host[2]))

    results = []
    stages = [("desk", 12345, 1), ("lamp", 12346, 2)]
    if update:
        stages.insert(1, ("desk", 12345, 3))
    for stem, port, version in stages:
        label = f"{stem}-{token}"
        browse()
        expect(label)
        # Browse may include the complete service info as additional records.
        if lines and lines[0].startswith("Port:"):
            details(port, version)
        expect("Done")
        query("servicehost", label)
        expect(f"DNS service resolution response for {label} for service {SERVICE}")
        results.append(details(port, version))
        expect("Done")

    # HandleDnsBrowseResponse prints its header even on a DNS client error.
    browse()
    expect("Done")
    require(not lines, "unexpected extra transcript records")
    return results


class PrivateParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid trial arguments. See --help.\n")


def main():
    parser = PrivateParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                           allow_abbrev=False)
    parser.add_argument("--update", action="store_true", help="require the intermediate desk TXT update")
    parser.add_argument("transcript", type=Path)
    parser.add_argument("token")
    parser.add_argument("server")
    parser.add_argument("ipv6")
    args = parser.parse_args()
    try:
        results = verify(args.transcript.read_text(encoding="utf-8"), args.token, args.server, args.ipv6,
                         update=args.update)
    except (ValueError, OSError):
        parser.exit(2, "Invalid trial inputs or incomplete Thread DNS evidence.\n")
    for index, values in enumerate(results, 1):
        print(f"Resolution {index} TTLs SRV={values['srv']} TXT={values['txt']} AAAA={values['aaaa']}")
    count = "three" if args.update else "two"
    print(f"PASS  {count} Thread resolutions and a successful empty final browse")


if __name__ == "__main__":
    main()
