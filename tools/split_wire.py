"""Check two routers' simultaneous LAN publications in a classic Ethernet pcap.

python3 tools/split_wire.py lan.pcap _demo._udp \
    --router fe80::1 desk left 12345 v=1 fd31:42:1::1 \
    --router fe80::2 lamp right 12346 v=2 fd31:42:1::2

Each router supplies its link-local source, instance label, host label (omit
.local), port, one literal TXT string and IPv6 address. Use a steady capture
with distinct instances and hosts. Only multicast responses count. Both sets
of records must still be live at the last mDNS packet. This checks LAN
evidence only and cannot establish Thread browse results or SRP ownership.
"""
import argparse
from ipaddress import IPv6Address
from pathlib import Path
import re

from mdns_pcap import packets
from mdns_wire import AAAA, PTR, SRV, TXT, records, require

GROUP = IPv6Address("ff02::fb")


def label(value):
    data = value.encode()
    require(1 <= len(data) <= 63 and value.isprintable(), "invalid label")
    return data.lower()


def verify(stream, service, routers):
    """Check the two --router argument groups and return the publication count."""
    require(re.fullmatch(r"_[a-zA-Z0-9-]{1,15}\._(?:tcp|udp)", service), "invalid service type")
    shared = tuple(label(part) for part in service.split(".")) + (b"local",)
    expected = {}
    sources = set()
    for source, instance, host, port, txt, address in routers:
        src, addr = IPv6Address(source), IPv6Address(address)
        require(src.is_link_local and src.scope_id is None and src not in sources, "invalid router source")
        require(addr.scope_id is None and (addr.packed[0] & 0xfe == 0xfc or addr.packed[0] & 0xe0 == 0x20),
                "expected ULA or global address")
        sources.add(src)
        name = (label(instance),) + shared
        target = (label(host), b"local")
        require("." not in host and name not in expected and target not in expected, "ambiguous names")
        require(re.fullmatch(r"[1-9][0-9]{0,4}", port) and int(port) <= 65535, "invalid port")
        require(1 <= len(txt.encode()) <= 255, "invalid TXT")
        expected[name] = (src, {PTR: name, SRV: (int(port), target), TXT: (txt.encode(),)})
        expected[target] = (src, {AAAA: addr})
    require(len(sources) == 2, "need two routers")

    expires = {}
    now = 0
    for now, src, dst, packet in packets(stream):
        if dst != GROUP:
            continue
        for owner, kind, ttl, value in records(packet):
            if kind == PTR and owner != shared:
                continue
            key = value if kind == PTR else owner
            if key not in expected:
                continue
            router, wanted = expected[key]
            if kind not in wanted:
                continue
            require(src == router and value == wanted[kind], "conflicting LAN publication")
            expires[key, kind] = now + ttl * 1_000_000_000
    require(all(expires.get((key, kind), 0) > now for key, (_, wanted) in expected.items() for kind in wanted),
            "missing or expired LAN publication")
    return len(sources)


def main():
    parser = argparse.ArgumentParser(description="Verify two LAN mDNS publications in a saved Ethernet pcap.")
    parser.add_argument("capture", type=Path)
    parser.add_argument("service")
    parser.add_argument("--router", action="append", nargs=6, required=True,
                        metavar=("SRC", "INSTANCE", "HOST", "PORT", "TXT", "AAAA"))
    args = parser.parse_args()
    try:
        with args.capture.open("rb") as stream:
            verify(stream, args.service, args.router)
    except (OSError, ValueError):
        parser.error("check LAN capture and two router specifications")
    print("PASS  two simultaneous LAN mDNS publications")


if __name__ == "__main__":
    main()
