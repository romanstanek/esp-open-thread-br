#!/usr/bin/env python3
"""Check saved Thread-side DNS-SD responses for an isolated Mac publisher.

python3 tools/reverse_thread.py [--update] TRANSCRIPT TOKEN SERVER IPV6

Use one unprefixed OpenBR CLI transcript. For _obrbench._udp.default.service.arpa.
browse and resolve desk-TOKEN, then browse and resolve lamp-TOKEN, then
browse once after removal. Use explicit SERVER and port 53 for each command.
With --update, repeat the desk browse and resolution after changing just
TXT from v=1 to v=3, before the rename to lamp (v=2).
With --update-wire PCAP SOURCE, also check a receiver-side Ethernet
capture of the desk phase ending before rename. SOURCE is the publisher's
unscoped link-local IPv6 address.
The final named response must contain no instances and end in Done.
Proxy shutdown can also complete a pending browse with an empty response.
Verify continuous proxy operation and LAN withdrawal separately.
"""
import argparse
from collections import deque
from ipaddress import IPv6Address
from pathlib import Path
import re

from discovery_trial import GROUP, SECOND, check_link
from mdns_pcap import packets
from mdns_wire import AAAA, PTR, SRV, TXT, records, require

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


def verify_update(stream, source, token, ipv6):
    """Require a live desk registration before a later multicast TXT replacement."""
    source = IPv6Address(source)
    require(source.is_link_local and not source.scope_id, "invalid publisher source")
    require(re.fullmatch("[0-9a-f]{8}", token), "invalid trial token")
    service = (b"_obrbench", b"_udp", b"local")
    desk = (b"desk-" + token.encode(), *service)
    host = (b"obr-" + token.encode(), b"local")
    expected = {(service, PTR): desk, (desk, SRV): (12345, host),
                (host, AAAA): address(ipv6), (desk, TXT): (b"v=1",)}
    check_link(stream, [source])
    live = {}
    complete = previous_txt = updated = None
    for now, src, dst, payload in packets(stream):
        # Check before allowing a same-packet refresh to mask an expiry.
        if complete is not None:
            require(min(live.values()) > now, "registration expired during update")
        for owner, kind, ttl, value, flush in records(payload, with_flush=True):
            key = owner, kind
            if key not in expected:
                continue
            require(src == source and ttl, "conflict or withdrawal during desk update")
            if kind == TXT and value == (b"v=1",):
                previous_txt = now
            if kind == TXT and value == (b"v=3",) and updated is None:
                require(dst == GROUP and flush and complete is not None and now > complete
                        and now > previous_txt,
                        "missing cache flush or prior complete registration")
                updated = now
                expected[key] = value
            require(value == expected[key], "unexpected registration change")
            if dst == GROUP:
                live[key] = now + ttl * SECOND
        if complete is None and live.keys() == expected.keys() and min(live.values()) > now:
            complete = now
    require(updated is not None, "missing TXT replacement")


class PrivateParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid trial arguments. See --help.\n")


def main():
    parser = PrivateParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                           allow_abbrev=False)
    parser.add_argument("--update", action="store_true", help="require the intermediate desk TXT update")
    parser.add_argument("--update-wire", nargs=2, metavar=("PCAP", "SOURCE"),
                        help="also verify the desk advertisement and update with --update")
    parser.add_argument("transcript", type=Path)
    parser.add_argument("token")
    parser.add_argument("server")
    parser.add_argument("ipv6")
    args = parser.parse_args()
    if args.update_wire and not args.update:
        parser.error("--update-wire requires --update")
    try:
        results = verify(args.transcript.read_text(encoding="utf-8"), args.token, args.server, args.ipv6,
                         update=args.update)
        if args.update_wire:
            path, source = args.update_wire
            with Path(path).open("rb") as stream:
                verify_update(stream, source, args.token, args.ipv6)
    except (ValueError, OSError):
        parser.exit(2, "Invalid trial inputs or incomplete DNS evidence.\n")
    if args.update_wire:
        print("PASS  multicast desk TXT replacement with live PTR, SRV and AAAA")
    for index, values in enumerate(results, 1):
        print(f"Resolution {index} TTLs SRV={values['srv']} TXT={values['txt']} AAAA={values['aaaa']}")
    count = "three" if args.update else "two"
    print(f"PASS  {count} Thread resolutions and a successful empty final browse")


if __name__ == "__main__":
    main()
