"""Exercise the stdio adapter over real OS pipes with mDNS mocked out."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from ipaddress import IPv6Address
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from split_browser import Browser
from split_browser_worker import serve

SOURCE = "fe80::3"
READY = b"READY fe80::3\n"


class Adapter(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)

        def pipe():
            rx, tx = os.pipe()
            return (stack.enter_context(os.fdopen(rx, "rb", buffering=0)),
                    stack.enter_context(os.fdopen(tx, "wb", buffering=0)))

        self.commands, self.writer = pipe()
        self.reader, self.replies = pipe()

    def start(self):
        self.replies.write(READY)
        return Browser(self.reader, self.writer, SOURCE)

    def test_worker(self):
        with patch("discovery_trial.browse", autospec=True) as send, ThreadPoolExecutor(1) as pool:
            task = pool.submit(serve, "test0", SOURCE, self.commands, self.replies)
            try:
                browser = Browser(self.reader, self.writer, "fe80:0:0:0:0:0:0:3")
                for i in range(9):
                    browser()
                    self.assertEqual(browser.sent, i+1)
                with self.assertRaises(ValueError):
                    browser()
            finally:
                self.writer.close()
            task.result(timeout=2)
            self.assertEqual(send.call_args_list, [call("test0", IPv6Address(SOURCE))] * 9)
            self.assertEqual(self.commands.read(), b"")

    def test_wrong_browser(self):
        self.replies.write(READY)
        with self.assertRaises(ValueError):
            Browser(self.reader, self.writer, "fe80::4")
        self.writer.close()
        self.assertEqual(self.commands.read(), b"")

    def test_unsolicited_ack(self):
        browser = self.start()
        self.replies.write(b"SENT 1\n")
        with self.assertRaises(ValueError):
            browser()
        self.writer.close()
        self.assertEqual(self.commands.read(), b"")

    def test_timeout_no_retry(self):
        browser = self.start()
        with patch("split_browser.select.select", side_effect=[([], [self.writer.fileno()], []), ([], [], [])]):
            with self.assertRaisesRegex(ValueError, "timed out"):
                browser()
        self.replies.write(b"SENT 1\n")
        with self.assertRaisesRegex(ValueError, "uncertain"):
            browser()
        self.writer.close()
        self.assertEqual(self.commands.read(), b"BROWSE 1\n")

    def test_eof(self):
        self.replies.close()
        with self.assertRaises(ValueError):
            Browser(self.reader, self.writer, SOURCE)

    def test_fragmented(self):
        with patch("split_browser.os.read", side_effect=[bytes([v]) for v in READY + b"SENT 1\n"]), \
                patch("split_browser.select.select", side_effect=lambda r, w, x, t: ([] if w else r, w, [])):
            browser = Browser(self.reader, self.writer, SOURCE)
            browser()
        self.writer.close()
        self.assertEqual(self.commands.read(), b"BROWSE 1\n")


if __name__ == "__main__":
    unittest.main()
