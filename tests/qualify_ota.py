"""Ensure the single-image runner cannot relabel a stale or experimental build."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from qualify_ota import build_spec, check_cache


class ProfileTests(unittest.TestCase):
    def test_commands(self):
        with self.assertRaises(ValueError):
            build_spec("mp10", "ota-recovery")
        for board, profile, path, command in (
                ("mp10", "ota", "build-ota-mp10", ["tools/build.sh", "--ota", "mp10"]),
                ("p4", "ota", "build-p4-ota", ["tools/build-p4-usb.sh", "--ota"]),
                ("p4", "ota-recovery", "build-p4-ota-recovery", ["tools/build-p4-usb.sh", "--ota-recovery"])):
            build, lock, args = build_spec(board, profile)
            self.assertEqual(build.name, path)
            self.assertTrue(lock.is_file())
            self.assertEqual(args, command)

    def test_cache(self):
        for board, profile in (("mp10", "ota"), ("p4", "ota"), ("p4", "ota-recovery")):
            recovery = "ON" if profile == "ota-recovery" else "OFF"
            lines = [f"LAB_BOARD:STRING={board}", "LAB_OTA:BOOL=ON",
                     f"LAB_USB_RECOVERY:BOOL={recovery}", f"LAB_OTA_RECOVERY:BOOL={recovery}"]
            lines.extend(f"LAB_{name}:BOOL=OFF" for name in ("BBR", "BTMF", "FAST_NUD", "SRP", "SRP_MDNS"))
            check_cache(lines, board, profile)
            for i, entry in enumerate(lines):
                rest = lines[:i] + lines[i + 1:]
                for invalid in (rest, lines + [entry], rest + [entry.split("=")[0] + "=unexpected"]):
                    with self.assertRaises(ValueError):
                        check_cache(invalid, board, profile)


if __name__ == "__main__":
    unittest.main()
