"""Replay optional BTMF echo reply attempts with and without retained history."""
from pathlib import Path
import tempfile
import unittest

from router_events import sample
from soak_fixtures import add_echo_history
from endurance import echo_outcome_layout, snapshots, summarize


def record(i, count, log="-"):
    fields = f" echo32_attempts={count} echo32_outcomes={log}"
    return sample(i, 0).replace(" sample_s=", fields + " sample_s=")


def replay(text, expected=None):
    return summarize(text.splitlines(), 1, 900, expected_echo_outcomes=expected)


class EchoOutcomes(unittest.TestCase):
    def test_ring(self):
        entries = [f"{(0xfffe+i) % 65536:04x}{'sapfq'[i%5]}" for i in range(17)]
        empty = record(1, 0)
        full = record(2, 16, "".join(entries[:16]))
        rotated = record(3, 17, "".join(entries[1:]))
        text = empty + full + rotated
        a, b, c = snapshots(text.splitlines())
        self.assertEqual((a["echo32_attempts"], a["echo32_outcomes"]), (0, []))
        self.assertEqual(b["echo32_outcomes"], entries[:16])
        self.assertEqual((c["echo32_attempts"], c["echo32_outcomes"]), (17, entries[1:]))
        replay(text + record(4, 2**32 - 1, "aaaaf"*16), True)
        for bad in ("ffffq", "fffaa"):
            with self.assertRaisesRegex(ValueError, "echo outcome history changed"):
                replay(full + rotated.replace("ffffa", bad))
        with self.assertRaisesRegex(ValueError, "echo outcome count decreased"):
            replay(full + record(3, 0))
        self.assertIn("boot_discontinuity", replay(full + empty)["issues"])

    def test_unavailable(self):
        gap = sample(2).partition("ot_buffers")[0] + "ot_status state=unavailable reason=lock_timeout sample_s=1800\n"
        with self.assertRaisesRegex(ValueError, "echo outcome history changed"):
            replay(record(1, 1, "0000q") + gap + record(3, 1, "0000s"), True)

    def test_layout(self):
        old, new = sample(1, 0), record(2, 0)
        replay(old, False)
        for text, expected in ((old, True), (new, False)):
            with self.assertRaisesRegex(ValueError, "echo outcomes disagree with image"):
                replay(text, expected)
        with self.assertRaisesRegex(ValueError, "mixed echo outcome formats"):
            replay(old + new)
        for field in (" echo32_attempts=0", " echo32_outcomes=-", " router_events=0 router_log=-"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                replay(new.replace(field, ""))
        with self.assertRaises(ValueError):
            replay(new.replace("echo32_attempts=0 echo32_outcomes=-", "echo32_outcomes=- echo32_attempts=0"))

    def test_markers(self):
        count, ring = b" echo32_attempts=%lu", b" echo32_outcomes="
        self.assertTrue(echo_outcome_layout(count + ring))
        self.assertFalse(echo_outcome_layout(b" router_events=%lu router_log="))
        for marker in (count, ring):
            with self.assertRaisesRegex(ValueError, "incomplete echo outcome markers"):
                echo_outcome_layout(marker)

    def test_fixture(self):
        image = (b"req_seq\0reply_seq\0req_ms\0reply_ms\0 router_events=%lu router_log=\0"
                 b" echo32_attempts=%lu echo32_outcomes=\0")
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "open_br_ping.elf").write_bytes(image)
            row = sample(1).replace(" echo32_req=0 echo32_reply=0 req_seq=- reply_seq=- req_ms=- reply_ms=-", "")
            for count in (0, 16):
                text = add_echo_history(row, root, count=count)
                replay(text, True)
                s = next(snapshots(text.splitlines()))
                self.assertEqual(s["echo32_outcomes"], [f"{seq:04x}q" for seq in s["echo_history"]["req_seq"]])

    def test_invalid(self):
        for count, log in ((0, "0000q"), (1, "-"), (2, "0000q"), (17, "0000q"*17),
                           (2**32, "0000q"*16), (-1, "-"), (1, "000Aq"), (1, "0000Q"),
                           (1, "0000x"), (1, "000q"), (1, "00000q"), (1, "000ga")):
            with self.subTest(count=count, log=log), self.assertRaises(ValueError):
                replay(record(1, count, log))


if __name__ == "__main__":
    unittest.main()
