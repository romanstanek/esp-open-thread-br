"""Check staged native mDNS responses independently of OpenThread's DNS parser."""
from ipaddress import IPv6Address, IPv6Network
from pathlib import Path
import re
import struct
import sys


SERVICE = (b"_demo", b"_udp", b"local")
HOST = (b"awesomehost", b"local")
OFFICE = (b"office",) + SERVICE
STUDIO = (b"studio",) + SERVICE
STAGES = ("replay", "browse", "renamed", "restart", "expiry")
PTR, TXT, KEY, AAAA, SRV, NSEC = 12, 16, 25, 28, 33, 47
UNICAST = (IPv6Network("fc00::/7"), IPv6Network("2000::/3"))
GOODBYE = {"renamed": OFFICE, "expiry": STUDIO}


def require(ok, reason="invalid DNS message"):
    if not ok:
        raise ValueError(reason)


def name(packet, pos):
    """Return the case-insensitive label tuple and the end of its wire encoding."""
    labels = []
    end = None
    limit = pos
    length = 1
    while True:
        require(pos < len(packet))
        size = packet[pos]
        if size & 0xc0 == 0xc0:
            require(pos + 2 <= len(packet))
            target = (size & 0x3f) << 8 | packet[pos + 1]
            # Each pointer must refer to a prior occurrence, never to itself.
            require(12 <= target < limit)
            if end is None:
                end = pos + 2
            limit = pos = target
            continue
        pos += 1
        if not size:
            return tuple(labels), end if end is not None else pos
        length += size + 1
        require(size <= 63 and length <= 255 and pos + size <= len(packet))
        labels.append(packet[pos:pos + size].lower())
        pos += size


def decode(packet, kind, pos, end):
    if kind in (PTR, SRV):
        if kind == SRV:
            require(pos + 6 < end)
            port = struct.unpack_from("!H", packet, pos + 4)[0]
            pos += 6
        target, after = name(packet, pos)
        require(after == end)
        return target if kind == PTR else (port, target)
    if kind == TXT:
        strings = []
        while pos < end:
            size = packet[pos]
            pos += 1
            require(pos + size <= end)
            strings.append(packet[pos:pos + size])
            pos += size
        return tuple(strings)
    if kind == AAAA:
        require(end - pos == 16)
        return IPv6Address(packet[pos:end])


def records(packet):
    require(12 <= len(packet) <= 65535)
    _, flags, questions, answers, authority, additional = struct.unpack_from("!6H", packet)
    if not flags & 0x8000:
        return  # Probes and known answers in queries cannot prove publication.
    require(not flags & 0x780f)
    pos = 12
    for _ in range(questions):
        _, pos = name(packet, pos)
        pos += 4
        require(pos <= len(packet))
    for section, count in enumerate((answers, authority, additional)):
        for _ in range(count):
            owner, pos = name(packet, pos)
            require(pos + 10 <= len(packet))
            kind, cls, ttl, size = struct.unpack_from("!HHIH", packet, pos)
            pos += 10
            end = pos + size
            require(end <= len(packet))
            if section != 1 and cls & 0x7fff == 1:
                yield owner, kind, ttl, decode(packet, kind, pos, end)
            pos = end
    require(pos == len(packet))


def verify(lines):
    evidence = {stage: set() for stage in STAGES}
    registered = set()
    complete = False
    for number, line in enumerate(lines, 1):
        if line.strip() == "PASS  native mDNS with the routing manager running":
            complete = True
        if line.startswith("OMR "):
            require(re.fullmatch(r"OMR [0-9a-f]{32}", line.strip()), "invalid OMR address")
            address = IPv6Address(bytes.fromhex(line[4:]))
            require(any(address in prefix for prefix in UNICAST), "non-routable OMR address")
            registered.add(address)
            continue
        if not line.startswith("WIRE "):
            continue
        match = re.fullmatch(r"WIRE (\w+) ((?:[0-9a-fA-F]{2})+)", line.rstrip("\r\n"))
        require(match and match[1] in (*evidence, "expired"), f"invalid WIRE line {number}")
        stage = match[1]
        instance, port = (OFFICE, 777) if stage in ("replay", "browse") else (STUDIO, 888)
        seen = evidence.get(stage, set())
        for owner, kind, ttl, value in records(bytes.fromhex(match[2])):
            if ttl == 0:
                if owner == SERVICE and kind == PTR and value == GOODBYE.get(stage):
                    seen.add("goodbye")
                continue
            if stage == "expired":
                require(not (owner == SERVICE and kind == PTR or
                             owner in (STUDIO, OFFICE) and kind in (TXT, SRV)),
                        "browse returned an expired service")
            if stage in ("restart", "expiry", "expired"):
                # The retained SRP key lease may outlive the removed service.
                require((owner != OFFICE or kind in (KEY, NSEC)) and not (kind == PTR and value == OFFICE),
                        "restart advertised stale office instance")
            if owner == SERVICE and kind == PTR and value == instance:
                seen.add("PTR")
            if owner == instance and kind == SRV and value == (port, HOST):
                seen.add("SRV")
            if owner == instance and kind == TXT and b"ABCD=a0" in value:
                seen.add("TXT")
            if owner == HOST and kind == AAAA:
                require(value in registered, "AAAA does not match a registered OMR address")
                seen.add("AAAA")

    require(complete, "incomplete native mDNS run")
    for stage, seen in evidence.items():
        needed = {"PTR", "SRV", "TXT", "AAAA"}
        if stage == "renamed":
            needed.add("goodbye")
        elif stage == "expiry":
            needed = {"goodbye"}
        missing = needed - seen
        require(not missing, f"{stage} missing {', '.join(sorted(missing))}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: native_mdns.py LOG")
    try:
        with Path(sys.argv[1]).open(encoding="ascii", errors="replace") as stream:
            verify(stream)
    except OSError:
        sys.exit("FAIL  could not read native mDNS log")
    except ValueError as error:
        sys.exit(f"FAIL  native mDNS: {error}")
    print("PASS  native mDNS replay, browse, rename, restart and expiry")
