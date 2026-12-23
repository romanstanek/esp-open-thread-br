"""Synthetic shared-OMR capture with A powering up behind survivor B."""
from io import BytesIO
from ipaddress import IPv6Address, IPv6Network
from pathlib import Path
from runpy import run_path
import unittest

from route_expiry_packets import eth_frame, icmpv6_checksum, ipv6_packet, pio_option, rio_option

fixture = run_path(str(Path(__file__).with_name("power_routes.py")))
HOST, PEER, A, B, MACS, BASE, S, MS, pcap, RA, RB, OMR, advertisement = (
    fixture[k] for k in ("HOST", "PEER", "A", "B", "MACS", "BASE", "S", "MS", "pcap",
                         "RA", "RB", "OMR", "advertisement"))
timeline = fixture["fixture"]["timeline"]
from return_routes import verify_routes

RETURN = BASE + 1500 * MS
POSITIVE = BASE + 2500 * MS
LAST = BASE + 7025 * MS


def capture(requests="BBBAAAAA", replies="BBBBBAAA", size=8):
    rows = timeline(requests, replies, size=size)
    rows["B"] = BASE - S, advertisement(B, 10)
    rows["A"] = POSITIVE, advertisement(A, 5)
    return rows


def check(rows, *, macs=MACS, routers=(RA, RB), when=RETURN):
    return verify_routes(BytesIO(pcap(rows)), HOST, PEER, macs, routers, when)


def neighbor(flags):
    dst = IPv6Address("ff02::1")
    body = bytearray([136, 0, 0, 0, flags, 0, 0, 0]) + RA.packed + bytes([2, 1]) + A
    body[2:4] = icmpv6_checksum(RA.packed, dst.packed, body).to_bytes(2, "big")
    return eth_frame(ipv6_packet(RA, dst, 58, body), src_mac=A)


class ReturnRoutes(unittest.TestCase):
    def test_both_paths_and_no_switch(self):
        for size in (8, 1232):
            for rows in (capture(size=size), capture("B"*8, "B"*8, size)):
                rows["defense"] = RETURN + 1, neighbor(0xa0)
                first, report = check(rows)
                self.assertEqual(first, POSITIVE)
                self.assertEqual(report, dict(
                    returning=dict(advertisements=1, remaining_at_last_reply_ns=475*MS),
                    survivor=dict(advertisements=1, remaining_at_last_reply_ns=1975*MS,
                                  remaining_at_return_ns=7500*MS),
                    first_positive_after_return_ns=S,
                    neighbor_advertisements=dict(returning=1, survivor=0)))

    def test_power_edge_and_early_traffic(self):
        for stamp in (RETURN - 1, RETURN):
            for frame in (eth_frame(bytes(46), ethertype=0x0806, src_mac=A), advertisement(A)):
                rows = capture()
                rows["early"] = stamp, frame
                with self.assertRaises(ValueError):
                    check(rows)
        for index in ((2, 0), (2, 1)):
            rows = capture()
            rows[index] = timeline("BBAAAAAA", "BBAAAAAA")[index]
            for stamp in (rows[index][0], POSITIVE):
                rows[index] = stamp, rows[index][1]
                self.assertEqual(check(rows)[0], POSITIVE)
            for stamp in (RETURN - 1, RETURN):
                rows[index] = stamp, rows[index][1]
                with self.assertRaisesRegex(ValueError, "before or at power return"):
                    check(rows)
        for gateway in ("A", "B"):
            rows = capture("B"*8, "B"*8)
            rows.pop(gateway)
            with self.assertRaises(ValueError):
                check(rows)

    def test_route_boundaries(self):
        for stamp in (BASE, BASE+1):
            rows = capture()
            rows["B"] = stamp, advertisement(B)
            with self.assertRaises(ValueError):
                check(rows)
        for stamp in (LAST, LAST+1):
            rows = capture("B"*8, "B"*8)
            rows["A"] = stamp, advertisement(A)
            with self.assertRaises(ValueError):
                check(rows)
        for gateway in (A, B):
            for offset in (-1, 0, 1):
                rows = capture()
                rows["refresh"] = LAST - 2*S + offset, advertisement(gateway, 2)
                rows["late"] = LAST + MS, advertisement(gateway)
                if offset == 1:
                    report = check(rows)[1]["returning" if gateway == A else "survivor"]
                    self.assertEqual(report["advertisements"], 2)
                    self.assertEqual(report["remaining_at_last_reply_ns"], 1)
                else:
                    with self.assertRaises(ValueError):
                        check(rows)

    def test_refresh_does_not_repair_gap(self):
        for gateway in (A, B):
            rows = capture()
            rows["short"] = BASE + 3*S, advertisement(gateway, 1)
            for offset in (-1, 0, 1):
                rows["refresh"] = BASE + 4*S + offset, advertisement(gateway)
                if offset == -1:
                    check(rows)
                else:
                    with self.assertRaises(ValueError):
                        check(rows)
            rows = capture()
            rows["conflict"] = POSITIVE if gateway == A else BASE - S, advertisement(gateway, 20)
            with self.assertRaises(ValueError):
                check(rows)

    def test_invalid_route_evidence(self):
        for opts in (dict(when=True), dict(when=BASE), dict(when=LAST), dict(routers=(RB, RA)),
                     dict(routers=(RA, RA)), dict(routers=(RA, IPv6Address("fe80::b%en0"))),
                     dict(macs=(MACS[0], MACS[2], MACS[1])), dict(macs=MACS[:2])):
            with self.assertRaises(ValueError):
                check(capture(), **opts)
        other = bytes.fromhex("0200000000cc")
        for frame in (advertisement(A, 0), advertisement(B, 0), advertisement(A, 0xffffffff),
                      advertisement(other, source="fe80::c"), advertisement(B, source=RA),
                      advertisement(A, bad_checksum=True), advertisement(A, hop_limit=254),
                      advertisement(B, dst_mac=A), advertisement(A, vlans=((0x8100, 1),)),
                      advertisement(B, options=[pio_option(OMR)]), neighbor(0x20),
                      advertisement(B, options=[rio_option(IPv6Network((PEER, 128)), 5, length=3)])):
            rows = capture()
            rows["bad"] = POSITIVE + MS, frame
            with self.subTest(frame=frame.hex()), self.assertRaises(ValueError):
                check(rows)


if __name__ == "__main__":
    unittest.main()
