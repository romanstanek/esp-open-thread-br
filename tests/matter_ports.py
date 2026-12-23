"""Synthetic Ethernet captures for a two-peer controller port check."""
from io import BytesIO
from ipaddress import IPv6Address
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_mdns_pcap import ARP, frame, header, record

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from matter_ports import verify

HOST, FIRST, SECOND = map(IPv6Address, ("fd00:1::2", "fd00:2::3", "fd00:2::4"))
PORT = 5550


def datagram(peer, inbound=False, port=PORT, body=b"private-marker", service=5540, **kwargs):
    src, dst, ports = (peer, HOST, (service, port)) if inbound else (HOST, peer, (port, service))
    raw = frame(body, src, dst, ports, **kwargs)
    return bytes.fromhex("020000000002") + raw[6:]


def capture(*frames):
    return BytesIO(header() + b"".join(record(raw, i) for i, raw in enumerate(frames)))


A, B = datagram(FIRST), datagram(SECOND)
RA, RB = datagram(FIRST, True), datagram(SECOND, True)
MACS = ("02:00:00:00:00:01", "02:00:00:00:00:02", "02:00:00:00:00:AB")
HOST_MAC, GW_A, GW_B = (bytes.fromhex(value.replace(":", "")) for value in MACS)


def via(raw, gateway, inbound=False):
    return (HOST_MAC + gateway if inbound else gateway + HOST_MAC) + raw[12:]


SPLIT = (via(A, GW_A), via(B, GW_A), via(RA, GW_B, True), via(RB, GW_B, True))


class MatterPorts(unittest.TestCase):
    def check(self, *frames, strict=False):
        return verify(capture(*frames), HOST, FIRST, SECOND, require_return=strict)

    def test_bidirectional(self):
        report = self.check(ARP, frame(), RA, A, A, datagram(SECOND, body=bytes(1232), tags=(0x8100,)),
                            datagram(SECOND, True, body=b"odd", hops=1, tags=(0x88a8, 0x8100)),
                            datagram(SECOND, port=9000, service=9001),
                            datagram(IPv6Address("fd00:2::5"), port=3333), strict=True)
        self.assertEqual(report, dict(controller_port=PORT, peer_port=5540,
                                     always_on=dict(outbound=2, inbound=1), sleepy=dict(outbound=1, inbound=1)))

    def test_direction(self):
        self.assertEqual(self.check(A, B)["sleepy"]["inbound"], 0)
        for frames in ((), (A,), (B,), (RA, B), (A, RB), (A, datagram(SECOND, service=5541))):
            with self.assertRaises(ValueError):
                self.check(*frames)
        for frames in ((A, B, RA), (A, B, RB)):
            with self.assertRaises(ValueError):
                self.check(*frames, strict=True)

    def test_port_drift(self):
        for peer in (FIRST, SECOND):
            for reverse in (False, True):
                with self.assertRaisesRegex(ValueError, "port changed"):
                    self.check(A, B, RA, RB, datagram(peer, reverse, PORT + 1))

    def test_invalid_frame(self):
        for i, bad in enumerate((datagram(FIRST, port=0), datagram(SECOND, body=bytes(1233)),
                                 datagram(FIRST, True, body=bytes(1233)), datagram(FIRST, hops=1),
                                 datagram(FIRST, ext=b"\x11" + bytes(7)), A[:20] + b"\x2c" + A[21:],
                                 A[:60] + bytes(2) + A[62:], A[:-1] + b"!", A[:-1], A + b"x",
                                 A[:58] + b"\0\x08" + A[60:], datagram(SECOND, tags=(0x8100,) * 3))):
            with self.subTest(case=i), self.assertRaises(ValueError):
                self.check(A, B, RA, RB, bad)
        with self.assertRaises(ValueError):
            verify(BytesIO(capture(A, B).getvalue() + b"x"), HOST, FIRST, SECOND)

    def test_addresses(self):
        for invalid in (FIRST, IPv6Address("fd00:3::4"), IPv6Address("fe80::4"),
                        IPv6Address("fd00:2::"), IPv6Address("fd00:2::4%en0")):
            with self.assertRaisesRegex(ValueError, "expected"):
                verify(capture(A, B), HOST, FIRST, invalid)

    def test_gateway_counts(self):
        result = verify(capture(ARP, *SPLIT, via(A, GW_B), via(RB, GW_A, True)),
                        HOST, FIRST, SECOND, macs=MACS)
        self.assertEqual(result["gateways"], {
            "a": {"always_on": {"outbound": 1, "inbound": 0}, "sleepy": {"outbound": 1, "inbound": 1}},
            "b": {"always_on": {"outbound": 1, "inbound": 1}, "sleepy": {"outbound": 0, "inbound": 1}}})
        self.assertEqual(result["always_on"], dict(outbound=2, inbound=1))
        self.assertNotIn("gateways", self.check(*SPLIT))

    def test_expected_path(self):
        def check(frames, path=("a", "b"), macs=MACS):
            return verify(capture(*frames), HOST, FIRST, SECOND, macs=macs, expect_path=path)

        check(SPLIT)
        check((via(A, GW_B), via(B, GW_B), *SPLIT[2:]), ("b", "b"))
        for frames in (SPLIT[:-1], (*SPLIT, via(A, GW_B)), (*SPLIT, via(RB, GW_A, True)),
                       (*SPLIT, via(A, bytes(6))), (*SPLIT, via(RA, GW_B)),
                       (*SPLIT, GW_B + GW_A + A[12:]), (*SPLIT, GW_A + GW_B + RA[12:])):
            with self.assertRaises(ValueError):
                check(frames)
        for path in (("b", "a"), ("a", "a"), ("a", "c"), ("a",)):
            with self.assertRaises(ValueError):
                check(SPLIT, path)
        for macs in (None, MACS[:2], (*MACS[:2], MACS[1]), ("00:00:00:00:00:00", *MACS[1:]),
                     (*MACS[:2], "33:33:00:00:00:01"), (*MACS[:2], "bad-address")):
            with self.assertRaises(ValueError):
                check(SPLIT, macs=macs)

    def test_gateway_vlan(self):
        def tagged(frame, outer=8, inner=9):
            return (frame[:12] + b"\x88\xa8" + outer.to_bytes(2, "big") +
                    b"\x81\x00" + inner.to_bytes(2, "big") + frame[12:])

        frames = [tagged(f) for f in SPLIT]
        verify(capture(*frames, tagged(SPLIT[0], 0xe008, 0x1009)), HOST, FIRST, SECOND,
               macs=MACS, expect_path=("a", "b"))
        for bad in (A, tagged(A, 7), tagged(A, 8, 10), tagged(A, 8, 4095)):
            with self.assertRaisesRegex(ValueError, "VLAN"):
                verify(capture(*frames, bad), HOST, FIRST, SECOND, macs=MACS)

    def test_cli_privacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "private-marker.pcap"
            path.write_bytes(capture(*SPLIT).getvalue())
            cmd = [sys.executable, str(TOOLS / "matter_ports.py"), str(path), str(HOST), str(FIRST), str(SECOND)]
            for args, passed in ((cmd, True), (cmd + ["--require-return"], True),
                                 (cmd + ["--macs", *MACS, "--expect-path", "a", "b"], True),
                                 (cmd + ["--macs", *MACS, "--expect-path", "b", "b"], False),
                                 (cmd + ["--macs", *MACS[:2], "private-marker"], False),
                                 (cmd + ["--expect-path", "a", "b"], False),
                                 (cmd[:-1] + ["private-marker"], False), (cmd + ["private-marker"], False)):
                result = subprocess.run(args, capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, passed)
                if passed:
                    self.assertEqual(json.loads(result.stdout)["controller_port"], PORT)
                for marker in ("private-marker", str(HOST), str(FIRST), str(SECOND), *MACS):
                    self.assertNotIn(marker, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
