"""Ensure the single-image runner cannot relabel a stale or experimental build."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import qualify_ota as runner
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


class ReportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.build = self.root / "build-ota-mp10"
        self.build.mkdir()
        (self.root / "tools").mkdir()
        (self.root / "tools/idf62-host.patch").write_bytes(b"patch")
        (self.root / "dependencies.mp10.lock").write_bytes(b"dependencies")
        (self.build / "sdkconfig").write_bytes(b"config")
        lines = ["LAB_BOARD:STRING=mp10", "LAB_OTA:BOOL=ON"]
        lines.extend(f"LAB_{name}:BOOL=OFF" for name in
                     ("BBR", "BTMF", "FAST_NUD", "SRP", "SRP_MDNS", "USB_RECOVERY", "OTA_RECOVERY"))
        (self.build / "CMakeCache.txt").write_text("\n".join(lines))
        elf = "a" * 64
        self.log = [f"board=mp10 app_elf_sha256={elf}"]
        for name in ("bootloader/bootloader.bin", "partition_table/partition-table.bin",
                     "ota_data_initial.bin", "open_br_ping.bin"):
            path = self.build / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(name.encode())
            self.log.append(f"{runner.digest(path)} {path.stat().st_size} {name}")
        for mock in (patch.object(runner, "ROOT", self.root),
                     patch.object(runner, "checkout", return_value={"dirty": False, "commit": "b" * 40}),
                     patch.object(runner, "git", return_value="c" * 40),
                     patch.object(runner, "verify", return_value=elf),
                     patch.object(runner, "check_application")):
            mock.start()
            self.addCleanup(mock.stop)

    def publish(self, change_config=False):
        def run(directory, name, *command):
            log = directory / (name + ".log")
            log.write_text("\n".join(self.log) if name == "ota-mp10" else "SDK checked")
            if name == "sdk-final" and change_config:
                (self.build / "sdkconfig").write_bytes(b"changed")
            return runner.digest(log)

        with patch.object(runner, "run", side_effect=run):
            runner.qualify(self.root, self.root, "mp10", "ota")

    def test_publish(self):
        self.publish()
        row, = json.loads((self.root / "report.json").read_text())["builds"]
        self.assertEqual(row["sdkconfig_sha256"], runner.digest(self.build / "sdkconfig"))
        self.assertEqual(len(row["flash_files"]), 4)

    def test_p4_stage_and_build_must_match_profile(self):
        for profile in ("ota", "ota-recovery"):
            with self.subTest(profile=profile):
                with patch.object(runner, "check_p4_stage", side_effect=ValueError("stale stage")) as check:
                    with self.assertRaisesRegex(ValueError, "stale stage"):
                        runner.record(self.root, "p4", profile)
                    check.assert_called_once_with(self.root, profile)
                build = self.root / f"build-p4-{profile}"
                build.mkdir()
                (build / "project_description.json").write_text(json.dumps({"project_path": str(self.root)}))
                with patch.object(runner, "check_p4_stage"), self.assertRaisesRegex(ValueError, "different staged"):
                    runner.record(self.root, "p4", profile)

    def test_changed_config_during_final_sdk_check(self):
        with self.assertRaisesRegex(ValueError, "artifacts changed"):
            self.publish(change_config=True)
        self.assertFalse((self.root / "report.json").exists())

    def test_ambiguous_flash_log(self):
        for extra in (self.log[-1], "0" * 64 + self.log[-1][64:],
                      "0" * 64 + " 12 other.bin"):
            with self.subTest(extra=extra), patch.object(self, "log", self.log + [extra]):
                with self.assertRaisesRegex(ValueError, "build log mismatch"):
                    self.publish()
                self.assertFalse((self.root / "report.json").exists())


if __name__ == "__main__":
    unittest.main()
