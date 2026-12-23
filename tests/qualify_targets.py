"""Application image checks for the additional app-only OTA targets."""
import hashlib
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from qualify import BOARDS, PROFILES, check_application  # noqa: E402


def image(board, **overrides):
    body = bytearray(288)
    body[:4] = bytes.fromhex("e9060240" if board == "p4" else "e906024f")
    body[12:19] = bytes.fromhex("1200000000c700" if board == "p4" else "09000000006300")
    body[23] = 1
    body[28:32] = (256).to_bytes(4, "little")
    body[32:36] = (0xabcd5432).to_bytes(4, "little")
    body[176:208] = hashlib.sha256(board.encode()).digest()
    for field, value in overrides.items():
        offset, width = {"mode": (2, 1), "flash": (3, 1), "chip": (12, 2),
                         "minimum": (15, 2), "maximum": (17, 2)}[field]
        body[offset:offset + width] = value.to_bytes(width, "little")
    return bytes(body) + hashlib.sha256(body).digest()


class ExtraTargets(unittest.TestCase):
    def test_additional_images_keep_matrix_unchanged(self):
        self.assertEqual(BOARDS, ("s3", "c3", "waveshare"))
        self.assertEqual(PROFILES, ("factory", "ota", "srp", "mdns"))
        for board in ("mp10", "p4"):
            digest = hashlib.sha256(board.encode()).hexdigest()
            valid = image(board)
            check_application(valid, digest, board)
            with self.assertRaisesRegex(SystemExit, "ELF do not match"):
                check_application(valid, hashlib.sha256(b"waveshare").hexdigest(), board)
            with self.assertRaisesRegex(SystemExit, "digest mismatch"):
                check_application(valid[:-1] + bytes([valid[-1] ^ 1]), digest, board)
            for other in ("p4" if board == "mp10" else "mp10", "s3", "unknown"):
                with self.assertRaisesRegex(SystemExit, "target mismatch"):
                    check_application(valid, digest, other)

    def test_rehashed_incompatible_images(self):
        for board, changes in (
                ("mp10", ({"chip": 5}, {"flash": 0x3f}, {"flash": 0x40}, {"mode": 0})),
                ("c3", ({"chip": 5, "flash": 0x30}, {"chip": 5, "flash": 0x3f, "mode": 0})),
                ("p4", ({"chip": 9}, {"flash": 0x30}, {"flash": 0x4f}, {"mode": 0},
                        {"minimum": 300}, {"maximum": 399}, {"maximum": 0}))):
            for change in changes:
                with self.subTest(board=board, change=change), self.assertRaisesRegex(SystemExit, "target mismatch"):
                    check_application(image(board, **change), hashlib.sha256(board.encode()).hexdigest(), board)


if __name__ == "__main__":
    unittest.main()
