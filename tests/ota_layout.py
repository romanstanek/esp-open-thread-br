"""Host tests for the opt-in OTA layout: python3 tests/ota_layout.py

With IDF_PATH set, both CSVs are also compiled by ESP-IDF's gen_esp32part.py
and checked exactly as tools/verify.py checks a firmware build.
"""
import csv
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from verify import verify_settings  # noqa: E402
from ota_layout import (APP, DATA, LAYOUTS, MB, OTA_0, SUB_NVS, LayoutError,  # noqa: E402
                        build, check, check_flash_plan, check_flasher_args, parse)

FACTORY, OTA = LAYOUTS["factory"], LAYOUTS["ota"]


def rows(path):
    lines = [line for line in (ROOT / path).read_text().splitlines() if line.strip() and line[0] != "#"]
    return {r[0]: [c.strip() for c in r[1:]] for r in csv.reader(lines)}


def replace(layout, label, **changes):
    out = []
    for row in layout:
        if row[0] == label:
            row = (changes.get("label", label), changes.get("type", row[1]), changes.get("subtype", row[2]),
                   changes.get("offset", row[3]), changes.get("size", row[4]))
        out.append(row)
    return out


class Layout(unittest.TestCase):
    def test_expected_layouts_pass(self):
        self.assertEqual(check(parse(build(FACTORY)), "factory", 8 * MB, 956912, 20720), 2 * MB)
        self.assertEqual(check(parse(build(OTA)), "ota", 8 * MB, 2 * MB, 0x8000), 2 * MB)
        check(parse(build(OTA)), "ota", 16 * MB)

    def test_shared_data_partitions_identical(self):
        factory, ota = rows("partitions.csv"), rows("partitions-ota.csv")
        for name in ("nvs", "phy_init", "br_lab"):
            self.assertEqual(factory[name], ota[name], name)
        self.assertEqual(ota["ota_0"][2:], factory["factory"][2:], "ota_0 should reuse the factory range")
        self.assertNotIn("factory", ota)

    def test_layouts_cannot_be_swapped(self):
        with self.assertRaises(LayoutError):
            check(parse(build(OTA)), "factory", 8 * MB)
        with self.assertRaises(LayoutError):
            check(parse(build(FACTORY)), "ota", 8 * MB)

    def test_moved_or_resized_storage_fails(self):
        for label, change in [("br_lab", {"offset": 0x508000}), ("br_lab", {"size": 0x10000}),
                              ("nvs", {"size": 0x5000}), ("phy_init", {"offset": 0x12000}),
                              ("otadata", {"offset": 0xD000}), ("ota_1", {"size": MB})]:
            with self.subTest(label=label, change=change), self.assertRaisesRegex(LayoutError, "mismatch"):
                check(parse(build(replace(OTA, label, **change))), "ota", 8 * MB)

    def test_missing_and_extra_partitions_fail(self):
        with self.assertRaisesRegex(LayoutError, "otadata"):
            check(parse(build([r for r in OTA if r[0] != "otadata"])), "ota", 8 * MB)
        extra = list(OTA) + [("factory", APP, 0, 0x620000, MB)]
        with self.assertRaisesRegex(LayoutError, "factory"):
            check(parse(build(extra)), "ota", 8 * MB)
        with self.assertRaisesRegex(LayoutError, "ota_1"):
            check(parse(build(replace(OTA, "ota_1", subtype=OTA_0))), "ota", 8 * MB)

    def test_size_limits(self):
        with self.assertRaisesRegex(LayoutError, "beyond 4MB"):
            check(parse(build(OTA)), "ota", 4 * MB)
        with self.assertRaisesRegex(LayoutError, "exceeds"):
            check(parse(build(OTA)), "ota", 8 * MB, app_size=2 * MB + 1)
        with self.assertRaisesRegex(LayoutError, "bootloader overlaps partition table"):
            check(parse(build(OTA)), "ota", 8 * MB, bootloader_size=0x8001)

    def test_binary_integrity(self):
        blob = bytearray(build(OTA))
        blob[40] ^= 1
        with self.assertRaisesRegex(LayoutError, "MD5"):
            parse(bytes(blob))
        with self.assertRaisesRegex(LayoutError, "no MD5"):
            parse(build(OTA)[:len(OTA) * 32].ljust(len(blob), b"\xff"))
        with self.assertRaisesRegex(LayoutError, "length"):
            parse(build(OTA)[:-32])
        with self.assertRaisesRegex(LayoutError, "after partition table"):
            parse(build(OTA)[:-1] + b"\x00")
        with self.assertRaisesRegex(LayoutError, "flags"):
            check(parse(build(OTA, flags=1)), "ota", 8 * MB)
        with self.assertRaisesRegex(LayoutError, "length"):
            parse(build(OTA) + b"\xff" * 32)

    def test_geometry_checks(self):
        # Exact matching rejects these first; check the geometry guards on
        # their own through a temporary layout.
        cases = {"overlaps": [("nvs", DATA, SUB_NVS, 0x9000, 0x7000), ("x", DATA, SUB_NVS, 0xF000, 0x1000)],
                 "partition table": [("nvs", DATA, SUB_NVS, 0x8000, 0x1000)],
                 "not aligned": [("app", APP, OTA_0, 0x21000, MB)]}
        try:
            for message, layout in cases.items():
                LAYOUTS["test"] = tuple(layout)
                with self.subTest(message), self.assertRaisesRegex(LayoutError, message):
                    check(parse(build(layout)), "test", 8 * MB)
        finally:
            LAYOUTS.pop("test", None)

    def test_resolved_settings(self):
        ota_hooks = {"trial_begin", "trial_finish", "trial_checkpoint", "otPlatRadioGetTransmitPower",
                     "esp_timer_start_once_at", "esp_ota_mark_app_valid_cancel_rollback",
                 "esp_ota_mark_app_invalid_rollback_and_reboot"}
        for layout, csv in (("factory", '"partitions.csv"'), ("ota", '"partitions-ota.csv"')):
            flags = dict(PARTITION_TABLE_FILENAME=csv, PARTITION_TABLE_CUSTOM_FILENAME=csv,
                         PARTITION_TABLE_MD5="1", PARTITION_TABLE_CUSTOM="1", PARTITION_TABLE_OFFSET="0x8000")
            hooks = ota_hooks
            if layout == "ota":
                flags.update(BOOTLOADER_APP_ROLLBACK="1", BOOTLOADER_APP_ROLLBACK_CONFIRM_BY_APP="1")
                flags.update(BOOTLOADER_WDT_ENABLE="1", BOOTLOADER_WDT_TIME_MS="9000",
                             ESP_INT_WDT="1", ESP_INT_WDT_TIMEOUT_MS="300",
                             ESP_TASK_WDT_TIMEOUT_S="5", ESP_SYSTEM_PANIC_REBOOT_DELAY_SECONDS="0")
                flags.update(FREERTOS_NUMBER_OF_CORES="1", FREERTOS_UNICORE="1")
                flags.update(ESP_TASK_WDT_EN="1", ESP_TASK_WDT_INIT="1", ESP_TASK_WDT_PANIC="1",
                             ESP_TASK_WDT_CHECK_IDLE_TASK_CPU0="1", ESP_SYSTEM_PANIC_PRINT_REBOOT="1")
                for hook in hooks:
                    with self.assertRaises(SystemExit):
                        verify_settings(layout, flags, flags, hooks - {hook})
                with self.assertRaises(SystemExit):
                    verify_settings(layout, flags, flags, hooks | {"esp_ota_auto_confirm_include"})
                with self.assertRaises(SystemExit):
                    verify_settings(layout, flags, dict(flags, BOOTLOADER_APP_ROLLBACK_CONFIRM_ON_STARTUP="1"), hooks)
            else:
                with self.assertRaises(SystemExit):
                    verify_settings(layout, flags, flags, hooks)
                hooks = set()
            verify_settings(layout, flags, flags, hooks)
            for key in [*flags, "BOOTLOADER_APP_ANTI_ROLLBACK"]:
                bad = dict(flags)
                if key in bad:
                    del bad[key]
                else:
                    bad[key] = "1"
                pairs = [(bad, flags)]
                if not key.startswith(("ESP_", "FREERTOS_")):
                    pairs.append((flags, bad))
                for app, boot in pairs:
                    with self.subTest(layout=layout, key=key, app_bad=app is bad), self.assertRaises(SystemExit):
                        verify_settings(layout, app, boot, hooks)

    def test_p4_factory_plan(self):
        options = "--flash-mode dio --flash-freq 40m --flash-size 16MB"
        files = {"0x2000": "bootloader/bootloader.bin", "0x8000": "partition_table/partition-table.bin",
                 "0x20000": "open_br_ping.bin"}
        plan = options + "\n" + "".join(f"{k} {v}\n" for k, v in files.items())
        args = {"flash_files": files, "write_flash_args": options.split()}
        check_flash_plan(args, plan, "factory", "open_br_ping.bin", 16 * MB, p4=True)
        with self.assertRaises(LayoutError):
            check_flash_plan(args, plan, "factory", "open_br_ping.bin", 16 * MB)
        for bad in (plan.replace("0x2000 ", "0x0 "), plan.replace("40m", "80m")):
            with self.assertRaises(LayoutError):
                check_flash_plan(args, bad, "factory", "open_br_ping.bin", 16 * MB, p4=True)
        with self.assertRaises(LayoutError):
            check(parse(build(FACTORY)), "factory", 16 * MB, bootloader_size=0x6001, boot_offset=0x2000)

    def test_p4_ota_plan(self):
        options = "--flash-mode dio --flash-freq 40m --flash-size 16MB"
        files = {"0x2000": "bootloader/bootloader.bin", "0x8000": "partition_table/partition-table.bin",
                 "0xf000": "ota_data_initial.bin", "0x20000": "open_br_ping.bin"}
        args = {"flash_files": files, "write_flash_args": options.split()}
        plan = options + "\n" + "".join(f"{k} {v}\n" for k, v in files.items())

        def verify(manifest=args, response=plan, layout="ota", p4=True):
            check_flash_plan(manifest, response, layout, "open_br_ping.bin", 16 * MB, p4=p4)

        verify()
        with self.assertRaises(LayoutError):
            verify(layout="factory")
        with self.assertRaises(LayoutError):
            verify(p4=False)
        # Independently corrupt each manifest. Neither may erase storage or write ota_1.
        for bad in (plan.replace("0x2000 ", "0x0 "), plan.replace("40m", "80m"),
                    plan.replace("16MB", "8MB"), plan.replace("0xf000 ota_data_initial.bin\n", ""),
                    plan.replace("0xf000", "0x500000"), plan.replace("0x20000 ", "0x220000 "),
                    plan + "0x220000 open_br_ping.bin\n", plan + "0x9000 nvs.bin\n"):
            lines = bad.splitlines()
            manifest = {"write_flash_args": lines[0].split(), "flash_files": dict(line.split() for line in lines[1:])}
            with self.subTest(response=bad), self.assertRaises(LayoutError):
                verify(response=bad)
            with self.subTest(manifest=manifest), self.assertRaises(LayoutError):
                verify(manifest=manifest)

    def test_p4_ota_size_limits(self):
        entries = parse(build(OTA))
        self.assertEqual(check(entries, "ota", 16 * MB, 2 * MB, 0x6000, boot_offset=0x2000), 2 * MB)
        with self.assertRaisesRegex(LayoutError, "bootloader overlaps partition table"):
            check(entries, "ota", 16 * MB, 2 * MB, 0x6001, boot_offset=0x2000)
        with self.assertRaisesRegex(LayoutError, "exceeds"):
            check(entries, "ota", 16 * MB, 2 * MB + 1, 0x6000, boot_offset=0x2000)

    def test_serial_flash_plan(self):
        options = "--flash-mode dio --flash-freq 80m --flash-size 8MB"
        files = {"0x0": "bootloader/bootloader.bin", "0x8000": "partition_table/partition-table.bin",
                 "0xf000": "ota_data_initial.bin", "0x20000": "open_br_ping.bin"}
        response = options + "\n" + "".join(f"{k} {v}\n" for k, v in files.items())
        args = {"flash_files": files, "write_flash_args": options.split()}
        def verify(plan):
            check_flash_plan(args, plan, "ota", "open_br_ping.bin", 8 * MB)
        verify(response)
        for plan in (response + "0x9000 nvs.bin\n", response.replace("0xf000", "0x500000"),
                     response.replace("8MB", "8MB --erase-all"), response.replace("8MB", "16MB"), ""):
            with self.subTest(plan=plan), self.assertRaises(LayoutError):
                verify(plan)
        args["write_flash_args"].append("-e")
        with self.assertRaises(LayoutError):
            verify(response)

    def test_flasher_args(self):
        base = {"0x0": "bootloader/bootloader.bin", "0x8000": "partition_table/partition-table.bin",
                "0x20000": "open_br_ping.bin"}
        check_flasher_args({"flash_files": base}, "factory", "open_br_ping.bin")
        ota = dict(base, **{"0xf000": "ota_data_initial.bin"})
        check_flasher_args({"flash_files": ota}, "ota", "open_br_ping.bin")
        for args, layout in [(base, "ota"), (ota, "factory"),
                             (dict(ota, **{"0x220000": "open_br_ping.bin"}), "ota"),
                             (dict(base, **{"0x500000": "br_lab.bin"}), "factory")]:
            with self.subTest(args=args, layout=layout), self.assertRaises(LayoutError):
                check_flasher_args({"flash_files": args}, layout, "open_br_ping.bin")


GENERATOR = Path(os.environ.get("IDF_PATH", "")) / "components/partition_table/gen_esp32part.py"


@unittest.skipUnless(GENERATOR.is_file(), "full ESP-IDF partition generator unavailable")
class Generated(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = os.environ.get("IDF_PYTHON_ENV_PATH")
        cls.python = Path(env) / "bin/python" if env else Path(sys.executable)
        if not cls.python.is_file() or subprocess.run(
                [cls.python, "-c", "import rich_click"], stderr=subprocess.DEVNULL).returncode:
            raise RuntimeError("ESP-IDF partition tests need rich_click. Source tools/lab-env.sh or ESP-IDF export.sh.")

    def generate(self, name, flash):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "table.bin"
            subprocess.run([self.python, str(GENERATOR), "--quiet", "--flash-size", flash, str(ROOT / name), str(out)],
                           check=True)
            return out.read_bytes()

    def test_idf_generated_tables(self):
        for flash in ("8MB", "16MB"):
            check(parse(self.generate("partitions.csv", flash)), "factory", int(flash[:-2]) * MB)
            check(parse(self.generate("partitions-ota.csv", flash)), "ota", int(flash[:-2]) * MB)

    def test_builder_matches_idf(self):
        self.assertEqual(build(sorted(OTA, key=lambda r: r[3])),
                         self.generate("partitions-ota.csv", "8MB"))
        self.assertEqual(build(sorted(FACTORY, key=lambda r: r[3])), self.generate("partitions.csv", "8MB"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
