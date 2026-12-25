"""Synthetic P4 USB timing capture and paired status replay."""
from hashlib import sha256
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

from soak_fixtures import record

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from soak_usb import FORMAT, UsbSampler, timing_history


COMMAND = b"\0timing\0"
IMAGE = COMMAND + FORMAT
BOOT = "0123456789abcdef"
DIGEST = "app_elf_sha256=" + sha256(IMAGE).hexdigest()
TAG = "p4_boot_id=" + BOOT
STATUS = [DIGEST, "thread_router rloc16=0400 partition=123", TAG]
OPENING = "\r\n".join(STATUS) + "\r\n"
MAX = 2**32 - 1
POINTS = [(400, 0, MAX), (999000, 0, 10), (999000, 0, 100), (1000000, 1, 100)]


def timing(peak, failures, sent):
    return f"usb_timing boot={BOOT} tx_max_us={peak} tx_failures={failures} tx_bytes={sent}"


def capture(points=POINTS, extra=()):
    lines = []
    for i, point in enumerate(points):
        lines.extend(STATUS)
        for line in record("p4", i + 1, 300).splitlines():
            if line.startswith("heap_internal "):
                line += f" usb_ready=1 usb_tx_failures={point[1]} usb_attempts=0"
            lines.append(line)
            if line.startswith("ot_counters "):
                lines.extend(extra)
                lines.append(timing(*point))
        lines.extend(STATUS)
    return lines


class UsbTiming(unittest.TestCase):
    def test_capture(self):
        sampler = UsbSampler("p4", IMAGE)
        row = timing(MAX, MAX, MAX)
        for response in (row, row + "\n", "open-br> lab usb timing\r\n" + row + "\r\nopen-br> "):
            read = Mock(return_value=response)
            self.assertEqual(sampler.collect(OPENING, read), row)
            read.assert_called_once_with("lab usb timing", 0.2)

    def test_unsupported(self):
        for board, image in ([("p4", b""), ("p4", FORMAT), ("p4", COMMAND)] +
                             [(b, IMAGE) for b in ("s3", "waveshare", "mp10")]):
            with self.subTest(board=board, image=image):
                read = Mock()
                self.assertIsNone(UsbSampler(board, image).collect(OPENING, read))
                read.assert_not_called()

    def test_invalid_opening_before_read(self):
        sampler = UsbSampler("p4", IMAGE)
        read = Mock(return_value=timing(*POINTS[0]))
        for bad in ("", DIGEST, TAG, OPENING + DIGEST, OPENING + TAG, OPENING.replace(BOOT, BOOT.upper()),
                    OPENING.replace(DIGEST, "app_elf_sha256=" + "f" * 64)):
            with self.subTest(opening=bad), self.assertRaises(ValueError):
                sampler.collect(bad, read)
        read.assert_not_called()

    def test_invalid_records(self):
        sampler = UsbSampler("p4", IMAGE)
        row = timing(*POINTS[0])
        for bad in ("", row + "\n" + row, row + " extra", row.replace(BOOT, BOOT[:-1]),
                    row.replace(BOOT, "a" * 16), row.replace("boot=", "boot_id="),
                    timing(-1, 0, 1), timing(MAX + 1, 0, 1), timing(1, MAX + 1, 1), timing(1, 0, MAX + 1)):
            with self.subTest(response=bad):
                with self.assertRaises(ValueError):
                    sampler.collect(OPENING, Mock(return_value=bad))
                lines = capture()
                i = lines.index(row)
                with self.assertRaises(ValueError):
                    timing_history(lines[:i] + bad.splitlines() + lines[i+1:], IMAGE, len(POINTS))

    def test_peaks_and_wrapped_bytes(self):
        queue = "echo_queue total=0 entries=-"
        fragments = "frag_timeouts total=0 entries=-"
        for extra in ((), (queue,), (fragments,), (queue, fragments)):
            with self.subTest(extra=extra):
                report = timing_history(capture(extra=extra), IMAGE, len(POINTS))
                self.assertEqual(report["samples"], len(POINTS))
                self.assertEqual(report["initial_max_us"], 400)
                self.assertEqual(report["final_max_us"], 1000000)
                self.assertEqual(report["increases"], [
                    {"sample": 1, "tx_max_us": 999000}, {"sample": 3, "tx_max_us": 1000000}])

    def test_counter_regression(self):
        for point in ((999999, 1, 101), (1000000, 0, 101)):
            with self.subTest(point=point), self.assertRaises(ValueError):
                timing_history(capture(POINTS + [point]), IMAGE, len(POINTS) + 1)

    def test_consistent_within_sample_but_different_boot(self):
        first = capture(POINTS[:1])
        later = [line.replace(BOOT, "f" * 16) for line in capture(POINTS[1:])]
        with self.assertRaises(ValueError):
            timing_history(first + later, IMAGE, len(POINTS))

    def test_status_health_and_timing_must_agree(self):
        lines = capture()
        for i, line in enumerate(lines):
            if line == TAG:
                bad = TAG.replace(BOOT, "f" * 16)
            elif line == DIGEST:
                bad = "app_elf_sha256=" + "a" * 64
            elif line.startswith("heap_internal "):
                bad = line.replace("usb_tx_failures=0", "usb_tx_failures=2").replace(
                    "usb_tx_failures=1", "usb_tx_failures=2")
            else:
                continue
            for replacement in ([], [bad], [line, line]):
                with self.subTest(index=i, replacement=replacement), self.assertRaises(ValueError):
                    timing_history(lines[:i] + replacement + lines[i+1:], IMAGE, len(POINTS))

    def test_placement_and_counts(self):
        lines = capture()
        i = lines.index(timing(*POINTS[1]))
        for position in (0, i - 1, i + 1, len(lines)):
            moved = lines.copy()
            moved.insert(position, moved.pop(i))
            with self.subTest(position=position), self.assertRaises(ValueError):
                timing_history(moved, IMAGE, len(POINTS))
        for count in (len(POINTS) - 1, len(POINTS) + 1):
            with self.assertRaises(ValueError):
                timing_history(lines, IMAGE, count)
        queue = "echo_queue total=0 entries=-"
        fragments = "frag_timeouts total=0 entries=-"
        for extra in (("unrelated",), (fragments, queue), (queue, queue), (fragments, fragments)):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                timing_history(capture(extra=extra), IMAGE, len(POINTS))


if __name__ == "__main__":
    unittest.main()
