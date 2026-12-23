"""Synthetic tap and client evidence for an isolated discovered UDP endpoint."""
from io import StringIO
from struct import pack, unpack
import json
import unittest

from pathlib import Path
from runpy import run_path

dns = run_path(str(Path(__file__).with_name("split_wire.py")))
udp_fixture = run_path(str(Path(__file__).with_name("matter_ports.py")))
capture, publication = dns["capture"], dns["publication"]
HOST, FIRST, PORT, datagram, record = (udp_fixture[k] for k in ("HOST", "FIRST", "PORT", "datagram", "record"))
from discovered_wire import verify

ROUTER = ("fe80::1", "desk", "left", "5540", "v=2", str(FIRST))
NONCE = "OBR1-" + "a" * 32 + "-1"


NS = 10**9


def log():
    return [dict(event="start", monotonic_ns=0, count=1, timeout=30, port=PORT, host=str(HOST), peer=str(FIRST), service=5540),
            dict(event="sent", monotonic_ns=NS, seq=1, nonce=NONCE),
            dict(event="echo", monotonic_ns=2*NS, elapsed_ms=1000, seq=1),
            dict(event="window_end", monotonic_ns=31*NS, seq=1),
            dict(event="complete", monotonic_ns=31*NS, sent=1, echo=1, wrong_source=0, wrong_payload=0, stale=0, timeout=0, duplicate=0)]


def udp(sec, reverse=False, nonce=NONCE, port=PORT):
    return record(datagram(FIRST, reverse, port, nonce.encode()), sec=sec)


def tagged(item, inner=42, outer=None):
    sec, frac = unpack("<II", item[:8])
    tags = b"" if outer is None else pack("!HH", 0x88a8, outer)
    return record(item[16:28] + tags + pack("!HH", 0x8100, inner) + item[28:], sec=sec, frac=frac)


PUB, REQUEST, REPLY = publication(ROUTER), udp(101), udp(102, True)


class Discovered(unittest.TestCase):
    def check(self, *frames, rows=None):
        evidence = StringIO("".join(json.dumps(dict(row, time_ns=1+row.get("monotonic_ns", 0))) + "\n"
                                    for row in (log() if rows is None else rows)))
        return verify(capture(*frames), evidence, ROUTER[0], ROUTER[1], ROUTER[2], ROUTER[4])

    def test_good(self):
        self.assertEqual(self.check(PUB, REQUEST, REPLY), 1)
        self.assertEqual(self.check(publication(ROUTER, (0, 1)), publication(ROUTER, (2, 3)), REQUEST, REPLY), 1)
        rows = log()
        other = NONCE.replace("a", "b")[:-1] + "2"
        rows[0]["count"] = rows[-1]["sent"] = rows[-1]["echo"] = 2
        rows[-1]["monotonic_ns"] = 62*NS
        rows[4:4] = [dict(event="sent", monotonic_ns=32*NS, seq=2, nonce=other),
                     dict(event="echo", monotonic_ns=33*NS, elapsed_ms=1000, seq=2),
                     dict(event="window_end", monotonic_ns=62*NS, seq=2)]
        self.assertEqual(self.check(PUB, REQUEST, REPLY, udp(132, nonce=other), udp(133, True, other), rows=rows), 2)
        with self.assertRaises(ValueError):
            self.check(PUB, REQUEST, REPLY, udp(161, nonce=other), udp(162, True, other), rows=rows)

    def test_discovery(self):
        for prefix in [(), (publication(ROUTER, (0, 1, 2)),), (publication(ROUTER, ttl=1),),
                       (publication(ROUTER, second=101),), (PUB, publication(ROUTER, ttl=0)),
                       (publication(ROUTER, flags=0),), (publication(ROUTER, src="fe80::2"),),
                       (publication((*ROUTER[:3], "12345", *ROUTER[4:])),),
                       (publication((*ROUTER[:4], "v=1", str(FIRST))),),
                       (publication((*ROUTER[:5], "fd00:2::4")),)]:
            with self.assertRaises(ValueError):
                self.check(*prefix, REQUEST, REPLY)

    def test_tied_lifetimes(self):
        self.assertEqual(self.check(PUB, PUB, REQUEST, REPLY), 1)
        for index in range(4):
            for ttl in (0, 1):
                changed = publication(ROUTER, (index,), ttl=ttl)
                for pair in ((changed, PUB), (PUB, changed)):
                    with self.assertRaisesRegex(ValueError, "conflicting lifetimes"):
                        self.check(*pair, REQUEST, REPLY)
        self.assertEqual(self.check(publication(ROUTER, second=99, ttl=0),
                                    PUB, REQUEST, REPLY), 1)

    def test_tied_goodbye(self):
        goodbye = publication(ROUTER, (2,), second=101, ttl=0)
        for pair in ((goodbye, REQUEST), (REQUEST, goodbye)):
            with self.assertRaisesRegex(ValueError, "tied"):
                self.check(PUB, *pair, REPLY)

    def test_vlan_stack(self):
        for outer in (None, 24):
            pub, req, reply = (tagged(item, outer=outer) for item in (PUB, REQUEST, REPLY))
            self.assertEqual(self.check(pub, req, tagged(REPLY, 0xe02a, outer)), 1)
            for bad in ((PUB, req, reply), (pub, REQUEST, reply), (pub, req, tagged(REPLY, 43, outer)),
                        (tagged(PUB, outer=25), req, reply)):
                with self.assertRaisesRegex(ValueError, "VLAN"):
                    self.check(*bad)
        with self.assertRaises(ValueError):
            self.check(*(tagged(item, 4095) for item in (PUB, REQUEST, REPLY)))

    def test_windows(self):
        for index, changes in ((2, dict(monotonic_ns=31*NS, elapsed_ms=30000)),
                               (2, dict(elapsed_ms=2000)), (3, dict(monotonic_ns=31*NS-1)),
                               (3, dict(seq=2)), (3, dict(event="complete"))):
            rows = log()
            rows[index].update(changes)
            with self.assertRaises(ValueError):
                self.check(PUB, REQUEST, REPLY, rows=rows)
        rows = log()
        del rows[2]["monotonic_ns"]
        with self.assertRaises(ValueError):
            self.check(PUB, REQUEST, REPLY, rows=rows)

    def test_replies(self):
        for pair in [(REQUEST,), (REPLY,), (REQUEST, REPLY, REPLY), (REQUEST, REQUEST, REPLY),
                     (REQUEST, udp(102, True, "other")), (REQUEST, udp(102, True, port=5000)),
                     (REQUEST, udp(131, True)), (REQUEST, REPLY[:-1] + b"!"), (REQUEST, REPLY, b"x")]:
            with self.assertRaises(ValueError):
                self.check(PUB, *pair)

    def test_incomplete_log(self):
        rows = log()
        rows[-1]["duplicate"] = 1
        for bad in ([], rows[:-1], rows, log()[:2]+log()[3:]):
            with self.assertRaises(ValueError):
                self.check(PUB, REQUEST, REPLY, rows=bad)


if __name__ == "__main__":
    unittest.main()
