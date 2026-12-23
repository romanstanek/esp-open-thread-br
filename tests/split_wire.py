"""Synthetic LAN evidence for two independent mDNS responders."""
from io import BytesIO
from ipaddress import IPv6Address
from pathlib import Path
from struct import pack
import subprocess
import sys
import tempfile
import unittest

from test_mdns_pcap import frame, header, record

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from split_wire import verify
from mdns_wire import AAAA, PTR, SRV, TXT

TYPE = "_demo._udp"
LEFT = ("fe80::1", "desk", "left", "12345", "v=1", "fd31:42:1::1")
RIGHT = ("fe80::2", "lamp", "right", "12346", "v=2", "fd31:42:1::2")
ROUTERS = (LEFT, RIGHT)


def label(text):
    data = text.encode()
    return bytes([len(data)]) + data


def publication(router, indices=(0, 1, 2, 3), ttl=60, flags=0x8400, src=None, dst="ff02::fb", second=100):
    source, instance, host, port, txt, address = router
    service = b"\x05_DEMO\x04_udp\x05local\0"
    name = label(instance) + service
    target = label(host) + b"\x05local\0"
    answers = [(service, PTR, name), (name, SRV, pack("!3H", 0, 0, int(port)) + target),
               (name, TXT, label(txt)), (target, AAAA, IPv6Address(address).packed)]
    dns = pack("!6H", 0, flags, 0, 1, 0, len(indices) - 1)
    for i in indices:
        owner, kind, value = answers[i]
        dns += owner + pack("!HHIH", kind, 1, ttl, len(value)) + value
    return record(frame(dns, IPv6Address(src or source), IPv6Address(dst)), sec=second)


def capture(*items):
    return BytesIO(header() + b"".join(items))


class Split(unittest.TestCase):
    def test_complete(self):
        raw = capture(publication(LEFT, (0, 1)), publication(RIGHT), publication(LEFT, (2, 3)), publication(RIGHT))
        self.assertEqual(verify(raw, TYPE, ROUTERS), 2)

    def test_missing_or_borrowed(self):
        for i in range(4):
            partial = publication(RIGHT, tuple(j for j in range(4) if j != i))
            for extra in (b"", publication(RIGHT, (i,), src=LEFT[0]), publication(RIGHT, (i,), flags=0),
                          publication(RIGHT, (i,), dst="fe80::3"), publication(RIGHT, (i,), ttl=0)):
                with self.subTest(field=i), self.assertRaises(ValueError):
                    verify(capture(publication(LEFT), partial, extra), TYPE, ROUTERS)

    def test_identity_and_values(self):
        for i, value in enumerate((LEFT[0], "DESK", "LEFT", "5555", "V=2", "fd00::44")):
            changed = RIGHT[:i] + (value,) + RIGHT[i+1:]
            with self.subTest(field=i), self.assertRaises(ValueError):
                verify(capture(publication(LEFT), publication(RIGHT)), TYPE, (LEFT, changed))
        for routers in ((LEFT,), (*ROUTERS, LEFT)):
            with self.assertRaises(ValueError):
                verify(capture(publication(LEFT), publication(RIGHT)), TYPE, routers)

    def test_conflict_withdrawal_and_expiry(self):
        for extra in (publication(RIGHT, src="fe80::3"), publication(LEFT, (0,), ttl=0),
                      publication((*RIGHT[:3], "2222", *RIGHT[4:])), publication(RIGHT, second=160), b"x"):
            with self.assertRaises(ValueError):
                verify(capture(publication(LEFT), publication(RIGHT), extra), TYPE, ROUTERS)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "lan.pcap"
            path.write_bytes(capture(publication(LEFT), publication(RIGHT)).getvalue())
            cmd = [sys.executable, str(TOOLS / "split_wire.py"), str(path), TYPE, "--router", *LEFT, "--router", *RIGHT]
            self.assertIn("PASS", subprocess.check_output(cmd, text=True))
            cmd[-2] = "private-marker"
            result = subprocess.run(cmd, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("private-marker", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
