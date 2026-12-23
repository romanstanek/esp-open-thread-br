"""Offline RA evidence for one OMR withdrawal on the handoff tap."""
from io import BytesIO
from ipaddress import IPv6Address, IPv6Network
from pathlib import Path
import sys
import unittest

from route_expiry_packets import (BR_A, BR_B, MAC_BR_A, MAC_BR_B, MAC_HOST, OTHER_PREFIX, PREFIX,
                                  build_pcap, eth_frame, ipv6_packet, mtu_option, pio_option, ra_frame,
                                  rio_option, sllao_option)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from withdrawal_wire import withdrawal_ns

HOST = IPv6Address("fd11::42")
PEER = PREFIX.network_address + 1
LINK = IPv6Address(BR_A)
MACS = tuple(mac.hex(":") for mac in (MAC_HOST, MAC_BR_A, MAC_BR_B))
S = 10**9
VLAN = [(0x88a8, 4), (0x8100, 5)]


def ra(lifetime=0, **opts):
    return ra_frame(options=[rio_option(PREFIX, lifetime)], **opts)


def verify(*rows, macs=MACS, link=LINK, **pcap):
    data = build_pcap([(*divmod(stamp, S), frame) for stamp, frame in rows], nano=True, **pcap)
    return withdrawal_ns(BytesIO(data), HOST, PEER, macs, link)


class Withdrawal(unittest.TestCase):
    def test_first_zero_and_live_refresh(self):
        # RIO lifetime is independent of the RA default-router lifetime.
        other = ra(src=BR_B, src_mac=MAC_BR_B)
        for prf in (0, 1, 3):
            zero = ra_frame(options=[sllao_option(), mtu_option(), pio_option(OTHER_PREFIX),
                                     rio_option(OTHER_PREFIX, 0),
                                     rio_option(PREFIX, 0, prf=prf, length=3, trailing_prefix=b"ignored!")])
            self.assertEqual(verify((S, ra(2)), (2*S, ra(3)), (3*S, other),
                                    (5*S-1, zero), (6*S, zero), endian=">"), 5*S-1)
        self.assertEqual(verify((S, ra(0xffffffff)), (S+1, ra())), S+1)

    def test_tied_refresh_lifetimes(self):
        for a, b in ((1, 1800), (1800, 1)):
            with self.subTest(first=a), self.assertRaises(ValueError):
                verify((S, ra(a)), (S, ra(b)), (2*S, ra(1800)), (3*S, ra()))
        self.assertEqual(verify((S, ra(1800)), (S, ra(1800)), (3*S, ra())), 3*S)

    def test_chronology(self):
        live, zero = ra(1), ra()
        for rows in ((), ((S, live),), ((S, zero),), ((S, live), (S, zero)),
                     ((S, live), (2*S, zero)), ((S, ra(50)), (2*S, live), (3*S, zero)),
                     ((S, live), (S+1, zero), (S+2, live)), ((S, live), (S+1, zero), (S-1, zero))):
            with self.assertRaises(ValueError):
                verify(*rows)

    def test_source_and_destination(self):
        for params in (dict(src=BR_B), dict(src_mac=MAC_BR_B), dict(src=BR_B, src_mac=MAC_BR_B),
                       dict(src=str(HOST)), dict(dst="ff02::2"), dict(dst=str(HOST), dst_mac=MAC_HOST),
                       dict(dst_mac=MAC_HOST), dict(hop_limit=254), dict(code=1)):
            with self.subTest(params=params), self.assertRaises(ValueError):
                verify((S, ra(10)), (2*S, ra(**params)))
        for link in (HOST, IPv6Address("fe80::"), IPv6Address(BR_A + "%en0"), str(LINK)):
            with self.assertRaises(ValueError):
                verify((S, ra(10)), (2*S, ra()), link=link)
        for macs in ((MACS[0], MACS[2], MACS[1]), MACS[:2], (MACS[0], MACS[1], MACS[1]), (MACS[0], "bad", MACS[2])):
            with self.assertRaises(ValueError):
                verify((S, ra(10)), (2*S, ra()), macs=macs)

    def test_options_and_prefix(self):
        zero = rio_option(PREFIX, 0)
        for options in ([rio_option(OTHER_PREFIX, 0)], [pio_option(PREFIX, 0, 0)],
                        [rio_option(PREFIX, 0, prefix_len=48)], [rio_option(PREFIX, 0, prefix_len=80, length=3)],
                        [rio_option(PREFIX, 0, length=1)], [rio_option(PREFIX, 0, length=4)],
                        [rio_option(PREFIX, 0, prf=2)], [zero, zero], [zero, rio_option(PREFIX, 1)],
                        [zero, rio_option(OTHER_PREFIX, 1)], [rio_option(IPv6Network("::/0"), 1, length=1), zero],
                        [zero, sllao_option(MAC_BR_B)], [zero, sllao_option(), sllao_option()],
                        [zero, bytes(8)], [zero, b"\x05\x02" + bytes(6)]):
            with self.subTest(options=options), self.assertRaises(ValueError):
                verify((S, ra(10)), (2*S, ra_frame(options=options)))
        with self.assertRaises(ValueError):
            verify((S, ra_frame(options=[rio_option(OTHER_PREFIX, 10)])), (2*S, ra()))

    def test_longer_route_cannot_survive_the_prefix_withdrawal(self):
        def longer(bits, lifetime):
            return rio_option(IPv6Network((PEER, bits), strict=False), lifetime, length=3)

        for bits in (65, 80, 127, 128):
            live = ra_frame(options=[rio_option(PREFIX, 1800), longer(bits, 2)])
            remove = ra_frame(options=[longer(bits, 0)])
            combined = ra_frame(options=[rio_option(PREFIX, 0), longer(bits, 0)])
            with self.subTest(bits=bits), self.assertRaises(ValueError):
                verify((S, live), (3*S-1, ra()))
            self.assertEqual(verify((S, live), (3*S, ra())), 3*S)
            self.assertEqual(verify((S, live), (2*S, remove), (2*S+1, ra())), 2*S+1)
            self.assertEqual(verify((S, live), (2*S, combined)), 2*S)
            with self.assertRaises(ValueError):
                verify((S, live), (S, remove), (2*S, ra()))
        both = ra_frame(options=[longer(80, 3), longer(128, 3)])
        with self.assertRaises(ValueError):
            verify((S, ra(1800)), (S+1, both), (2*S, combined))

    def test_capture_integrity(self):
        body = ra()[54:]
        wrapped = eth_frame(ipv6_packet(BR_A, "ff02::1", 0, b"\x3a" + bytes(7) + body))
        fragmented = eth_frame(ipv6_packet(BR_A, "ff02::1", 44, b"\x3a" + bytes(7) + body))
        for bad in (ra(bad_checksum=True), ra(payload_len=8), ra(fcs=bytes(4)), ra()[:-1], wrapped, fragmented):
            with self.assertRaises(ValueError):
                verify((S, ra(10)), (2*S, bad), (3*S, ra()))
        for opts in (dict(raw_tail=b"x"), dict(linktype=113), dict(snaplen=16)):
            with self.assertRaises(ValueError):
                verify((S, ra(10)), (2*S, ra()), **opts)

    def test_vlan_matches_echo_pair(self):
        def traffic(tags):
            # Only endpoint and VLAN correlation is done here. The caller
            # separately checks echo checksums and sequence integrity.
            return eth_frame(ipv6_packet(HOST, PEER, 58, b"\x80" + bytes(7)),
                             src_mac=MAC_HOST, dst_mac=MAC_BR_A, vlans=tags)

        live, zero = ra(10, vlans=VLAN), ra(vlans=VLAN)
        changed = [(0x88a8, 4), (0x8100, 6)]
        tagged = [(0x88a8, 4), (0x8100, 0xa005)]
        self.assertEqual(verify((S, live), (2*S, traffic(tagged)), (3*S, zero)), 3*S)
        for rows in (((S, live), (2*S, ra())), ((S, live), (2*S, traffic([])), (3*S, zero)),
                     ((S, traffic(changed)), (2*S, live), (3*S, zero)),
                     ((S, live), (2*S, zero), (3*S, traffic(changed)))):
            with self.assertRaises(ValueError):
                verify(*rows)


if __name__ == "__main__":
    unittest.main()
