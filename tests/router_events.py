"""Offline validation of the optional router neighbor event ring."""
from pathlib import Path
import sys
import unittest

from soak_fixtures import record

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from endurance import snapshots, summarize
from soak_echo import peer_events


def sample(i, count=None, log="-"):
    extra = (" mac_counters=unavailable rcp_timeout=0 rcp_reset=0 rcp_restore=0 spinel_parse=0"
             " echo32_req=0 echo32_reply=0 req_seq=- reply_seq=- req_ms=- reply_ms=-")
    if count is not None:
        extra += f" router_events={count} router_log={log}"
    return record("mp10", i).replace(" sample_s=", extra + " sample_s=")


def replay(text, expected=None):
    return summarize(text.splitlines(), 1, 900, expected_router_events=expected)


class RouterEvents(unittest.TestCase):
    def test_peer_interval(self):
        start = (1 << 32) // 1000
        first = dict(t=start, code=1, router_events=0, router_log=[])
        last = dict(first, t=start+300, router_events=3,
                    router_log=["-0affffffff", "+0b00000000", "+0a00000001"])
        def changes(**updates):
            return peer_events([first, dict(last, **updates)], 0, 10, 330)

        self.assertEqual(changes(), [dict(change="removed", offset_ms=295),
                                     dict(change="added", offset_ms=297)])
        self.assertEqual(changes(router_events=0, router_log=[]), [])
        self.assertIsNone(changes(router_events=9, router_log=["+0a00000001"]*8))
        self.assertIsNone(changes(router_log=last["router_log"][::-1]))
        self.assertIsNone(changes(t=start+350))
        self.assertIsNone(changes(code=2))
        self.assertIsNone(peer_events([first, last], 0, None, 330))

    def test_ring(self):
        entries = ["+00ffffffff", "-3e00000000"] + [f"+01{i:08x}" for i in range(1, 8)]
        first = sample(1, 0)
        second = sample(2, 8, "".join(entries[:8]))
        third = sample(3, 9, "".join(entries[1:]))
        text = first + second + third
        a, b, c = snapshots(text.splitlines())
        self.assertEqual((a["router_events"], a["router_log"]), (0, []))
        self.assertEqual(b["router_log"], entries[:8])
        self.assertEqual((c["router_events"], c["router_log"]), (9, entries[1:]))
        replay(text + sample(4, 2**32 - 1, "".join(entries[:8])), True)
        with self.assertRaisesRegex(ValueError, "history changed"):
            replay(text.replace("-3e00000000", "-3e00000001", 1))
        with self.assertRaisesRegex(ValueError, "count decreased"):
            replay(second + sample(3, 0))
        self.assertIn("boot_discontinuity", replay(second + first)["issues"])

    def test_layout(self):
        old, new = sample(1), sample(2, 0)
        replay(old, False)
        for text, expected in ((old, True), (new, False)):
            with self.assertRaisesRegex(ValueError, "router events disagree with image"):
                replay(text, expected)
        with self.assertRaisesRegex(ValueError, "mixed router event formats"):
            replay(old + new)
        for bad in (" router_events=0", " router_log=-", " req_ms=- reply_ms=-", " reply_ms=-"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                replay(new.replace(bad, ""))

    def test_invalid(self):
        valid = "+0100000001"
        for count, log in ((0, valid), (1, "-"), (2, valid), (9, valid*9), (2**32, valid*8),
                           (-1, "-"), (1, "+3f00000000"), (1, "+0A00000000"), (1, "+010000000F"),
                           (1, "x0100000000"), (1, valid[1:]), (1, valid + "0")):
            with self.subTest(count=count, log=log), self.assertRaises(ValueError):
                replay(sample(1, count, log))

    def test_unavailable(self):
        missing = sample(2).partition("ot_buffers")[0] + "ot_status state=unavailable reason=lock_timeout sample_s=1800\n"
        text = sample(1, 1, "+0100000001") + missing + sample(3, 1, "-0100000001")
        with self.assertRaisesRegex(ValueError, "history changed"):
            replay(text, True)


if __name__ == "__main__":
    unittest.main()
