"""Synthetic cold-start Ethernet tap. No serial, network or real captures."""
from io import BytesIO
from ipaddress import IPv6Address, IPv6Network
from pathlib import Path
from runpy import run_path
import unittest

from route_expiry_packets import pio_option, ra_frame, rio_option, sllao_option

fixture = run_path(str(Path(__file__).with_name("leader_trial.py")))
echo, pcap = fixture["echo"], fixture["pcap"]
from cold_wire import inspect

S, MS = 10**9, 10**6
NOON = 1_700_000_000 * S
HOST, PEER, ROUTER = map(IPv6Address, ("fd11::1", "fd22::ab", "fe80::a"))
OMR = IPv6Network((PEER, 64), strict=False)
CLIENT, GATEWAY = "02:00:00:00:00:01", "02:00:00:00:00:0a"
A, B = fixture["A"], fixture["B"]


def advertisement(lifetime=1800, gateway=A, router=ROUTER, **kwargs):
    return ra_frame(router, [sllao_option(gateway), rio_option(OMR, lifetime)], src_mac=gateway, **kwargs)


def probe(i, reply=False, **kwargs):
    opts = dict(host=HOST, peer=PEER, data=bytes([i]) * 8, gateway=A, hops=254 if reply else 64)
    return echo(i, reply, **(opts | kwargs))


def rows(noon=NOON, gateway_mac=GATEWAY, router=ROUTER, client_mac=CLIENT, *, first_ns=None):
    gateway, client = (bytes.fromhex(mac.replace(":", "")) for mac in (gateway_mac, client_mac))
    ra = advertisement(gateway=gateway, router=router)
    data = {"baseline": (noon - 66*S, ra),
            "first": (noon - 47_500*MS if first_ns is None else first_ns, ra)}
    for i in (0, 1):
        for reply in (False, True):
            stamp = noon + i*S - (0 if reply else (30 + 2*i)*MS)
            path = client + gateway if reply else gateway + client
            data[i, reply] = stamp, path + probe(i, reply)[12:]
    return data


def capture(noon, gateway_mac, router, client_mac=CLIENT, *, first_ns=None):
    return pcap(rows(noon, gateway_mac, router, client_mac, first_ns=first_ns))


def check(data, **options):
    args = dict(cut_ns=NOON - 64*S, return_ns=NOON - 61*S, earliest_ns=NOON - 47_620*MS,
                latest_ns=NOON - 47_400*MS, ping_start_ns=NOON - 200*MS, ping_end_ns=NOON + 1500*MS,
                rtts_ns=(30*MS, 32*MS), reply_ns=(NOON, NOON + S), hops=(254, 254), uncertainty_ns=5*MS)
    return inspect(BytesIO(pcap(data)), HOST, PEER, CLIENT, GATEWAY, ROUTER, **(args | options))


class ColdWire(unittest.TestCase):
    def test_complete(self):
        data = rows()
        self.assertEqual(pcap(data), capture(NOON, GATEWAY, str(ROUTER)))
        self.assertEqual(check(data), dict(return_to_first_rio_ns=13_500*MS, first_rio_to_request_ns=47_470*MS,
                                           return_to_first_rio_lower_ns=13_495*MS, return_to_first_rio_upper_ns=13_505*MS,
                                           advertisements=1, replies=2, max_rtt_difference_ns=0))
        data["baseline"] = NOON - 65*S, ra_frame("fe80::b", src_mac=B)
        data["refresh"] = NOON - S, advertisement(3)
        self.assertEqual(check(data, link_up_ns=NOON - 48*S)["advertisements"], 2)
        self.assertEqual(check(data, hops=None, reply_ns=None, rtts_ns=(10*MS, 52*MS))["max_rtt_difference_ns"], 20*MS)

    def test_carrier_silence_and_clock_bounds(self):
        up = NOON - 50*S
        arp = B + A + b"\x08\x06" + bytes(46)
        for stamp in (NOON - 60*S, up, up + 5*MS):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                check(rows() | {"arp": (stamp, arp)}, link_up_ns=up)
        data = rows() | {"arp": (up + 5*MS + 1, arp)}
        result = check(data, link_up_ns=up, earliest_ns=NOON - 47_498*MS,
                       reply_ns=(NOON - 2*MS, NOON + S))
        self.assertEqual(result["return_to_first_rio_lower_ns"], 13_502*MS)
        self.assertEqual(result["return_to_first_rio_upper_ns"], 13_503*MS)

    def test_missing_or_mixed(self):
        for key in rows():
            data = rows()
            stamp, frame = data.pop(key)
            with self.subTest(missing=key), self.assertRaises(ValueError):
                check(data)
            data[key] = stamp, frame[:12] + bytes.fromhex("81000001") + frame[12:]
            with self.subTest(vlan=key), self.assertRaises(ValueError):
                check(data)
            data[key] = stamp, frame[:-1] + bytes([frame[-1] ^ 1])
            with self.subTest(checksum=key), self.assertRaises(ValueError):
                check(data)

    def test_cut_edges_and_wrong_route(self):
        for stamp in (NOON - 64*S - 5*MS, NOON - 62*S, NOON - 61*S + 5*MS):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                check(rows() | {"extra": (stamp, B + A + b"\x08\x06" + bytes(46))})
        for frame in (advertisement(0), advertisement(0xffffffff), advertisement(router="fe80::b"),
                      advertisement(gateway=B), advertisement(gateway=B, router="fe80::b"),
                      advertisement(dst_mac=B), advertisement(dst=HOST),
                      ra_frame("fe80::b", [rio_option(IPv6Network((PEER, 128)), 60, length=3)], src_mac=B),
                      ra_frame("fe80::b", [pio_option(OMR)], src_mac=B)):
            with self.subTest(frame=frame), self.assertRaises(ValueError):
                check(rows() | {"extra": (NOON - S, frame)})

    def test_timing(self):
        for opts in (dict(link_up_ns=NOON - 47_505*MS), dict(uncertainty_ns=-1), dict(uncertainty_ns=True),
                     dict(earliest_ns=NOON - 47_494*MS), dict(latest_ns=NOON - 47_506*MS),
                     dict(ping_start_ns=NOON), dict(ping_end_ns=NOON + 994*MS), dict(hops=(255, 254)),
                     dict(rtts_ns=(30*MS, 52*MS + 1)), dict(rtts_ns=(30*MS,)), dict(reply_ns=(NOON, NOON+2*S)),
                     dict(reply_ns=(NOON+9*MS, NOON+S-9*MS))):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                check(rows(), **opts)
        check(rows(), earliest_ns=NOON - 47_495*MS)
        for t in (NOON - 49*S, NOON - 47_500*MS):
            with self.assertRaises(ValueError):
                check(rows() | {"early": (t, advertisement())})

    def test_live_route_through_last_reply(self):
        data = rows() | {"refresh": (NOON - S, advertisement(2))}
        with self.assertRaises(ValueError):
            check(data)
        data["refresh"] = NOON - S + 1, advertisement(2)
        check(data)
        data["first"] = data["first"][0], advertisement(46)
        with self.assertRaises(ValueError):
            check(data)

    def test_conflicting_client(self):
        frame = probe(0, peer=IPv6Address("fd22::bb"))
        extra = frame[:6] + B + frame[12:]
        with self.assertRaisesRegex(ValueError, "host identity"):
            check(rows() | {"other": (NOON - S, extra)})
        check(rows() | {"other": (NOON - S, extra[:12] + bytes.fromhex("81000001") + extra[12:])})

    def test_equal_cli_timestamps_preserve_reply_order(self):
        data = rows()
        for i in (0, 1):
            data[i, False] = NOON + i*S, probe(i)
            data[i, True] = NOON + S + (3-i)*MS, probe(i, True)
        times = dict(reply_ns=(NOON + S + 3*MS,) * 2, rtts_ns=(1003*MS, 3*MS))
        check(data, reply_order=(1, 0), **times)
        with self.assertRaisesRegex(ValueError, "sequence order"):
            check(data, reply_order=(0, 1), **times)

    def test_ambiguous_echoes(self):
        for key in ((0, False), (1, False), (0, True), (1, True)):
            data = rows()
            t, frame = data[key]
            with self.assertRaises(ValueError):
                check(data | {"extra": (t + 1, frame)})
            for opts in (dict(data=b"bad-token"), dict(data=b"badbytes"), dict(gateway=B), dict(ident=2), dict(seq=2)):
                with self.subTest(key=key, opts=opts), self.assertRaises(ValueError):
                    check(data | {key: (t, probe(*key, **opts))})
        data = rows()
        for key in ((1, False), (1, True)):
            data[key] = data[key][0] - 200*MS, data[key][1]
        with self.assertRaises(ValueError):
            check(data, reply_ns=None)


if __name__ == "__main__":
    unittest.main()
