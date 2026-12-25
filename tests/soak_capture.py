"""Exercise optional host queue capture with synthetic console transcripts."""
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, call

from soak_fixtures import record

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from endurance import snapshots
from soak_capture import FragmentSampler, QueueSampler, terminal_poll_ns
from soak_queue import queue_intervals


COMMAND = b"\0echoqueue\0"
FORMAT = b"\0echo_queue total=%lu entries=%s\n\0"
IMAGE = COMMAND + FORMAT
EMPTY = "echo_queue total=0 entries=-"
PAIR = "echo_queue total=2 entries=ffff000186a0wffff0001fbd0q"
FRAG_COMMAND = b"\0fragtimeouts\0"
FRAG_FORMAT = b"\0frag_timeouts total=%lu entries=%s\n\0"
FRAG_IMAGE = FRAG_COMMAND + FRAG_FORMAT
FRAG = "frag_timeouts total=1 entries=r00001234abcd0000ffff0070"


class TerminalPoll(unittest.TestCase):
    def test_completion_anchor_and_budget(self):
        second = 1_000_000_000
        for mode, span, interval in (("smoke", 60, 30), ("soak", 172800, 300), ("endurance", 604800, 300)):
            start = 123456789
            terminal = start + span * second
            previous = terminal - interval * second
            args = dict(start_ns=start, first_complete_ns=start + 4 * second, previous_start_ns=previous,
                        now_ns=terminal, read_budget_ns=3 * second)
            with self.subTest(mode=mode):
                self.assertEqual(terminal_poll_ns(mode, **args), terminal + 16 * second)
                # Variable wake latency consumes the remaining slot. The slot end is exclusive.
                latest = terminal + 27 * second - 1
                self.assertEqual(terminal_poll_ns(mode, **dict(args, now_ns=latest)), latest)
                with self.assertRaises(ValueError):
                    terminal_poll_ns(mode, **dict(args, now_ns=latest + 1))
                # An early read within the preceding fleet poll can bind before the slot end.
                # The maximum health gap itself is inclusive.
                args.update(previous_start_ns=previous - 11 * second)
                self.assertEqual(terminal_poll_ns(mode, **args), terminal + 16 * second)
                with self.assertRaises(ValueError):
                    terminal_poll_ns(mode, **dict(args, read_budget_ns=3 * second + 1))

    def test_invalid_timing(self):
        second = 1_000_000_000
        args = dict(mode="smoke", start_ns=0, first_complete_ns=second, previous_start_ns=30 * second,
                    now_ns=50 * second, read_budget_ns=second)
        for change in (dict(mode="unknown"), dict(first_complete_ns=-1), dict(first_complete_ns=30 * second),
                       dict(first_complete_ns=17 * second), dict(previous_start_ns=60 * second, now_ns=61 * second),
                       dict(now_ns=29 * second), dict(previous_start_ns=second), dict(read_budget_ns=0),
                       dict(read_budget_ns=True), dict(now_ns=float("nan"))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                terminal_poll_ns(**dict(args, **change))


class Capture(unittest.TestCase):
    def test_poll(self):
        status = "app_elf_sha256=" + sha256(IMAGE).hexdigest()
        for board in ("mp10", "p4", "s3", "waveshare"):
            sampler = QueueSampler(board, IMAGE)
            health = record(board, 1)
            read = Mock(side_effect=[health, EMPTY])
            for invalid in ("", "stale " + status, status + "1", status + "\n" + status):
                with self.assertRaises(ValueError):
                    sampler.poll(invalid, read)
            read.assert_not_called()
            captured = sampler.poll(status + "\r\n", read)
            enabled = board in ("mp10", "p4")
            self.assertEqual(captured, health + (EMPTY + "\n" if enabled else ""))
            commands = ["lab health"] + (["lab echoqueue"] if enabled else [])
            self.assertEqual([call.args[0] for call in read.call_args_list], commands)
            self.assertLessEqual(sum(call.args[1] for call in read.call_args_list), 0.61)
            with self.assertRaises(TimeoutError):
                sampler.poll(status, Mock(side_effect=TimeoutError))

    def assert_command(self, read):
        read.assert_called_once()
        command, timeout = read.call_args.args
        self.assertEqual(command, "lab echoqueue")
        self.assertGreater(timeout, 0)

    def assert_error(self, sampler):
        self.assertIsInstance(sampler.error, str)
        self.assertTrue(sampler.error.strip())
        self.assertNotIn("raw-console-data", sampler.error)
        self.assertNotIn("ffff000186a0", sampler.error)

    def test_disabled(self):
        health = record("mp10", 1)
        missing = (b"", COMMAND, FORMAT, COMMAND[1:]+FORMAT, COMMAND+FORMAT[:-1],
                   COMMAND+FORMAT.replace(b"%lu", b"%u"))
        for board, image in ([("s3", IMAGE), ("waveshare", IMAGE)] +
                             [(b, img) for b in ("mp10", "p4") for img in missing]):
            with self.subTest(board=board, image=image):
                sampler = QueueSampler(board, image)
                read = Mock()
                self.assertEqual(sampler.collect(health, read), health)
                read.assert_not_called()
                self.assertIsNone(sampler.error)

    def test_preserve_console(self):
        for board in ("mp10", "p4"):
            for newline in ("\n", "\r\n"):
                for suffix in ("", newline, newline + "Done" + newline + "open-br> "):
                    with self.subTest(board=board, newline=newline, suffix=suffix):
                        sampler = QueueSampler(board, IMAGE)
                        body = record(board, 1).rstrip("\n").replace("\n", newline)
                        read = Mock(return_value="open-br> lab echoqueue\r\n" + PAIR + "\r\nopen-br> ")
                        captured = sampler.collect(body + suffix, read)
                        self.assertEqual(captured, body + newline + PAIR + suffix)
                        self.assert_command(read)
                        self.assertIsNone(sampler.error)

    def test_missing_or_duplicate_counters(self):
        normal = record("mp10", 1)
        missing = normal.partition("ot_counters ")[0]
        unavailable = (normal.partition("ot_buffers ")[0] +
                       "ot_status state=unavailable reason=lock_timeout sample_s=900\n")
        for health in (missing, unavailable, normal + normal, normal + EMPTY + "\n",
                       normal.replace("ot_counters ", "ot_counters_extra ")):
            with self.subTest(last=health.splitlines()[-1]):
                sampler = QueueSampler("mp10", IMAGE)
                read = Mock()
                self.assertEqual(sampler.collect(health, read), health)
                read.assert_not_called()
                self.assert_error(sampler)

    def test_bad_response(self):
        health = record("p4", 1)
        for response in (None, PAIR.encode(), "", "open-br> lab echoqueue\r\nopen-br> ", "raw-console-data " + PAIR,
                         PAIR[:-1], PAIR + " extra", PAIR.replace("total=2", "total=1"),
                         PAIR + "\r\n" + PAIR, EMPTY + "\n" + PAIR, PAIR + "\necho_queue total="):
            with self.subTest(response=response):
                sampler = QueueSampler("p4", IMAGE)
                read = Mock(return_value=response)
                self.assertEqual(sampler.collect(health, read), health)
                self.assert_command(read)
                self.assert_error(sampler)

    def test_read_error_and_recovery(self):
        health = record("mp10", 1)
        for error in (TimeoutError("raw-console-data"), OSError("raw-console-data"),
                      UnicodeError("raw-console-data"), subprocess.TimeoutExpired("raw-console-data", 1)):
            with self.subTest(error=type(error)):
                sampler = QueueSampler("mp10", IMAGE)
                read = Mock(side_effect=error)
                self.assertEqual(sampler.collect(health, read), health)
                self.assert_command(read)
                self.assert_error(sampler)
                retry = Mock(return_value=EMPTY + "\n")
                self.assertEqual(sampler.collect(health, retry), health + EMPTY + "\n")
                self.assert_command(retry)
                self.assertIsNone(sampler.error)

    def test_replay(self):
        sampler = QueueSampler("p4", IMAGE)
        read = Mock(side_effect=[EMPTY + "\r\n", PAIR + "\n"])
        text = "".join(sampler.collect(record("p4", i, uptime_s=t), read)
                       for i, t in enumerate((100, 400)))
        self.assertIsNone(sampler.error)
        lines = text.splitlines()
        rows = list(snapshots(lines))
        self.assertEqual(queue_intervals(lines, rows, IMAGE, 300),
                         [[(65535, 100000, "w"), (65535, 130000, "q")]])


class FragmentCapture(unittest.TestCase):
    def test_verified_poll(self):
        status = "app_elf_sha256=" + sha256(FRAG_IMAGE).hexdigest()
        for board in ("s3", "waveshare", "mp10", "p4"):
            sampler = FragmentSampler(board, FRAG_IMAGE)
            health = record(board, 1)
            read = Mock(side_effect=[health, "open-br> lab fragtimeouts\r\n" + FRAG + "\r\nopen-br> "])
            for bad in ("", status + "1", status + "\n" + status):
                with self.assertRaises(ValueError):
                    sampler.poll(bad, read)
            read.assert_not_called()
            self.assertEqual(sampler.poll(status, read), health + FRAG + "\n")
            self.assertEqual(read.call_args_list, [call("lab health", 0.4), call("lab fragtimeouts", 0.2)])
            self.assertIsNone(sampler.error)

    def test_disabled(self):
        health = record("s3", 1)
        for board, image in (("unknown", FRAG_IMAGE), ("s3", IMAGE), ("mp10", FRAG_COMMAND),
                             ("waveshare", FRAG_FORMAT), ("p4", FRAG_IMAGE[:-1])):
            sampler = FragmentSampler(board, image)
            read = Mock()
            self.assertEqual(sampler.collect(health, read), health)
            read.assert_not_called()
            self.assertIsNone(sampler.error)

    def test_shared_poll(self):
        image = IMAGE + FRAG_IMAGE
        status = "app_elf_sha256=" + sha256(image).hexdigest()
        for board in ("mp10", "p4"):
            for newline in ("\n", "\r\n"):
                body = record(board, 1).rstrip("\n").replace("\n", newline)
                for suffix in ("", newline, newline + "Done" + newline):
                    read = Mock(side_effect=[body + suffix, PAIR, FRAG])
                    queued = QueueSampler(board, image).poll(status, read)
                    sampler = FragmentSampler(board, image)
                    self.assertEqual(sampler.collect(queued, read), body + newline + PAIR + newline + FRAG + suffix)
                    self.assertEqual(read.call_args_list, [call("lab health", 0.4), call("lab echoqueue", 0.2),
                                                          call("lab fragtimeouts", 0.2)])
                    self.assertIsNone(sampler.error)

    def test_invalid_boundary(self):
        image = IMAGE + FRAG_IMAGE
        normal = record("p4", 1)
        for health in ("", normal + normal, normal + FRAG, normal + EMPTY + "\n" + EMPTY,
                       normal + PAIR[:-1], normal + "\n" + EMPTY, EMPTY + "\n" + normal):
            sampler = FragmentSampler("p4", image)
            read = Mock()
            self.assertEqual(sampler.collect(health, read), health)
            read.assert_not_called()
            self.assertTrue(sampler.error)
        for board, firmware in (("s3", image), ("waveshare", image), ("mp10", FRAG_IMAGE)):
            sampler = FragmentSampler(board, firmware)
            health = record(board, 1) + EMPTY
            read = Mock()
            self.assertEqual(sampler.collect(health, read), health)
            read.assert_not_called()
            self.assertTrue(sampler.error)

    def test_failure_preserves_queue_and_recovers(self):
        sampler = FragmentSampler("p4", IMAGE + FRAG_IMAGE)
        health = record("p4", 1) + PAIR + "\n"
        for response in (None, FRAG.encode(), FRAG[:-1], FRAG + "\n" + FRAG, "prompt " + FRAG,
                         FRAG + "\nfrag_timeouts", TimeoutError(FRAG), subprocess.TimeoutExpired(FRAG, 1)):
            read = Mock(side_effect=[response, FRAG])
            self.assertEqual(sampler.collect(health, read), health)
            self.assertTrue(sampler.error)
            self.assertNotIn("abcd", sampler.error)
            self.assertEqual(sampler.collect(health, read), health + FRAG + "\n")
            self.assertIsNone(sampler.error)


if __name__ == "__main__":
    unittest.main()
