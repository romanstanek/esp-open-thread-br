"""Offline Ethernet fixtures for macOS route expiry measurements."""
import contextlib
import io
import ipaddress
import runpy
import struct
from pathlib import Path

tool = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/route-expiry.py"))
prefix = ipaddress.IPv6Network("fd12:3456::/64")
a, b = "fe80::1", "fe80::2"
table = """Internet6:
Destination        Gateway            Flags               Netif Expire
default            fe80::3%en0        UGcg                  en0
fd12:3456::/64     fe80::1%en0        UGSc                  en0
fd12:3456::/64     fe80::2%en1        UGSc                  en1
fe80::%en0/64      link#4             UCI                   en0
"""
assert tool["gateways"](table, "en0", prefix) == [a]
assert tool["gateways"](table, "en1", prefix) == [b]
assert tool["gateways"](table, "en2", prefix) == []
for malformed in (table.replace("fe80::1%en0", "fe80::1%en1"),
                  table + "fd12:3456::/64     fe80::1%en0\n"):
    try:
        tool["gateways"](malformed, "en0", prefix)
    except ValueError:
        pass
    else:
        raise AssertionError("accepted ambiguous route evidence")


def packet(hop, lifetime, vlan=False, length=2):
    addresses = ipaddress.IPv6Address(hop).packed + ipaddress.IPv6Address("ff02::1").packed
    rio = struct.pack("!BBBBI", 24, length, 64, 0, lifetime) + prefix.network_address.packed[:8]
    ra = bytes([134]) + bytes(15) + rio
    words = addresses + struct.pack("!II", len(ra), 58) + ra
    total = sum(struct.unpack("!%dH" % (len(words) // 2), words))
    while total >> 16:
        total = (total & 65535) + (total >> 16)
    ra = ra[:2] + struct.pack("!H", 65535 - total) + ra[4:]
    tag = bytes.fromhex("81000001") if vlan else b""
    return bytes(12) + tag + bytes.fromhex("86dd6000000000203aff") + addresses + ra


def capture(records, fraction=0, minor=4, snaplen=65535):
    data = struct.pack("<IHHIIII", 0xa1b2c3d4, 2, minor, 0, 0, snaplen, 1)
    for sec, frame in records:
        data += struct.pack("<IIII", sec, fraction, len(frame), len(frame)) + frame
    return tool["frames"](io.BytesIO(data))


def trial(records, end=16, gone=12, switch=None, skip=()):
    samples = [dict(at=i, prefix=str(prefix), interface="en0",
                    gateways=[] if i >= gone else [b if switch and i >= switch else a])
               for i in range(end+1) if i not in skip]
    with contextlib.redirect_stdout(io.StringIO()):
        return tool["report"](samples, capture(records), 2)


normal = [(1, packet(a, 4)), (2, packet(a, 10, vlan=True))]
assert trial(normal) == 0
for options in (dict(minor=3), dict(snaplen=32)):
    try:
        list(capture(normal, **options))
    except ValueError:
        pass
    else:
        raise AssertionError("accepted incompatible pcap header")
try:
    list(capture(normal, fraction=1000000))
except ValueError as error:
    assert "timestamp fraction" in str(error)
else:
    raise AssertionError("accepted out-of-range microseconds")
# A refresh must not retroactively excuse stale samples before it arrived.
assert trial([(1, packet(a, 1)), (7, packet(a, 5))]) == 1
assert trial([(1, packet(a, 0)), (7, packet(a, 5))]) == 1
# A refresh at the same timestamp as the first otherwise-stale sample wins.
assert trial([(1, packet(a, 1)), (5, packet(a, 7))]) == 0
# A later refresh on a different gateway cannot cover stale use of a.
assert trial([(1, packet(a, 1)), (2, packet(b, 10)), (8, packet(a, 4))], switch=7) == 1
assert trial(normal, gone=16) == 1
assert trial(normal, gone=5) == 2
assert trial(normal, end=13) == 2
assert trial(normal + [(7, packet(a, 0))], gone=8) == 2
assert trial([(1, packet(a, 0xffffffff))]) == 2
dual = [(1, packet(a, 4)), (2, packet(b, 10))]
assert trial(dual, switch=5) == 0
assert trial(dual, switch=10) == 1
bad = bytearray(packet(a, 10))
bad[-1] ^= 1
for records, options in [([], {}), ([(2, bad)], {}), ([(2, packet(a, 10, length=0))], {}),
                         (normal, {"skip": (4, 5, 6)}), (normal, {"switch": 5})]:
    try:
        trial(records, **options)
    except ValueError:
        continue
    raise AssertionError("accepted unreliable expiry evidence")
print("PASS  route expiry, refresh, withdrawal, stale gateways, handoff and incomplete captures")


# Missing samples are different from positive observations of no route.
# Neither an unsupported handoff nor a brief outage is clean expiry evidence.
def replay(records, hops, end=16, tolerance=2):
    rows = [dict(at=i, prefix=str(prefix), interface="en0", gateways=hops(i))
            for i in range(end + 1)]
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        result = tool["report"](rows, capture(records), tolerance)
    return result, log.getvalue()


assert replay(normal, lambda i: [a] if i < 12 and i != 8 else [])[0] == 2
# The unseen longer-lived publisher cannot explain disappearance of a.
assert replay([(1, packet(a, 9)), (2, packet(b, 10))], lambda i: [a] if i < 12 else [])[0] == 2
# A future RA cannot establish eligibility at an earlier gateway switch.
assert replay([(1, packet(a, 7)), (8, packet(b, 4))],
              lambda i: [a] if i < 5 else [b] if i < 12 else [])[0] == 2
# Withdrawal followed by immediate refresh must remain distinguishable from expiry.
assert replay([(1, packet(a, 4)), (4, packet(a, 0)), (5, packet(a, 7))],
              lambda i: [a] if i < 12 else [])[0] == 2
# Report confirmed staleness even when a second, uncorrelated hop is present.
assert replay([(1, packet(a, 2))], lambda i: [a, b] if i < 12 else [])[0] == 1
print("PASS  continuous expiry evidence, causal handoffs and stale precedence")
