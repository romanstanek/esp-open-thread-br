"""Synthetic shared-OMR capture with A's Ethernet cable pulled and restored."""
from io import BytesIO
from ipaddress import IPv6Address, IPv6Network
from pathlib import Path
from runpy import run_path
import unittest

from route_expiry_packets import eth_frame, icmpv6_checksum, ipv6_packet, pio_option, rio_option, sllao_option

fixture = run_path(str(Path(__file__).with_name("power_routes.py")))
PEER, A, B, MACS, BASE, S, MS, pcap, RA, RB, OMR, advertisement = (
    fixture[k] for k in ("PEER", "A", "B", "MACS", "BASE", "S", "MS", "pcap",
                         "RA", "RB", "OMR", "advertisement"))
from cable_routes import verify_routes

HOST = fixture["HOST"]
echo = run_path(str(Path(__file__).with_name("leader_trial.py")))["echo"]
DOWN = BASE
UP = BASE + 10 * S
FIRST = UP + S


def capture():
    return {
        "start": (DOWN - S // 2, echo(0, gateway=A)),
        "end": (FIRST + S, echo(1, True, gateway=B)),
        "A": (DOWN - 2 * S, advertisement(A)),
        "B": (DOWN - S, advertisement(B, 20)),
        "B2": (DOWN + 5 * S, advertisement(B, 20)),
        "A2": (FIRST, advertisement(A)),
    }


def check(rows, *, macs=MACS, routers=(RA, RB), down=DOWN, up=UP):
    return verify_routes(BytesIO(pcap(rows)), HOST, PEER, macs, routers, down, up)[1:]


def neighbor(flags, target=RA, mac=A):
    dst = IPv6Address("ff02::1")
    body = bytearray([136, 0, 0, 0, flags, 0, 0, 0]) + target.packed + bytes([2, 1]) + mac
    body[2:4] = icmpv6_checksum(target.packed, dst.packed, body).to_bytes(2, "big")
    return eth_frame(ipv6_packet(target, dst, 58, body), src_mac=mac)


class CableRoutes(unittest.TestCase):
    def test_live_pair_and_fresh_return(self):
        first, report = check(capture())
        self.assertEqual(first, FIRST)
        self.assertEqual(report, dict(
            pulled=dict(advertisements=1, remaining_at_down_ns=1798 * S),
            survivor=dict(advertisements=2, remaining_at_down_ns=19 * S,
                          remaining_at_last_reply_ns=13 * S),
            restored=dict(advertisements=1, remaining_at_last_reply_ns=1799 * S),
            neighbor_advertisements=dict(pulled=0, survivor=0)))
        rows = capture()
        rows["na"] = UP + MS, neighbor(0xa0)
        first, report = check(rows)
        self.assertEqual(first, FIRST)
        self.assertEqual(report["neighbor_advertisements"], dict(pulled=1, survivor=0))
        text = str(report)
        for private in (str(PEER), str(RA), str(RB), *MACS, str(DOWN), str(FIRST)):
            self.assertNotIn(private, text)

    def test_live_at_down_and_survivor_continuity(self):
        for key in ("A", "B"):
            rows = capture()
            rows.pop(key)
            with self.subTest(missing=key), self.assertRaises(ValueError):
                check(rows)
        rows = capture()
        rows["A"] = DOWN - 8 * S, advertisement(A, 8)
        with self.assertRaises(ValueError):
            check(rows)
        rows = capture()
        rows["A"] = DOWN - 8 * S + 1, advertisement(A, 8)
        self.assertEqual(check(rows)[1]["pulled"]["remaining_at_down_ns"], 1)
        rows = capture()
        rows.pop("B2")
        rows["B"] = FIRST - 19 * S, advertisement(B, 20)
        with self.assertRaises(ValueError):
            check(rows)
        rows["B"] = FIRST - 19 * S + 1, advertisement(B, 20)
        self.assertEqual(check(rows)[1]["survivor"]["remaining_at_last_reply_ns"], 1)
        rows = capture()
        rows["B"] = DOWN - S, advertisement(B, 8)
        rows["B2"] = DOWN + 7 * S, advertisement(B, 20)
        with self.assertRaises(ValueError):
            check(rows)

    def test_outage_silence_and_fresh_advertisement(self):
        for stamp in (DOWN, DOWN + MS, UP - 1):
            for frame in (eth_frame(bytes(46), ethertype=0x0806, src_mac=A), advertisement(A)):
                rows = capture()
                rows["early"] = stamp, frame
                with self.subTest(stamp=stamp), self.assertRaisesRegex(ValueError, "outage"):
                    check(rows)
        rows = capture()
        rows["A2"] = UP, advertisement(A)
        with self.assertRaises(ValueError):
            check(rows)
        rows = capture()
        rows.pop("A2")
        with self.assertRaisesRegex(ValueError, "missing returning"):
            check(rows)
        rows = capture()
        rows["late"] = FIRST + MS, advertisement(A)
        self.assertEqual(check(rows)[0], FIRST)

    def test_expiry_after_reconnect_and_probe_vlan(self):
        rows = capture()
        rows["A2"] = FIRST, advertisement(A, 1)
        with self.assertRaisesRegex(ValueError, "expired"):
            check(rows)
        rows = capture()
        for name in ("A", "B", "B2", "A2"):
            rows[name] = rows[name][0], advertisement(A if name.startswith("A") else B, vlans=((0x8100, 1),))
        with self.assertRaisesRegex(ValueError, "different VLANs"):
            check(rows)

    def test_reject_withdrawal_prefixes_identity_and_vlan(self):
        for mac in (A, B):
            for lifetime in (0, 0xffffffff):
                rows = capture()
                rows["bad"] = DOWN - MS, advertisement(mac, lifetime)
                with self.subTest(mac=mac, lifetime=lifetime), self.assertRaises(ValueError):
                    check(rows)
            for bits in (65, 128):
                rows = capture()
                rows["specific"] = DOWN - MS, advertisement(
                    mac, options=[rio_option(IPv6Network((PEER, bits), strict=False), 1800, length=3)])
                with self.subTest(mac=mac, bits=bits), self.assertRaisesRegex(ValueError, "more-specific"):
                    check(rows)
        other = bytes.fromhex("0200000000cc")
        valid = rio_option(OMR, 1800)
        for frame in (advertisement(other, source="fe80::c"), advertisement(A, source=RB),
                      advertisement(A, options=[sllao_option(B), valid]),
                      advertisement(A, bad_checksum=True), advertisement(A, hop_limit=254),
                      advertisement(A, dst_mac=B), advertisement(B, vlans=((0x8100, 1),)),
                      advertisement(B, options=[pio_option(OMR)]), neighbor(0x20)):
            rows = capture()
            rows["bad"] = DOWN - MS, frame
            with self.subTest(frame=frame.hex()), self.assertRaises(ValueError):
                check(rows)
        for opts in (dict(down=True), dict(up=DOWN), dict(down=UP, up=DOWN),
                     dict(routers=(RB, RA)), dict(routers=(RA, RA)),
                     dict(routers=(RA, IPv6Address("fe80::b%en0"))),
                     dict(macs=(MACS[0], MACS[2], MACS[1])), dict(macs=MACS[:2])):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                check(capture(), **opts)


if __name__ == "__main__":
    unittest.main()
