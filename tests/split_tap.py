"""Passive capture adapter checks with simulated tcpdump output only."""
from io import BytesIO
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from test_mdns_pcap import frame, header, record

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from split_tap import Tap

READY = b"tcpdump: listening on en2, link-type EN10MB (Ethernet), snapshot length 262144 bytes\n"
STATS = b"2 packets captured\n2 packets received by filter\n0 packets dropped by kernel\n"
DATA = header() + record(frame()) + record(frame(), frac=1)


class Capture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.pcap"
        self.tap = Tap("en2")
        self.ready, self.stats = READY, STATS
        self.proc = MagicMock()
        self.proc.__enter__.return_value = self.proc
        self.proc.stdout = BytesIO(DATA)
        self.proc.poll.return_value = None

        def launch(args, **options):
            fd = options["stderr"].fileno()
            os.write(fd, self.ready)

            def finish(timeout):
                os.write(fd, self.stats)
                self.proc.poll.return_value = 0
                return 0

            self.proc.wait.side_effect = finish
            return self.proc

        patcher = patch("split_tap.subprocess.Popen", side_effect=launch)
        self.start = patcher.start()
        self.addCleanup(patcher.stop)

    def test_partial_record(self):
        waiting = threading.Event()
        release = threading.Event()
        pieces = iter((DATA[:-1], DATA[-1:], b""))

        def read(size):
            block = next(pieces)
            if len(block) == 1:
                waiting.set()
                release.wait(2)
            return block

        self.proc.stdout = MagicMock()
        self.proc.stdout.read1.side_effect = read
        with self.tap(self.path) as flush:
            self.assertTrue(waiting.wait(1))
            flush()
            flush()
            self.assertEqual(self.path.read_bytes(), header() + record(frame()))
            release.set()
        self.assertEqual(self.path.read_bytes(), DATA)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.proc.send_signal.assert_called_once_with(signal.SIGINT)
        self.proc.wait.assert_called_once_with(timeout=5)
        self.proc.kill.assert_not_called()
        self.assertEqual(self.start.call_args.args[0],
                         ["tcpdump", "-i", "en2", "-y", "EN10MB", "-n", "-U", "-s", "0", "-w", "-"])
        with self.assertRaises(FileExistsError), self.tap(self.path):
            self.fail("overwrote prior capture")
        self.start.assert_called_once()

    def test_invalid_interface(self):
        for value in ("", "any", "-i", "en2 en3", "en2;"):
            with self.assertRaises(ValueError):
                Tap(value)
        self.start.assert_not_called()

    def test_timeout(self):
        self.ready = b""
        with patch("split_tap.time.monotonic", side_effect=[0, 6]), self.assertRaises(TimeoutError), self.tap(self.path):
            self.fail("no readiness")
        self.proc.kill.assert_called_once()

    def test_interrupted(self):
        with self.assertRaises(KeyboardInterrupt), self.tap(self.path):
            raise KeyboardInterrupt
        self.proc.kill.assert_called_once()

    def test_early_exit(self):
        with self.assertRaises(RuntimeError), self.tap(self.path):
            self.proc.poll.return_value = 0

    def test_failed_stop(self):
        with self.assertRaises(RuntimeError), self.tap(self.path):
            self.proc.wait.side_effect = None
            self.proc.wait.return_value = 2

    def test_hung_stop(self):
        with self.assertRaises(subprocess.TimeoutExpired), self.tap(self.path):
            self.proc.wait.side_effect = subprocess.TimeoutExpired("tcpdump", 5)
        self.proc.kill.assert_called_once()

    def test_statistics(self):
        for index, report in enumerate((b"", STATS.replace(b"0 packets", b"1 packet"),
                                        STATS.replace(b"2 packets captured", b"3 packets captured"),
                                        STATS + b"1 packet dropped by interface\n")):
            self.stats = report
            self.proc.stdout = BytesIO(DATA)
            self.proc.poll.return_value = None
            with self.subTest(report=report), self.assertRaisesRegex(ValueError, "statistics"), \
                    self.tap(self.path.with_suffix(f".{index}")):
                pass

    def test_incomplete(self):
        self.proc.stdout = BytesIO(DATA[:-1])
        with self.assertRaisesRegex(ValueError, "incomplete"), self.tap(self.path):
            pass

    def test_limit(self):
        with patch("split_tap.LIMIT", 32), self.assertRaisesRegex(ValueError, "size limit"), self.tap(self.path):
            pass
        self.proc.kill.assert_called()


if __name__ == "__main__":
    unittest.main()
