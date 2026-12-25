"""Offline checks for the bounded echo queue history decoder."""

import json
from pathlib import Path
import subprocess
import sys
import unittest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from echo_queue import decode

RING = None
if __name__ == "__main__" and sys.argv[1:2] == ["--ring"]:
    RING = Path(sys.argv[2]).resolve()
    del sys.argv[1:3]


def report(*events, total=None):
    if total is None:
        total = len(events)
    entries = "".join(f"{seq:04x}{tick:08x}{stage}" for seq, tick, stage in events)
    return f"echo_queue total={total} entries={entries or '-'}"


def cli(data):
    return subprocess.run([sys.executable, "-B", TOOLS / "echo_queue.py"],
                          input=data, capture_output=True)


class QueueHistory(unittest.TestCase):
    @unittest.skipUnless(RING, "supply --ring for the compiled firmware test")
    def test_firmware_ring(self):
        empty, wrapped, saturated = subprocess.check_output([RING], text=True).splitlines()
        self.assertEqual(empty, report())
        events = [((65527 + i // 2) % 65536, (2**32 - 17 + i) % 2**32, "eq"[i % 2])
                  for i in range(34)]
        self.assertEqual(wrapped, report(*events[2:], total=34))
        self.assertEqual([row["submission_ms"] for row in decode(wrapped)["sequences"]], [1] * 16)
        self.assertEqual(saturated, report(*events[4:], (42, 16, "w"), (42, 16, "d"), total=2**32 - 1))
        self.assertTrue(decode(saturated)["saturated"])

    def test_empty(self):
        self.assertEqual(decode(report()), dict(diagnostic_only=True, total=0, retained=0,
                         truncated=False, saturated=False, sequences=[]))

    def test_interleaved_rollover(self):
        line = report((65535, 0xfffffff0, "w"), (0, 2, "e"), (0, 2, "q"), (65535, 4, "q"))
        result = cli((line + "\r\n").encode())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["sequences"], [
            dict(seq="ffff", stages=["w", "q"], submission_ms=20),
            dict(seq="0000", stages=["e", "q"], submission_ms=0),
        ])

    def test_ambiguous_or_no_submission(self):
        for codes in ("e", "q", "w", "qe", "wqeq", "eeq", "eqq", "aq", "ed", "wx", "uapf"):
            with self.subTest(codes=codes):
                rows = decode(report(*[(1, i, c) for i, c in enumerate(codes)]))["sequences"]
                self.assertEqual(rows, [dict(seq="0001", stages=list(codes), submission_ms=None)])

    def test_clock_order(self):
        for end, expected in ((0x80000000, 0x7fffffff), (0x80000001, None), (0, None)):
            row = decode(report((1, 1, "e"), (1, end, "q")))["sequences"][0]
            self.assertEqual(row["submission_ms"], expected)
        line = report((1, 10, "e"), (2, 9, "e"), (1, 12, "q"), (2, 14, "q"))
        self.assertEqual([r["submission_ms"] for r in decode(line)["sequences"]], [None, 5])

    def test_window(self):
        events = [(1, 0, "q")] + [(2, 0, "f")] * 29 + [(3, 1, "e"), (3, 2, "q")]
        for total in (32, 33, 0xffffffff):
            snapshot = decode(report(*events, total=total) + "\n")
            self.assertEqual(snapshot["total"], total)
            self.assertEqual(snapshot["retained"], 32)
            self.assertEqual(snapshot["saturated"], total == 0xffffffff)
            self.assertEqual(snapshot["truncated"], total > 32)
            self.assertEqual([r["submission_ms"] for r in snapshot["sequences"]], [None, None, 1])

    def test_invalid(self):
        entry = (1, 1, "e")
        line = report(entry)
        for bad in ("", report(total=1), report(entry, total=0), report(entry, total=2),
                    report(*([entry] * 31), total=33), report(*([entry] * 33)),
                    report(*([entry] * 32), total=1 << 32), report(entry, total="01"),
                    line[:-1], line + "x", line[:-1] + "z", line[:-1] + "Q",
                    line.replace("0001", "000A"), line.replace("0001", "000g"),
                    line + " ", line + "\r", line + "\n\n", line + "\n" + line):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                decode(bad)

    def test_cli_rejects_unexpected_input(self):
        for data in (b"\xff", b"z" * 1000, (report() + "\n" + report()).encode()):
            result = cli(data)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, b"")
            self.assertNotIn(data, result.stderr)


if __name__ == "__main__":
    unittest.main()
