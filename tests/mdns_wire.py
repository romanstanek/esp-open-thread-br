"""Offline checks for the independent DNS-SD wire decoder."""
from ipaddress import IPv6Address
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from mdns_wire import AAAA, PTR, SRV, TXT, name, records


def header(answers=1, *, flags=0x8400, questions=0, authority=0, additional=0):
    return struct.pack("!6H", 0, flags, questions, answers, authority, additional)


def rr(owner, kind, value, *, cls=1, ttl=90):
    return owner + struct.pack("!HHIH", kind, cls, ttl, len(value)) + value


def pointer(offset):
    return struct.pack("!H", 0xc000 | offset)


class WireTests(unittest.TestCase):
    def test_compressed_response(self):
        service = (b"_demo", b"_udp", b"local")
        instance = (b"office",) + service
        host = (b"desk", b"local")
        address = IPv6Address("fd00::42")
        packet = header(questions=1, additional=3)
        packet += b"\x05_DEMO\x04_udp\x05LOCAL\0" + struct.pack("!HH", PTR, 1)
        instance_pos = len(packet) + 12
        packet += rr(pointer(12), PTR, b"\x06Office" + pointer(12))
        host_pos = len(packet) + 18
        packet += rr(pointer(instance_pos), SRV, struct.pack("!HHH", 0, 0, 631) + b"\x04Desk" + pointer(23))
        packet += rr(pointer(instance_pos), TXT, b"\x03A=1\0\x02ok", cls=0x8001)
        packet += rr(pointer(host_pos), AAAA, address.packed)
        self.assertEqual(name(packet, instance_pos), (instance, instance_pos + 9))
        self.assertEqual(list(records(packet)), [
            (service, PTR, 90, instance),
            (instance, SRV, 90, (631, host)),
            (instance, TXT, 90, (b"A=1", b"", b"ok")),
            (host, AAAA, 90, address),
        ])
        for end in range(len(packet)):
            with self.subTest(end=end), self.assertRaises(ValueError):
                next(records(packet[:end]), None)

    def test_evidence_filters(self):
        answer = rr(b"\0", TXT, b"\0", ttl=0)
        self.assertEqual(list(records(header(flags=0) + answer)), [])
        packet = header(0, authority=1, additional=2) + answer + rr(b"\0", TXT, b"\0", cls=3) + answer
        self.assertEqual(list(records(packet)), [((), TXT, 0, (b"",))])

    def test_reject_malformed(self):
        answer = rr(b"\0", TXT, b"\0")
        invalid = [
            header(flags=flags) + answer for flags in (0x8600, 0x8800, 0x8403)
        ] + [
            header() + answer + b"\0",
            header() + rr(b"\0", PTR, b"\0\0"),
            header() + rr(b"\0", SRV, bytes(6)),
            header() + rr(b"\0", TXT, b"\x02x"),
            header() + rr(b"\0", AAAA, bytes(15)),
            header() + rr(b"\0", AAAA, bytes(17)),
            header() + rr(b"\x03a\0b\0", PTR, pointer(14)),  # Interior zero is not a label.
            header() + rr(b"\0", PTR, pointer(13)),  # RR type field.
        ]
        for packet in invalid:
            with self.subTest(packet=packet), self.assertRaises(ValueError):
                list(records(packet))

    def test_name_limits(self):
        label = b"\x3f" + b"a" * 63
        maximum = label * 3 + b"\x3d" + b"x" * 61 + b"\0"
        self.assertEqual(name(maximum, 0)[1], 255)
        for encoded in (b"\xc0", pointer(0), pointer(12), pointer(14) + b"\0", b"\x40", b"\x80",
                        b"\x01x" + pointer(12), b"\x01z" + maximum):
            with self.subTest(encoded=encoded), self.assertRaises(ValueError):
                name(header() + encoded, 12)
        with self.assertRaises(ValueError):
            name(b"\0", -1)
        with self.assertRaises(ValueError):
            name(header() + b"\x03ab" + pointer(12) + b"\0", 15)


if __name__ == "__main__":
    unittest.main()
