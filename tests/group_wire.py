"""Offline trial multicast pcap tests using synthetic Ethernet frames."""
from io import BytesIO
from ipaddress import IPv6Address
from pathlib import Path
import sys
import unittest

from test_mdns_pcap import ARP, frame, header, record

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from group_wire import verify_wire


SRC = IPv6Address("fd00::1")
DST = IPv6Address("ff35:40:fd00:1234::1234:abcd")
FIRST = (SRC, DST, 45000, 5540, 8, b"OBR1-one")
SECOND = (SRC, DST, 45000, 5540, 8, b"OBR1-02")


def packet(item=FIRST, **kwargs):
    src, dst, sport, dport, hops, payload = item
    raw = frame(payload, src, dst, (sport, dport), hops, **kwargs)
    return b"\x33\x33" + dst.packed[-4:] + raw[6:]


def capture(*frames):
    return BytesIO(header() + b"".join(record(data, sec=10 + i * 2) for i, data in enumerate(frames)))


class GroupWire(unittest.TestCase):
    def test_ordered_with_background(self):
        self.assertEqual(verify_wire(capture(ARP, frame()), []), 0)
        for tags in ((), (0x8100,), (0x88a8, 0x8100)):
            stream = capture(ARP, packet(tags=tags), frame(), packet(SECOND, tags=tags), ARP)
            self.assertEqual(verify_wire(stream, [FIRST, SECOND]), 2)

    def test_one_sender_and_vlan(self):
        a, b = packet(), packet(SECOND)
        tagged = packet(SECOND, tags=(0x8100,))
        for mac in (bytes(6), bytes.fromhex("020000000002"), bytes.fromhex("333300000001")):
            with self.assertRaises(ValueError):
                verify_wire(capture(a, b[:6] + mac + b[12:]), [FIRST, SECOND])
        with self.assertRaises(ValueError):
            verify_wire(capture(a, tagged), [FIRST, SECOND])
        with self.assertRaises(ValueError):
            verify_wire(capture(packet(tags=(0x8100,)), tagged[:14] + b"\x00\x2b" + tagged[16:]),
                        [FIRST, SECOND])

    def test_marker_spacing(self):
        def replay(microseconds):
            seconds, fraction = divmod(microseconds, 1_000_000)
            stream = BytesIO(header() + record(packet(), sec=10)
                             + record(packet(SECOND), fraction, sec=10 + seconds))
            return verify_wire(stream, [FIRST, SECOND])

        for gap in (0, 2, 1_899_999):
            with self.subTest(gap=gap), self.assertRaisesRegex(ValueError, "spacing"):
                replay(gap)
        self.assertEqual(replay(1_900_000), 2)
        self.assertEqual(replay(2_500_000), 2)

    def test_exact_sequence(self):
        a, b = packet(), packet(SECOND)
        for frames in ((), (a,), (b, a), (a, a, b), (a, b, b), (a, b, ARP + b"OBR1-")):
            with self.assertRaises(ValueError):
                verify_wire(capture(*frames), [FIRST, SECOND])
        with self.assertRaises(ValueError):
            verify_wire(capture(a), [])
        with self.assertRaises(ValueError):
            verify_wire(capture(a, a), [FIRST, FIRST])
        with self.assertRaises(ValueError):
            verify_wire(BytesIO(capture(a).getvalue() + b"x"), [FIRST])

    def test_every_field_matters(self):
        changes = (IPv6Address("fd00::2"), IPv6Address("ff35:40:fd01::1234:abcd"),
                   45001, 5541, 7, b"OBR1-private-marker")
        for i, value in enumerate(changes):
            altered = FIRST[:i] + (value,) + FIRST[i+1:]
            with self.subTest(field=i), self.assertRaises(ValueError) as error:
                verify_wire(capture(packet(altered)), [FIRST])
            self.assertNotIn("private-marker", str(error.exception))

    def test_wire_errors(self):
        a = packet()
        invalid = [
            a[:5] + b"\x00" + a[6:], a[:12] + b"\x08\x00" + a[14:],
            a[:14] + b"\x40" + a[15:], a[:18] + b"\0\0" + a[20:],
            a[:20] + b"\x2c" + a[21:], a[:58] + b"\0\x08" + a[60:],
            a[:60] + b"\0\0" + a[62:], a[:60] + bytes([a[60] ^ 1]) + a[61:],
            a + b"\0", a[:14] + b"OBR1-", packet(tags=(0x8100,) * 3),
            packet(ext=b"\x11\0" + bytes(6)),
        ]
        for index, bad in enumerate(invalid):
            with self.subTest(case=index), self.assertRaises(ValueError):
                verify_wire(capture(bad), [FIRST])
        unicast = (SRC, IPv6Address("fd00::1234:abcd"), *FIRST[2:])
        with self.assertRaises(ValueError):
            verify_wire(capture(packet(unicast)), [unicast])


if __name__ == "__main__":
    unittest.main()
