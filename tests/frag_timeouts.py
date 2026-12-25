"""Offline checks for fragment timeout history and private interval matching."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from frag_timeouts import Event, Snapshot, decode, delta, summarize

MAX = (1 << 32) - 1
REQUEST = "rffffffffabcd000000000030"
REPLY = "p00000001abcd0001ffff04f8"


def report(*events, total=None):
    count = len(events) if total is None else total
    return f"frag_timeouts total={count} entries={''.join(events) or '-'}"


def cli(data, before=None):
    with tempfile.TemporaryDirectory() as directory:
        command = [sys.executable, "-B", TOOLS / "frag_timeouts.py"]
        if before is not None:
            path = Path(directory) / "before"
            path.write_bytes(before)
            command.extend(["--before", path])
        return subprocess.run(command, input=data, capture_output=True)


class Timeouts(unittest.TestCase):
    def test_decode_with_wrap_and_boundaries(self):
        self.assertEqual(decode(report()), Snapshot(0, ()))
        for ending in ("", "\n", "\r\n"):
            sample = decode(report(REQUEST, REPLY) + ending)
            self.assertEqual(sample, Snapshot(2, (Event("r", MAX, 0xabcd, 0, 0, 48),
                                                   Event("p", 1, 0xabcd, 1, 65535, 1272))))
        self.assertEqual(delta(decode(report()), sample), sample.entries)
        self.assertEqual(delta(sample, sample), ())

    def test_sliding_history(self):
        events = [f"r{i:08x}abcd000000000070" for i in range(19)]
        for start in (0, 3, 8, 10):
            before = decode(report(*events[max(0, start-8):start], total=start))
            for count in range(9):
                end = start + count
                after = decode(report(*events[max(0, end-8):end], total=end))
                self.assertEqual([e.boot_ms for e in delta(before, after)], list(range(start, end)))

    def test_reject_incomplete_or_changed(self):
        full = (REQUEST,) * 8
        for before, after in ((report(REQUEST), report()), (report(), report(*full, total=9)),
                              (report(*full, total=MAX-1), report(*full, total=MAX)),
                              (report(*full, total=MAX), report(*full, total=MAX)),
                              (report(REQUEST), report(REPLY)), (report(REQUEST), report(REPLY, REQUEST)),
                              (report(*full), report(REPLY, *full[1:], total=15))):
            with self.subTest(before=before, after=after), self.assertRaises(ValueError):
                delta(decode(before), decode(after))

    def test_malformed(self):
        line = report(REQUEST)
        for bad in ("", line + " ", line + "\r", line + "\n\n", line + "\n" + line,
                    report(total=1), report(REQUEST, total="01"), report(REQUEST, total=0),
                    report(REQUEST, total=2), report(*([REQUEST]*9)), report(*([REQUEST]*7), total=9),
                    report(*([REQUEST]*8), total=MAX+1), line[:-1], line + "0", line.upper(),
                    report("x" + REQUEST[1:]), report(REQUEST.replace("abcd", "Abcd")),
                    report(REPLY.replace("ffff", "zzzz")), line[:-4] + "0028", line[:-4] + "0031",
                    line[:-4] + "04ff", line[:-4] + "0500"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                decode(bad)

    def test_cli_aggregate_only(self):
        line = report(REQUEST, REQUEST, REPLY, REQUEST[:-4] + "0070")
        result = cli((line + "\r\n").encode(), report(REQUEST).encode())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), dict(
            diagnostic_only=True, scope="delta", total=4, saturated=False, retained=4, truncated=False,
            request=dict(count=2, offsets={"48": 1, "112": 1}), reply=dict(count=1, offsets={"1272": 1})))
        saturated = report(*([REQUEST]*8), total=MAX)
        result = cli((saturated + "\r\n").encode())
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(result.stdout)
        self.assertTrue(summary["truncated"] and summary["saturated"])
        self.assertEqual(summary["scope"], "retained")
        self.assertEqual(summary["request"], dict(count=8, offsets={"48": 8}))
        self.assertEqual(summarize(decode(report()))["reply"], dict(count=0, offsets={}))

    def test_cli_rejects_without_echo(self):
        line = report(REQUEST).encode()
        for data, before in ((line + b"\xff", None), (line + b"x"*500, None),
                             (line, line + b"\r"), (line, report(REPLY).encode())):
            result = cli(data, before)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, b"")
            self.assertNotIn(b"abcd", result.stderr)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--ring":
        result = subprocess.run([sys.argv[2]], text=True, check=True, capture_output=True)
        actual = [decode(line) for line in result.stdout.splitlines()]
        def window(start):
            return tuple(Event("p" if i % 2 else "r", (i - 6) & MAX, 0xabcd,
                               (0xfffa + i) & 65535, 0x1234 + i, 1272 if i % 2 else 48)
                         for i in range(start, start + 8))
        if actual != [Snapshot(0, ()), Snapshot(10, window(2)), Snapshot(MAX, window(4))]:
            raise ValueError("unexpected firmware fragment history")
        del sys.argv[1:]
    unittest.main()
