"""Offline socket and clock tests. Never contact an interface."""
import contextlib
from io import StringIO
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import discovered_udp as client

HOST, PORT, PEER = "fd00:1::2", 5550, "fd00:2::3"


class Trial(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "private-marker"
        self.argv = ["en0", HOST, str(PORT), PEER, str(self.log)]
        self.output, self.errors = StringIO(), StringIO()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stdout(self.output))
        stack.enter_context(contextlib.redirect_stderr(self.errors))
        stack.enter_context(patch.object(sys, "platform", "darwin"))
        self.interface = stack.enter_context(patch.object(socket, "if_nametoindex", return_value=7))
        self.factory = stack.enter_context(patch.object(socket, "socket"))
        self.sock = self.factory.return_value.__enter__.return_value
        self.clock = 0
        stack.enter_context(patch.object(client.time, "monotonic_ns", side_effect=lambda: round(self.clock * 10**9)))
        self.sent = []
        self.sock.sendto.side_effect = self.send
        self.sock.recvfrom.side_effect = self.receive

    def send(self, data, dest):
        self.assertEqual(dest, (PEER, 5540))
        self.sent.append(data)
        return len(data)

    def rows(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def receive(self, size):
        event = next(self.events)
        if isinstance(event, BaseException):
            raise event
        timeout = self.sock.settimeout.call_args.args[0]
        self.assertGreater(timeout, 0)
        if event == "early":
            self.clock += timeout / 2
            raise socket.timeout()
        if event == "timeout":
            self.clock += timeout
            raise socket.timeout()
        self.clock += timeout if event == "late" else 0.1
        data = self.sent[-1]
        if event == "stale":
            data = self.sent[-2]
        elif event == "extra":
            data += b"unexpected"
        elif event == "wrong":
            data = b"private-marker"
        address = HOST if event == "host" else PEER
        port = 5541 if event == "port" else 5540
        self.assertIn(self.sent[-1].decode(), self.log.read_text())
        return data[:size], (address, port, 0, 0)

    def trial(self, events, count=1, passed=False):
        self.events = iter(events)
        status = client.main(self.argv + ["--count", str(count)])
        self.assertEqual(status, 0 if passed else 1)
        for value in [HOST, PEER, "private-marker", "OBR1-"]:
            self.assertNotIn(value, self.output.getvalue() + self.errors.getvalue())
        return json.loads(self.output.getvalue())

    def test_two_clean_windows(self):
        result = self.trial(["ok", "timeout"] * 2, 2, True)
        self.assertTrue(result["complete"])
        self.assertEqual((result["echo"], result["timeout"]), (2, 0))
        self.interface.assert_called_once_with("en0")
        self.factory.assert_called_once_with(socket.AF_INET6, socket.SOCK_DGRAM)
        self.sock.setsockopt.assert_called_once_with(socket.IPPROTO_IPV6, 125, 7)
        self.sock.bind.assert_called_once_with((HOST, PORT))
        self.assertEqual(self.clock, 60)
        self.assertEqual(self.log.stat().st_mode & 0o777, 0o600)
        self.assertEqual(len(set(self.sent)), 2)
        for row, data in zip([r for r in self.rows() if r["event"] == "sent"], self.sent):
            self.assertRegex(row["nonce"], r"^OBR1-[0-9a-f]{32}-[12]$")
            self.assertEqual(row["nonce"].encode(), data)
            self.assertEqual(row["reply"], f"ot udp send {HOST} {PORT} {row['nonce']}")
        self.assertEqual(self.rows()[-1]["event"], "complete")

    def test_full_windows_after_early_timeout(self):
        result = self.trial(["early", "ok", "early", "timeout"], passed=True)
        self.assertEqual(result["echo"], 1)
        start, sent, echo, closed, complete = self.rows()
        self.assertEqual(closed["event"], "window_end")
        self.assertEqual(closed["monotonic_ns"] - sent["monotonic_ns"], 30 * 10**9)
        self.assertEqual(echo["elapsed_ms"], 15100)
        from discovered_wire import trial
        trial(self.log.read_text().splitlines())

    def test_unexpected_and_duplicate(self):
        result = self.trial(["host", "port", "extra", "wrong", "ok", "ok", "timeout"])
        self.assertEqual((result["echo"], result["duplicate"]), (1, 1))
        self.assertEqual((result["wrong_source"], result["wrong_payload"]), (2, 2))
        self.assertNotIn("private-marker", self.log.read_text())
        self.assertEqual(self.clock, 30)

    def test_partial_and_stale(self):
        result = self.trial(["timeout", "stale", "late", "ok", "timeout"], 3)
        self.assertEqual((result["sent"], result["timeout"], result["stale"], result["echo"]), (3, 2, 2, 1))
        self.assertTrue(result["complete"])

    def test_interrupted(self):
        result = self.trial(["ok", "timeout", KeyboardInterrupt()], 2)
        self.assertFalse(result["complete"])
        self.assertEqual((result["sent"], result["echo"]), (2, 1))
        self.assertEqual(self.rows()[-1]["event"], "sent")

    def test_bound_input_flood(self):
        result = self.trial(["host"] * 32)
        self.assertFalse(result["complete"])
        self.assertEqual(result["wrong_source"], 32)

    def test_exclusive_log(self):
        self.log.write_text("keep")
        self.assertFalse(self.trial([])["complete"])
        self.assertEqual(self.log.read_text(), "keep")
        self.factory.assert_not_called()

    def test_bind_failure(self):
        self.sock.bind.side_effect = OSError("private-marker")
        self.assertFalse(self.trial([])["complete"])
        self.sock.sendto.assert_not_called()

    def test_invalid(self):
        for index, value in ((1, "fe80::1"), (1, "private-marker"), (3, HOST), (3, "fd00:2::"),
                             (3, PEER + "%en0"), (3, "ff35::ab"), (2, "0"), (2, "65536")):
            argv = self.argv.copy()
            argv[index] = value
            with self.assertRaises(SystemExit):
                client.main(argv)
        for extras in (["--count", "0"], ["--timeout", "0"], ["--count", "9"], ["--timeout", "241"]):
            with self.assertRaises(SystemExit):
                client.main(self.argv + extras)
        self.assertNotIn("private-marker", self.errors.getvalue())
        self.factory.assert_not_called()
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
