"""Synthetic boot identities bracketing each four-board soak health sample."""
from pathlib import Path
import sys
import unittest

from soak_fixtures import record

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from fleet_endurance import HOST_LINKS
from soak_boot import boot_identity


IDENTITY = "0123456789abcdef"
SAMPLES = 3


def tag(board):
    return ("p4_boot_id=" if board == "p4" else "uart_boot_id=") + IDENTITY


def capture(board, legacy=False):
    status = ["app_elf_sha256=" + "a" * 64, HOST_LINKS[board] + " role=router channel=20 rcp=test",
              "thread_router rloc16=0400 partition=123"]
    if not legacy:
        status.append(tag(board))
    status.append("Route update failures=0")
    lines = []
    for i in range(SAMPLES):
        lines.extend(status)
        lines.extend(record(board, i + 1, 300).splitlines())
        lines.extend(status)
    return lines


class SoakBoot(unittest.TestCase):
    def test_profiles_and_legacy(self):
        for board in HOST_LINKS:
            with self.subTest(board=board):
                for required in (True, False):
                    self.assertEqual(boot_identity(capture(board), board, SAMPLES, required=required), IDENTITY)
                legacy = capture(board, legacy=True)
                self.assertIsNone(boot_identity(legacy, board, SAMPLES))
                with self.assertRaises(ValueError):
                    boot_identity(legacy, board, SAMPLES, required=True)

    def test_each_status_needs_one_unchanged_id(self):
        for board in HOST_LINKS:
            lines = capture(board)
            marker = tag(board)
            for index, line in enumerate(lines):
                if line != marker:
                    continue
                for replacement in ([], [marker, marker], [marker[:-1] + "0"]):
                    with self.subTest(board=board, index=index, replacement=replacement), self.assertRaises(ValueError):
                        boot_identity(lines[:index] + replacement + lines[index+1:], board, SAMPLES)
            # Same number of matching IDs, but distributed across the wrong polls.
            first = lines.index(marker)
            last = len(lines) - 1 - lines[::-1].index(marker)
            lines.pop(last)
            lines.insert(first, marker)
            with self.assertRaises(ValueError):
                boot_identity(lines, board, SAMPLES)

    def test_no_fallback_to_legacy_for_bad_ids(self):
        for board in HOST_LINKS:
            lines = capture(board)
            marker = tag(board)
            wrong = tag("s3" if board == "p4" else "p4")
            for bad in (wrong, marker[:-1], marker + "0", marker[:-1] + "g",
                        marker.replace(IDENTITY, IDENTITY.upper()), marker + " extra", "prefix " + marker,
                        marker.replace("=", "= ")):
                with self.subTest(board=board, bad=bad), self.assertRaises(ValueError):
                    boot_identity([bad if line == marker else line for line in lines], board, SAMPLES)
            with self.assertRaises(ValueError):
                boot_identity(lines + [wrong], board, SAMPLES)

    def test_status_order_and_poll_count(self):
        for board in ("mp10", "p4"):
            lines = capture(board)
            for count in (SAMPLES - 1, SAMPLES + 1):
                with self.subTest(board=board, count=count), self.assertRaises(ValueError):
                    boot_identity(lines, board, count)
            index = lines.index(tag(board))
            for position in (0, index - 1, index + 1, len(lines)):
                moved = lines.copy()
                moved.insert(position, moved.pop(index))
                with self.subTest(board=board, position=position), self.assertRaises(ValueError):
                    boot_identity(moved, board, SAMPLES)


if __name__ == "__main__":
    unittest.main()
