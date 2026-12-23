"""Synthetic classic pcap fixtures. No network, captures or dependencies needed."""
from io import BytesIO
from ipaddress import IPv6Address
from pathlib import Path
from struct import pack
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from mdns_pcap import packets


SRC = IPv6Address("fe80::123")
GROUP = IPv6Address("ff02::fb")
DNS = bytes.fromhex("000000000001000000000000") + b"\x04_ipp\x04_tcp\x05local\x00\x00\x0c\x00\x01"
ETH = bytes.fromhex("3333000000fb020000000001")
ARP = ETH + b"\x08\x06" + bytes(46)


def frame(payload=DNS, src=SRC, dst=GROUP, ports=(5353, 5353), hops=255, tags=(), ext=b""):
    header = ETH + b"".join(pack("!HH", tag, 42) for tag in tags) + b"\x86\xdd"
    size = 8 + len(payload)
    ip = pack("!IHBB", 6 << 28, len(ext) + size, 0 if ext else 17, hops) + src.packed + dst.packed
    udp = pack("!HHHH", *ports, size, 0)
    body = src.packed + dst.packed + pack("!I3xB", size, 17) + udp + payload
    total = 0
    for pos in range(0, len(body), 2):
        total += (body[pos] << 8) + (body[pos + 1] if pos + 1 < len(body) else 0)
        total = (total & 0xffff) + (total >> 16)
    return header + ip + ext + udp[:6] + pack("!H", 0xffff - total or 0xffff) + payload


def header(endian="<", nano=False, version=(2, 4), snaplen=65535, link=1):
    return pack(endian + "IHH4I", 0xa1b23c4d if nano else 0xa1b2c3d4, *version, 0, 0, snaplen, link)


def record(data, frac=0, sec=1700000000, endian="<", size=None, original=None):
    return pack(endian + "4I", sec, frac, len(data) if size is None else size,
                len(data) if original is None else original) + data


def read(raw):
    return list(packets(BytesIO(raw)))


class Capture(unittest.TestCase):
    def reject(self, *items):
        for index, data in enumerate(items):
            with self.subTest(case=index), self.assertRaises(ValueError):
                read(data)

    def test_formats(self):
        for endian in ("<", ">"):
            for nano in (True, False):
                frac = 999999999 if nano else 999999
                raw = header(endian, nano) + record(frame(), frac, endian=endian)
                stamp = 1700000000000000000 + frac * (1 if nano else 1000)
                self.assertEqual(read(raw), [(stamp, SRC, GROUP, DNS)])

    def test_ethernet_and_filtering(self):
        self.assertEqual(read(header()), [])
        unicast = IPv6Address("fe80::42")
        even = DNS + b"\0" if len(DNS) % 2 else DNS
        odd = even + b"\0"
        # A Router Alert hop-by-hop header preceding ICMPv6 multicast listener traffic.
        mld = frame()[:14] + pack("!IHBB", 6 << 28, 32, 0, 1) + SRC.packed + GROUP.packed
        mld += bytes.fromhex("3a000502000001008300000000000000") + GROUP.packed
        ignore = [ARP, ETH + b"\x08\x00" + bytes(46), mld, frame(ports=(5353, 42)),
                  frame(ports=(42, 5353), hops=1, src=IPv6Address("fd11::1"))]
        raw = header() + b"".join(record(item, 1) for item in ignore)
        raw += record(frame(odd, tags=(0x8100,)), 2)
        raw += record(frame(even, dst=unicast, tags=(0x88a8, 0x8100)), 2)
        stamp = 1700000000000002000
        self.assertEqual(read(raw), [(stamp, SRC, GROUP, odd), (stamp, SRC, unicast, even)])

    def test_multicast_announcement_and_goodbye_paths(self):
        service = b"\x05_demo\x04_udp\x05local\0"
        instance = b"\x04desk" + service
        for ttl in (60, 0):
            dns = (pack("!6H", 0, 0x8400, 0, 1, 0, 0) + service +
                   pack("!HHIH", 12, 1, ttl, len(instance)) + instance)
            for tags in ((), (0x8100,), (0x88a8, 0x8100)):
                with self.subTest(ttl=ttl, tags=tags):
                    raw = frame(dns, tags=tags)
                    self.assertEqual(read(header() + record(raw))[0][-1], dns)
                    for dst, src in ((bytes.fromhex("333300000001"), ETH[6:]),
                                     (ETH[6:], ETH[6:]), (ETH[:6], bytes(6)), (ETH[:6], ETH[:6])):
                        self.reject(header() + record(dst + src + raw[12:]))
        # A reserved VID must not pass via the packet iterator alone.
        tagged = frame(tags=(0x8100,))
        self.reject(header() + record(tagged[:14] + b"\x0f\xff" + tagged[16:]))

    def test_capture_errors(self):
        f = frame()
        self.reject(b"", header()[:-1], b"\x0a\x0d\x0d\x0a" + bytes(20), header(version=(2, 3)),
                    header(link=101), header(link=0x50000001), header(snaplen=13),
                    header(snaplen=len(f)-1) + record(f), header() + record(f)[:-1],
                    header() + record(f) + b"x", header() + record(f, original=len(f)+1),
                    header() + record(f, original=len(f)-1), header() + record(bytes(13)),
                    header() + record(f, 1000000), header(nano=True) + record(f, 1000000000),
                    header() + record(f, 5) + record(ARP, 4),
                    header(nano=True) + record(ARP, 5) + record(f, 4))

    def test_wire_errors(self):
        f = frame()
        bad = [ETH + b"\x81\x00", frame(tags=(0x8100,) * 3), f[:45],
               f[:14] + b"\x40" + f[15:], f[:-1], f + b"x",
               f[:20] + b"\x2c" + f[21:], frame(ext=b"\x11\x00" + bytes(6)),
               frame(ext=b"\x3a\xff" + bytes(6)), frame(hops=254),
               frame(src=IPv6Address("fd00::1")), frame(dst=IPv6Address("ff02::1")),
               frame(dst=IPv6Address("::")), f[:58] + b"\x00\x08" + f[60:],
               f[:60] + b"\0\0" + f[62:], f[:-1] + bytes([f[-1] ^ 1]),
               f[:37] + bytes([f[37] ^ 1]) + f[38:]]  # altered source, valid scope
        self.reject(*(header() + record(data) for data in bad))


if __name__ == "__main__":
    unittest.main()
