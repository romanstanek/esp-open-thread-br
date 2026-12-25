"""Synthetic shared OMR advertisements on the selected-router power-cut tap."""
from io import BytesIO
from ipaddress import IPv6Address, IPv6Network
from pathlib import Path
from runpy import run_path
import unittest

from route_expiry_packets import (eth_frame, icmpv6_checksum, ipv6_packet, pio_option, ra_frame,
                                  rio_option, sllao_option)

fixture = run_path(str(Path(__file__).with_name("power_cut.py")))
HOST, PEER, A, B, MACS, BASE, S, MS, CUT, trial, pcap = (
    fixture[k] for k in ("HOST", "PEER", "A", "B", "MACS", "BASE", "S", "MS", "CUT", "trial", "pcap"))
from power_routes import verify_routes
from return_routes import verify_routes as verify_return

RA, RB = map(IPv6Address, ("fe80::a", "fe80::b"))
OMR = IPv6Network((PEER, 64), strict=False)


def advertisement(mac, lifetime=1800, *, source=None, options=None, **kwargs):
    if source is None:
        source = RA if mac == A else RB
    if options is None:
        options = [sllao_option(mac), rio_option(OMR, lifetime)]
    return ra_frame(source, options, src_mac=mac, **kwargs)


def capture(size=8):
    rows = trial(size)
    rows["old"] = BASE - 2*S, advertisement(A)
    rows["new"] = BASE - S, advertisement(B)
    return rows


def check(rows, *, macs=MACS, routers=(RA, RB), cut=CUT):
    return verify_routes(BytesIO(pcap(rows)), HOST, PEER, macs, routers, cut)


class PowerRoutes(unittest.TestCase):
    def test_gateway_neighbor_advertisements(self):
        def reply(flags, target=RB, mac=B, option=B, dst=IPv6Address("ff02::1")):
            body = bytearray([136, 0, 0, 0, flags, 0, 0, 0]) + target.packed + bytes([2, 1]) + option
            body[2:4] = icmpv6_checksum(target.packed, dst.packed, body).to_bytes(2, "big")
            return eth_frame(ipv6_packet(target, dst, 58, body), src_mac=mac,
                             dst_mac=bytes.fromhex("333300000001") if dst.is_multicast else
                             bytes.fromhex(MACS[0].replace(":", "")))

        rows = capture()
        rows["regular"] = CUT - MS, reply(0xe0, RA, A, A, HOST)
        rows["defense"] = CUT + MS, reply(0xa0)
        rows["other"] = CUT + 2*MS, reply(0x20, IPv6Address("fe80::c"))
        self.assertEqual(check(rows)["neighbor_advertisements"], dict(old=1, new=1))
        for frame in (reply(0x20), reply(0x60, dst=HOST), reply(0xe0), reply(0xa0, option=A),
                      reply(0xa0, RA), reply(0xa0)[:-1] + b"\x00"):
            rows["defense"] = CUT + MS, frame
            with self.subTest(flags=frame[58]), self.assertRaisesRegex(ValueError, "neighbor advertisement"):
                check(rows)

        wrapped = bytearray(reply(0x20))
        wrapped[20] = 0
        wrapped[18:20] = (len(wrapped) - 54 + 8).to_bytes(2, "big")
        wrapped[54:54] = bytes([58]) + bytes(7)
        rows["defense"] = CUT + MS, bytes(wrapped)
        with self.assertRaisesRegex(ValueError, "extension-wrapped gateway"):
            check(rows)

    def test_peer_must_not_be_on_link(self):
        other = bytes.fromhex("0200000000cc")
        rows = capture()
        for bits in (64, 128):
            prefix = IPv6Network((PEER, bits), strict=False)
            rows["direct"] = CUT - MS, advertisement(other, source="fe80::c", options=[pio_option(prefix)])
            with self.subTest(bits=bits), self.assertRaisesRegex(ValueError, "on-link"):
                check(rows)
        rows["direct"] = CUT - MS, advertisement(B, options=[rio_option(OMR, 1800), pio_option(OMR)])
        with self.assertRaisesRegex(ValueError, "on-link"):
            check(rows)
        wired = IPv6Network((HOST, 64), strict=False)
        for option in (pio_option(wired), pio_option(OMR, flags=0x40), pio_option(OMR, 0, 0)):
            rows["direct"] = CUT - MS, advertisement(B, options=[option])
            check(rows)

    def test_independent_route_lifetimes(self):
        for size in (8, 1232):
            rows = capture(size)
            report = check(rows)
            self.assertEqual(report["old"], dict(advertisements=1, remaining_at_cut_ns=1791*S+500*MS))
            self.assertEqual(report["new"], dict(advertisements=1, remaining_at_cut_ns=1792*S+500*MS))
            rows["a_refresh"] = CUT - MS, advertisement(A, 400)
            rows["b_refresh"] = CUT - 2*MS, advertisement(B, 500)
            rows["after"] = CUT + MS, advertisement(B, 1600)
            report = check(rows)
            self.assertEqual(report["old"], dict(advertisements=2, remaining_at_cut_ns=400*S-MS))
            self.assertEqual(report["new"], dict(advertisements=3, remaining_at_cut_ns=500*S-2*MS))

    def test_baseline_requires_both_before_first_request(self):
        for key in ("old", "new"):
            rows = capture()
            _, frame = rows.pop(key)
            with self.subTest(missing=key), self.assertRaises(ValueError):
                check(rows)
            for stamp in (BASE, BASE + MS):
                rows[key] = stamp, frame
                with self.subTest(key=key, stamp=stamp), self.assertRaises(ValueError):
                    check(rows)
        with self.assertRaises(ValueError):
            check({key: row for key, row in capture().items() if isinstance(key, str)})

    def test_expiry_is_exclusive(self):
        rows = capture()
        rows["old"] = CUT - 8*S + 1, advertisement(A, 8)
        self.assertEqual(check(rows)["old"]["remaining_at_cut_ns"], 1)
        rows["old"] = CUT - 8*S, advertisement(A, 8)
        with self.assertRaises(ValueError):
            check(rows)
        # B needs coverage through the final reply, not just the final request.
        rows = capture()
        last = rows[24, 1][0]
        for offset in (-MS, 0, 1):
            rows["new"] = last - 26*S + offset, advertisement(B, 26)
            if offset > 0:
                check(rows)
            else:
                with self.subTest(offset=offset), self.assertRaises(ValueError):
                    check(rows)

    def test_lifetime_at_final_reply_requires_unambiguous_refresh(self):
        rows = fixture["timeline"]("BBBAAAAA", "BBBBBAAA", size=1232)
        edge = BASE + 1500 * MS
        last = rows[7, 1][0]
        rows["survivor"] = BASE - S, advertisement(B, 10)
        rows["returning"] = BASE + 2500 * MS, advertisement(A, 5)

        def replay():
            return verify_return(BytesIO(pcap(rows)), HOST, PEER, MACS, (RA, RB), edge)[1]

        for gateway, key in ((A, "returning"), (B, "survivor")):
            rows["prior"] = last - S, advertisement(gateway, 3)
            for offset in (-1, 0, 1):
                rows["refresh"] = last + offset, advertisement(gateway, 1800)
                with self.subTest(gateway=key, offset=offset):
                    if offset == 0:
                        with self.assertRaisesRegex(ValueError, "ambiguous OMR lifetime"):
                            replay()
                    else:
                        expected = 1800*S - 1 if offset < 0 else 2*S
                        self.assertEqual(replay()[key]["remaining_at_last_reply_ns"], expected)
            # A tied refresh with the very same deadline changes nothing.
            rows["refresh"] = last, advertisement(gateway, 2)
            self.assertEqual(replay()[key]["remaining_at_last_reply_ns"], 2*S)

    def test_refresh_cannot_erase_lapse(self):
        for key, mac, expiry in (("old", A, BASE + 4*S), ("new", B, BASE + 14*S)):
            rows = capture()
            rows[key] = BASE - S, advertisement(mac, 1 + (expiry - BASE)//S)
            for offset in (-1, 0, 1):
                rows["refresh"] = expiry + offset, advertisement(mac)
                if offset < 0:
                    check(rows)
                else:
                    with self.subTest(key=key, offset=offset), self.assertRaises(ValueError):
                        check(rows)
        rows = capture()
        rows["shorter"] = BASE + 2*S, advertisement(A, 4)
        with self.assertRaises(ValueError):
            check(rows)
        rows = capture()
        rows["conflict"] = rows["new"][0], advertisement(B, 1700)
        with self.assertRaises(ValueError):
            check(rows)

    def test_contradictory_advertisements(self):
        for mac in (A, B):
            for lifetime in (0, 0xffffffff):
                rows = capture()
                rows["conflict"] = CUT - MS, advertisement(mac, lifetime)
                with self.subTest(mac=mac, lifetime=lifetime), self.assertRaises(ValueError):
                    check(rows)
            for bits in (65, 128):
                longer = IPv6Network((PEER, bits), strict=False)
                rows = capture()
                rows["specific"] = CUT - MS, advertisement(mac, options=[rio_option(longer, 1800, length=3)])
                with self.subTest(mac=mac, bits=bits), self.assertRaises(ValueError):
                    check(rows)
        for stamp, mac, lifetime in ((CUT, A, 1800), (CUT, B, 1800), (CUT + MS, A, 1800), (CUT + MS, B, 0)):
            rows = capture()
            rows["after"] = stamp, advertisement(mac, lifetime)
            with self.subTest(stamp=stamp, mac=mac), self.assertRaises(ValueError):
                check(rows)

    def test_identity_vlan_and_ra_integrity(self):
        for options in (dict(routers=(RB, RA)), dict(routers=(RA, RA)),
                        dict(routers=(RA, IPv6Address("fe80::b%en0"))),
                        dict(macs=(MACS[0], MACS[2], MACS[1]))):
            with self.subTest(options=options), self.assertRaises(ValueError):
                check(capture(), **options)
        other = bytes.fromhex("0200000000cc")
        valid = rio_option(OMR, 1800)
        for frame in (advertisement(other, source="fe80::c"), advertisement(A, source=RB),
                      advertisement(A, options=[sllao_option(B), valid]),
                      advertisement(A, options=[valid, valid]),
                      advertisement(A, options=[rio_option(OMR, 1800, prf=2)]),
                      advertisement(A, bad_checksum=True), advertisement(A, hop_limit=254),
                      advertisement(A, dst_mac=B),
                      advertisement(A, dst=HOST, dst_mac=bytes.fromhex(MACS[0].replace(":", ""))),
                      advertisement(A, vlans=((0x8100, 14),))):
            rows = capture()
            rows["extra"] = CUT - MS, frame
            with self.subTest(frame=frame.hex()), self.assertRaises(ValueError):
                check(rows)


if __name__ == "__main__":
    unittest.main()
