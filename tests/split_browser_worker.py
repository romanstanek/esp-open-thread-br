"""Offline protocol checks. All mDNS sends are mocked."""
from io import BytesIO, TextIOWrapper
from ipaddress import IPv6Address
from pathlib import Path
import sys
import unittest
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import split_browser_worker as worker

SOURCE = IPv6Address("fe80::abcd")
READY = b"READY fe80::abcd\n"
COMMANDS = b"".join(f"BROWSE {n}\n".encode() for n in range(1, 10))
SENT = [f"SENT {n}\n".encode() for n in range(1, 10)]


class Output(BytesIO):
    def __init__(self):
        super().__init__()
        self.frames = []

    def flush(self):
        self.frames.append(self.getvalue())


class BrowserWorker(unittest.TestCase):
    def setUp(self):
        mocked = patch.object(worker.discovery_trial, "browse", autospec=True)
        self.browse = mocked.start()
        self.addCleanup(mocked.stop)
        self.out = Output()

    def test_cli_sequence_and_flush(self):
        reader = BytesIO(COMMANDS + b"BROWSE 10\n")
        stdin, stdout = TextIOWrapper(reader), TextIOWrapper(self.out)
        with patch.multiple(sys, argv=["worker", "en0", "FE80:0:0:0:0:0:0:ABCD"], stdin=stdin, stdout=stdout):
            worker.main()
        self.assertEqual(self.browse.call_args_list, [call("en0", SOURCE)] * 9)
        self.assertEqual(self.out.frames, [READY + b"".join(SENT[:n]) for n in range(10)])
        self.assertEqual(reader.read(), b"BROWSE 10\n")

    def test_invalid_source_or_interface(self):
        for source in ("::1", "fe80::1%en0", "fd00::1", "192.0.2.1", "ff02::fb", "bad"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                worker.serve("en0", source, BytesIO(COMMANDS), self.out)
        for interface in ("", "en0\n", "en0\0"):
            with self.assertRaises(ValueError):
                worker.serve(interface, SOURCE, BytesIO(COMMANDS), self.out)
        self.assertFalse(self.out.getvalue())
        self.browse.assert_not_called()

    def test_reject_before_send(self):
        for data in (b"", b"BROWSE 1", b"BROWSE 1\r\n", b"BROWSE 2\n", b"BROWSE 01\n",
                     b"browse 1\n", b" BROWSE 1\n", b"BROWSE 1 \n", b"\xff\n", b"x"*65536):
            reader, out = BytesIO(data), BytesIO()
            with self.subTest(data=data[:20]), self.assertRaises(ValueError):
                worker.serve("en0", SOURCE, reader, out)
            self.assertLessEqual(reader.tell(), 10)
            self.assertEqual(out.getvalue(), READY)
        self.browse.assert_not_called()

    def test_stop_at_duplicate(self):
        reader = BytesIO(b"BROWSE 1\n" + COMMANDS)
        with self.assertRaises(ValueError):
            worker.serve("en0", SOURCE, reader, self.out)
        self.browse.assert_called_once_with("en0", SOURCE)
        self.assertEqual(self.out.getvalue(), READY + SENT[0])

    def test_failed_send_not_acknowledged(self):
        self.browse.side_effect = [None, OSError("send failed")]
        with self.assertRaises(OSError):
            worker.serve("en0", SOURCE, BytesIO(COMMANDS), self.out)
        self.assertEqual(self.browse.call_count, 2)
        self.assertEqual(self.out.frames, [READY, READY + SENT[0]])

    def test_short_write_stops_protocol(self):
        with patch.object(self.out, "write", return_value=1), self.assertRaises(OSError):
            worker.serve("en0", SOURCE, BytesIO(COMMANDS), self.out)
        self.browse.assert_not_called()


if __name__ == "__main__":
    unittest.main()
