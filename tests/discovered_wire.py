"""Synthetic tap and client evidence for an isolated discovered UDP endpoint."""
from io import StringIO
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


def log():
    return [dict(event="start", count=1, timeout=30, port=PORT, host=str(HOST), peer=str(FIRST), service=5540),
            dict(event="sent", seq=1, nonce=NONCE), dict(event="echo", seq=1),
            dict(event="complete", sent=1, echo=1, wrong_source=0, wrong_payload=0, stale=0, timeout=0, duplicate=0)]


def udp(sec, reverse=False, nonce=NONCE, port=PORT):
    return record(datagram(FIRST, reverse, port, nonce.encode(), tags=(0x8100,)), sec=sec)


PUB, REQUEST, REPLY = publication(ROUTER), udp(101), udp(102, True)


class Discovered(unittest.TestCase):
    def check(self, *frames, rows=None):
        evidence = StringIO("".join(json.dumps(dict(row, time_ns=i+1)) + "\n"
                                    for i, row in enumerate(log() if rows is None else rows)))
        return verify(capture(*frames), evidence, ROUTER[0], ROUTER[1], ROUTER[2], ROUTER[4])

    def test_good(self):
        self.assertEqual(self.check(PUB, REQUEST, REPLY), 1)
        self.assertEqual(self.check(publication(ROUTER, (0, 1)), publication(ROUTER, (2, 3)), REQUEST, REPLY), 1)
        rows = log()
        other = NONCE.replace("a", "b")[:-1] + "2"
        rows[0]["count"] = rows[-1]["sent"] = rows[-1]["echo"] = 2
        rows[3:3] = [dict(event="sent", seq=2, nonce=other), dict(event="echo", seq=2)]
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
