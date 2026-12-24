"""Synthetic UDP exchanges bound to the survivor's live multicast records."""
from io import StringIO
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from runpy import run_path
import unittest

gap = run_path(str(Path(__file__).with_name("discovery_gap.py")))
BASE, NEW, OLD, UPDATE, RETURN, SECOND, check, publication = (
    gap[k] for k in ("BASE", "NEW", "OLD", "UPDATE", "RETURN", "SECOND", "check", "publication"))
log, udp, tagged, NONCE = (gap["fixtures"][k] for k in ("log", "udp", "tagged", "NONCE"))
NEXT = "OBR1-" + "b" * 32 + "-2"
PAIR = udp(131), udp(132, True)
SECOND_PAIR = udp(162, nonce=NEXT), udp(163, True, NEXT)
ORIGINAL = (*OLD[:3], "12347", *OLD[4:])
EDIT = dict(port=12347, updated_port=5540, updated_txt="v=2")


def evidence(count=1, peer=None):
    rows = log()
    if peer:
        rows[0]["peer"] = peer
    if count == 2:
        rows[0]["count"] = rows[-1]["sent"] = rows[-1]["echo"] = 2
        rows[-1]["monotonic_ns"] = 62 * SECOND
        rows[4:4] = [dict(event="sent", monotonic_ns=32 * SECOND, seq=2, nonce=NEXT),
                     dict(event="echo", monotonic_ns=33 * SECOND, elapsed_ms=1000, seq=2),
                     dict(event="window_end", monotonic_ns=62 * SECOND, seq=2)]
    # The tap and client need not have the same wall clock.
    return StringIO("".join(json.dumps(dict(row, time_ns=1 + row["monotonic_ns"])) + "\n" for row in rows))


def replay(*packets, count=1, peer=None, **options):
    return check(*packets, echo_log=evidence(count, peer), **options)["echo"]


def routed(pair, outbound=RETURN, inbound=RETURN, client=b"\x02\0\0\0\0\x44"):
    # Classic pcap record header, followed by Ethernet destination/source.
    req, reply = pair
    return (req[:16] + outbound[22:28] + client + req[28:],
            reply[:16] + client + inbound[22:28] + reply[28:])


class Echo(unittest.TestCase):
    def test_survivor_path(self):
        first = routed(PAIR)
        rows = (BASE, RETURN, *first, *routed(SECOND_PAIR))
        result = replay(*(tagged(row) for row in rows), count=2, require_survivor=True)
        self.assertTrue(result["survivor_mac_checked"])
        self.assertEqual(result["publication_to_request_ns"], SECOND)
        for change in (dict(outbound=BASE), dict(inbound=BASE), dict(client=BASE[22:28]),
                       dict(client=RETURN[22:28]), dict(client=b"\0"*6),
                       dict(client=b"\x02\0\0\0\0\x45")):
            altered = routed(SECOND_PAIR, **change)
            self.assertFalse(replay(BASE, RETURN, *first, *altered, count=2)["survivor_mac_checked"])
            with self.assertRaises(ValueError):
                replay(BASE, RETURN, *first, *altered, count=2, require_survivor=True)
        with self.assertRaises(ValueError):
            check(BASE, RETURN, require_survivor=True)

    def test_private_cli(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "private-marker.pcap"
            log = path.with_suffix(".jsonl")
            log.write_text(evidence().getvalue())
            tool = Path(__file__).resolve().parents[1] / "tools/discovery_gap.py"
            cmd = [sys.executable, "-B", str(tool), str(path), str(gap["FAULT"]), *gap["ARGS"],
                   "--echo-log", str(log), "--require-survivor"]
            for inbound in (RETURN, BASE):
                path.write_bytes(gap["capture"](BASE, RETURN, *routed(PAIR, inbound=inbound)).getvalue())
                run = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual(run.returncode, 0 if inbound == RETURN else 2, run.stderr)
                if not run.returncode:
                    self.assertTrue(json.loads(run.stdout)["echo"]["survivor_mac_checked"])
                for marker in ("private-marker", NONCE, *gap["ARGS"]):
                    self.assertNotIn(marker, run.stdout + run.stderr)

    def test_live(self):
        for result in (replay(BASE, RETURN, *PAIR),
                       replay(BASE, publication(UPDATE, second=130), *PAIR, updated_txt="v=2"),
                       replay(publication(ORIGINAL), RETURN, *PAIR, port=12347, updated_port=5540)):
            self.assertEqual(result["count"], 1)
            self.assertEqual(result["first_request_ns"], 21 * SECOND)
            self.assertEqual(result["first_reply_ns"], 22 * SECOND)
            self.assertEqual(result["first_rtt_ns"], SECOND)
            self.assertNotIn(NONCE, json.dumps(result))

    def test_edit(self):
        base = publication(ORIGINAL)
        original = publication((NEW[0], *ORIGINAL[1:]), second=115)
        srv = publication(UPDATE, (1,), second=120)
        txt = publication(UPDATE, (2,), second=125)
        goodbye = publication((NEW[0], *ORIGINAL[1:]), (1, 2), ttl=0, second=130)
        self.assertEqual(replay(base, original, srv, txt, goodbye, *PAIR, **EDIT)["count"], 1)
        # A later complete publication cannot rescue an earlier request.
        for partial in ((), (srv,), (txt,)):
            with self.subTest(partial=len(partial)), self.assertRaises(ValueError):
                replay(base, original, *partial, *PAIR, publication(UPDATE, second=135), **EDIT)
        with self.assertRaises(ValueError):
            replay(BASE, RETURN, *PAIR, updated_txt="v=2")
        with self.assertRaises(ValueError):
            replay(BASE, publication(gap["EDIT"], second=130), *PAIR, **gap["CHANGES"])

    def test_time_order(self):
        for sec in (105, 110, 115):
            with self.subTest(sec=sec), self.assertRaises(ValueError):
                replay(BASE, udp(sec), udp(sec + 1, True), RETURN)
        for ttl in (0, 60):
            change = publication(NEW, (3,), second=131, ttl=ttl)
            for tied in ((change, PAIR[0]), (PAIR[0], change)):
                with self.assertRaises(ValueError):
                    replay(BASE, RETURN, *tied, PAIR[1])

    def test_each_request(self):
        self.assertEqual(replay(BASE, RETURN, *PAIR, *SECOND_PAIR, count=2)["count"], 2)
        for kind in range(4):
            for stamp, ttl in ((140, 0), (140, 22)):
                change = publication(NEW, (kind,), second=stamp, ttl=ttl)
                with self.subTest(kind=kind, ttl=ttl), self.assertRaises(ValueError):
                    replay(BASE, RETURN, *PAIR, change, *SECOND_PAIR, count=2)
            # A fresh answer for just the expired record makes the next request eligible.
            self.assertEqual(replay(BASE, RETURN, *PAIR, publication(NEW, (kind,), second=140, ttl=1),
                                    publication(NEW, (kind,), second=161), *SECOND_PAIR, count=2)["count"], 2)

    def test_endpoint_and_capture(self):
        # Matching log and datagrams alone cannot establish that the new
        # AAAA selected the responding endpoint.
        prior = (*OLD[:-1], gap["RENUMBERED"][-1])
        result = gap["report"](gap["capture"](publication(prior), RETURN, *PAIR), gap["FAULT"],
                               *gap["ARGS"][:-1], prior[-1], new_peer=NEW[-1], echo_log=evidence())
        self.assertEqual(result["echo"]["count"], 1)
        for packets in ((), PAIR[:1], (*PAIR, PAIR[1]), (PAIR[0], udp(132, True, NEXT)),
                        (PAIR[0], tagged(PAIR[1])), (PAIR[0], udp(161, True))):
            with self.assertRaises(ValueError):
                replay(BASE, RETURN, *packets)
        with self.assertRaises(ValueError):
            replay(BASE, RETURN, *PAIR, peer="fd00:2::4")
        with self.assertRaises(ValueError):
            replay(BASE, publication(gap["RENUMBERED"], second=130), *PAIR,
                   new_peer=gap["RENUMBERED"][-1])


if __name__ == "__main__":
    unittest.main()
