"""Decode DNS-SD records in complete mDNS responses without a DNS library."""
from ipaddress import IPv6Address
import struct

PTR, TXT, KEY, AAAA, SRV, NSEC = 12, 16, 25, 28, 33, 47


def require(ok, reason="invalid DNS message"):
    if not ok:
        raise ValueError(reason)


def name(packet, pos, *, offsets=None):
    """Return the case-insensitive label tuple and the end of its wire encoding."""
    labels = []
    end = None
    limit = pos
    stop = len(packet)
    jumps = 0
    length = 1
    while True:
        require(0 <= pos < stop)
        if offsets is not None and end is None:
            offsets.add(pos)
        size = packet[pos]
        if size & 0xc0 == 0xc0:
            require(pos + 2 <= stop)
            target = (size & 0x3f) << 8 | packet[pos + 1]
            # Each pointer must refer to a prior occurrence, never to itself.
            jumps += 1
            require(12 <= target < limit and jumps <= 128)
            if offsets is not None:
                require(target in offsets, "compression pointer is not a label boundary")
            if end is None:
                end = pos + 2
            stop = limit  # A prior suffix cannot overlap the referring name.
            limit = pos = target
            continue
        pos += 1
        if not size:
            return tuple(labels), end if end is not None else pos
        length += size + 1
        require(size <= 63 and length <= 255 and pos + size <= stop)
        labels.append(packet[pos:pos + size].lower())
        pos += size


def decode(packet, kind, pos, end, offsets):
    if kind in (PTR, SRV):
        if kind == SRV:
            require(pos + 6 < end)
            port = struct.unpack_from("!H", packet, pos + 4)[0]
            pos += 6
        target, after = name(packet, pos, offsets=offsets)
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


def records(packet, *, with_flush=False):
    """Yield validated (owner, type, ttl, value), optionally appending the cache-flush flag."""
    require(12 <= len(packet) <= 65535)
    _, flags, questions, answers, authority, additional = struct.unpack_from("!6H", packet)
    if not flags & 0x8000:
        return  # Probes and known answers in queries cannot prove publication.
    require(not flags & 0x7a0f)  # Reject nonstandard opcodes, TC and error responses.
    offsets = set()
    result = []
    pos = 12
    for _ in range(questions):
        _, pos = name(packet, pos, offsets=offsets)
        pos += 4
        require(pos <= len(packet))
    for section, count in enumerate((answers, authority, additional)):
        for _ in range(count):
            owner, pos = name(packet, pos, offsets=offsets)
            require(pos + 10 <= len(packet))
            kind, cls, ttl, size = struct.unpack_from("!HHIH", packet, pos)
            pos += 10
            end = pos + size
            require(end <= len(packet))
            if cls & 0x7fff == 1:
                value = decode(packet, kind, pos, end, offsets)
                if section != 1:
                    record = (owner, kind, ttl, value)
                    result.append(record + (bool(cls & 0x8000),) if with_flush else record)
            pos = end
    require(pos == len(packet))
    yield from result
