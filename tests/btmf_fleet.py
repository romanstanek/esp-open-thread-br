"""Offline checks for the four distinct Backbone TMF build profiles."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import btmf_fleet


BUILDS = {"s3": "build-btmf-s3", "waveshare": "build-btmf-waveshare",
          "mp10": "build-btmf-mp10", "p4": "build-p4-btmf"}
FLAGS = """LAB_BBR:BOOL=ON
LAB_BOARD:STRING={board}
LAB_BTMF:BOOL=ON
LAB_FAST_NUD:BOOL=OFF
LAB_OTA:BOOL=OFF
LAB_OTA_RECOVERY:BOOL=OFF
LAB_SRP:BOOL=ON
LAB_SRP_MDNS:BOOL=ON
LAB_USB_RECOVERY:BOOL=OFF
"""


class Stage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        project = Path(__file__).resolve().parents[1]
        self.stage = self.root / "build-p4-btmf-project"
        for name in ("main", "boards", "experiments/p4-router"):
            (self.root / name).mkdir(parents=True)
        for name in ("main", "boards", "managed_components"):
            (self.stage / name).mkdir(parents=True)
        for pattern in ("CMakeLists.txt", "partitions.csv", "main/CMakeLists.txt",
                        "main/*.c", "main/*.cpp", "main/*.h", "boards/split_browse.cmake",
                        "boards/btmf.cmake", "boards/btmf_udp.cmake", "boards/first_ra.cmake",
                        "boards/echo_reply.cmake", "boards/echo_queue.cmake", "boards/frag_timeouts.cmake"):
            for path in project.glob(pattern):
                relative = path.relative_to(project)
                shutil.copyfile(path, self.root / relative)
                shutil.copyfile(path, self.stage / relative)
        for name in ("main/idf_component.yml", "boards/p4.defaults", "dependencies.esp32p4.lock"):
            source = Path("experiments/p4-router") / Path(name).name
            shutil.copyfile(project / source, self.root / source)
            shutil.copyfile(project / source, self.stage / name)
        defaults = self.root / "sdkconfig.defaults"
        shutil.copyfile(project / defaults.name, defaults)
        with defaults.open("ab") as stream:
            stream.write(b"\nCONFIG_OPENTHREAD_TASK_SIZE=123\n# CONFIG_ETHERNET_SPI_ preserved\n")
        filtered = subprocess.check_output([
            "grep", "-vE", "^CONFIG_(ESP_CONSOLE_USB_SERIAL_JTAG|OPENTHREAD_RADIO_SPINEL_UART|"
            "OPENTHREAD_TASK_SIZE|ETH_USE_SPI_ETHERNET|ETHERNET_SPI_)", defaults])
        (self.stage / defaults.name).write_bytes(filtered)

    def test_exact_project_and_each_staged_input(self):
        btmf_fleet.check_p4_stage(self.root)
        for path in self.stage.rglob("*"):
            if not path.is_file():
                continue
            data = path.read_bytes()
            path.write_bytes(data + b"\n")
            with self.subTest(file=path.name), self.assertRaises(ValueError):
                btmf_fleet.check_p4_stage(self.root)
            path.write_bytes(data)
        shutil.copyfile(self.root / "sdkconfig.defaults", self.stage / "sdkconfig.defaults")
        with self.assertRaises(ValueError):
            btmf_fleet.check_p4_stage(self.root)

    def test_initial_ra_staging_and_legacy_project(self):
        for project in (self.stage, self.root):
            (project / "boards/frag_timeouts.cmake").unlink()
            with self.assertRaises(ValueError):
                btmf_fleet.check_p4_stage(self.root)
        for project in (self.stage, self.root):
            (project / "boards/btmf.cmake").write_text('include("echo_queue.cmake")\n')
        btmf_fleet.check_p4_stage(self.root)
        for project in (self.stage, self.root):
            (project / "boards/echo_queue.cmake").unlink()
            with self.assertRaises(ValueError):
                btmf_fleet.check_p4_stage(self.root)
        for project in (self.stage, self.root):
            (project / "boards/btmf.cmake").write_text('include("echo_reply.cmake")\n')
        btmf_fleet.check_p4_stage(self.root)
        for project in (self.stage, self.root):
            (project / "boards/echo_reply.cmake").unlink()
            with self.assertRaises(ValueError):
                btmf_fleet.check_p4_stage(self.root)
        for project in (self.stage, self.root):
            (project / "boards/btmf.cmake").write_text('include("first_ra.cmake")\n')
        btmf_fleet.check_p4_stage(self.root)
        for project in (self.stage, self.root):
            (project / "boards/first_ra.cmake").unlink()
            with self.assertRaises(ValueError):
                btmf_fleet.check_p4_stage(self.root)
        # An older retained candidate has no reference to this generator.
        for project in (self.stage, self.root):
            (project / "boards/btmf.cmake").write_text("# historical BTMF\n")
        btmf_fleet.check_p4_stage(self.root)

    def test_ota_project_inputs_and_isolation(self):
        project = Path(__file__).resolve().parents[1]
        ota_inputs = ("partitions-ota.csv", "sdkconfig.ota.defaults")
        for name in ota_inputs:
            shutil.copyfile(project / name, self.root / name)
        for profile in ("ota", "ota-recovery"):
            stage = self.root / f"build-p4-{profile}-project"
            with self.assertRaises(ValueError):
                btmf_fleet.check_p4_stage(self.root, profile)
            shutil.copytree(self.stage, stage)
            for path in (stage / "boards").glob("*.cmake"):
                path.unlink()
            for name in ota_inputs:
                shutil.copyfile(self.root / name, stage / name)
            btmf_fleet.check_p4_stage(self.root, profile)
            for name in (*ota_inputs, "partitions.csv", "sdkconfig.defaults", "main/main.c",
                         "main/usb_recovery.h", "boards/p4.defaults", "dependencies.esp32p4.lock"):
                path = stage / name
                data = path.read_bytes()
                path.unlink()
                with self.subTest(profile=profile, missing=name), self.assertRaises(ValueError):
                    btmf_fleet.check_p4_stage(self.root, profile)
                path.write_bytes(data + b"\n")
                with self.subTest(profile=profile, stale=name), self.assertRaises(ValueError):
                    btmf_fleet.check_p4_stage(self.root, profile)
                path.write_bytes(data)
            for extra in ("boards/split_browse.cmake", "boards/btmf.cmake", "boards/btmf_udp.cmake",
                          "boards/first_ra.cmake", "boards/echo_reply.cmake", "boards/echo_queue.cmake", "boards/frag_timeouts.cmake"):
                shutil.copyfile(self.root / extra, stage / extra)
                with self.subTest(profile=profile, extra=extra), self.assertRaises(ValueError):
                    btmf_fleet.check_p4_stage(self.root, profile)
                (stage / extra).unlink()
            path = stage / "sdkconfig.ota.defaults"
            path.unlink()
            path.symlink_to(self.root / path.name)
            with self.assertRaises(ValueError):
                btmf_fleet.check_p4_stage(self.root, profile)
        btmf_fleet.check_p4_stage(self.root, "btmf")
        for name in ota_inputs:
            shutil.copyfile(self.root / name, self.stage / name)
            with self.subTest(extra=name), self.assertRaises(ValueError):
                btmf_fleet.check_p4_stage(self.root)
            (self.stage / name).unlink()

    def test_unknown_profile(self):
        for profile in ("", "router", "OTA", "recovery", "mdns", "../btmf", None):
            with self.subTest(profile=profile), self.assertRaisesRegex(ValueError, "unsupported P4 stage profile"):
                btmf_fleet.check_p4_stage(self.root, profile)

    def test_missing_extra_and_linked_inputs(self):
        for name in ("main/obsolete.h", "main/old.c", "boards/old.cmake", "sdkconfig"):
            extra = self.stage / name
            extra.touch()
            with self.subTest(extra=name), self.assertRaises(ValueError):
                btmf_fleet.check_p4_stage(self.root)
            extra.unlink()
        path = self.stage / "main/main.c"
        path.unlink()
        with self.assertRaises(ValueError):
            btmf_fleet.check_p4_stage(self.root)
        path.symlink_to(self.root / "main/main.c")
        with self.assertRaises(ValueError):
            btmf_fleet.check_p4_stage(self.root)
        path.unlink()
        shutil.copyfile(self.root / "main/main.c", path)
        for path in (self.stage / "main", self.stage / "boards", self.stage):
            moved = path.with_name("moved")
            path.rename(moved)
            path.symlink_to(moved)
            with self.subTest(directory=path.name), self.assertRaises(ValueError):
                btmf_fleet.check_p4_stage(self.root)
            path.unlink()
            moved.rename(path)


class Fleet(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.builds = {board: self.root / name for board, name in BUILDS.items()}
        self.digests = {board: f"{i:064x}" for i, board in enumerate(BUILDS, 1)}
        for board, build in self.builds.items():
            build.mkdir()
            self.cache(board, FLAGS.format(board=board))

    def cache(self, board, flags):
        (self.builds[board] / "CMakeCache.txt").write_text(
            "// Profile settings\nCMAKE_BUILD_TYPE:STRING=Release\n" + flags, encoding="ascii")

    def verify(self, status_dir=None):
        by_path = {build: board for board, build in self.builds.items()}
        seen = []

        def artifact(build, status_log, *, fleet_root):
            self.assertEqual(fleet_root, self.root)
            board = by_path[build]
            seen.append(board)
            self.assertEqual(status_log, None if status_dir is None else status_dir / f"{board}.log")
            return self.digests[board]

        with patch.object(btmf_fleet, "verify", side_effect=artifact):
            result = (btmf_fleet.verify_fleet(self.root) if status_dir is None
                      else btmf_fleet.verify_fleet(self.root, status_dir))
        self.assertCountEqual(seen, BUILDS.keys())
        return result

    def test_each_artifact_once_with_matching_optional_log(self):
        self.assertEqual(self.verify(), self.digests)
        logs = self.root / "status"
        logs.mkdir()
        for board in BUILDS:
            (logs / f"{board}.log").touch()
        self.assertEqual(self.verify(logs), self.digests)

    def test_each_setting_is_required_unique_and_correct(self):
        for board in BUILDS:
            original = FLAGS.format(board=board)
            for line in original.splitlines(keepends=True):
                key, value = line.strip().split("=")
                wrong = {"ON": "OFF", "OFF": "ON"}.get(value, "waveshare" if board == "s3" else "s3")
                for mutation, replacement in (("missing", ""), ("duplicate", line * 2),
                                              ("mismatch", f"{key}={wrong}\n")):
                    with self.subTest(board=board, key=key, mutation=mutation):
                        self.cache(board, original.replace(line, replacement))
                        with self.assertRaises(ValueError):
                            self.verify()
            self.cache(board, original)

    def attachment_logs(self):
        for i, (board, build) in enumerate(self.builds.items(), 1):
            if board == "p4":
                host = "esp32p4 usb_cdc=303a:831a baud=460800"
                options = dict(IDF_TARGET='"esp32p4"', P4_ZBT2_USB_VID="0x303a",
                               P4_ZBT2_USB_PID="0x831a", P4_ZBT2_BAUDRATE=460800)
            else:
                rx, tx = (18, 17) if board == "mp10" else (17, 18)
                host = f"esp32s3 uart=1 rx={rx} tx={tx} baud=460800"
                options = dict(IDF_TARGET='"esp32s3"', LAB_RCP_UART=1, LAB_RCP_RX=rx,
                               LAB_RCP_TX=tx, LAB_RCP_BAUD=460800)
            (build / "config").mkdir()
            (build / "config/sdkconfig.h").write_text("".join(
                f"#define CONFIG_{k} {v}\n" for k, v in options.items()))
            role = "leader" if i == 1 else "router"
            key = "p4_boot_id" if board == "p4" else "uart_boot_id"
            (build / "open_br_ping.elf").write_bytes(f"{key}=%016llx\n\0".encode())
            data = (f"app_elf_sha256={self.digests[board]}\nhost={host} role={role} channel=20 rcp=test\n"
                    f"thread_router rloc16={i*1024:04x} partition=12\n{key}={i:016x}\nNext boot: idle\n"
                    "open-br> ot txpower\n-4 dBm\nDone\n")
            if board == "p4":
                data += ("open-br> lab usb\nusb ready=1 fault=0 halted=0 disconnects=0 errors=0 overflows=0 "
                         "tx_failures=0 attempts=0 reopens=0 restore_requests=0\n")
            (self.root / f"{board}.log").write_text(data)

    def test_attachment_boot_identity(self):
        self.attachment_logs()
        for board, build in self.builds.items():
            path = self.root / f"{board}.log"
            data = path.read_text()
            line = next(row for row in data.splitlines(keepends=True) if "_boot_id=" in row)
            other = "uart_boot_id" if board == "p4" else "p4_boot_id"
            for replacement in ("", line * 2, line[:-2] + "A\n", line[:-2] + "\n",
                                other + "=" + line.split("=")[1], "unexpected row\n" + line):
                path.write_text(data.replace(line, replacement))
                with self.subTest(board=board, replacement=replacement), self.assertRaises(ValueError):
                    btmf_fleet.check_attachment(self.root, self.root, self.digests)
            # Mixed generations must be checked against each individual ELF.
            (build / "open_br_ping.elf").write_bytes(b"legacy")
            path.write_text(data)
            with self.subTest(board=board, legacy=True), self.assertRaises(ValueError):
                btmf_fleet.check_attachment(self.root, self.root, self.digests)
            path.write_text(data.replace(line, ""))
            btmf_fleet.check_attachment(self.root, self.root, self.digests)

    def test_attachment(self):
        self.attachment_logs()

        def check():
            btmf_fleet.check_attachment(self.root, self.root, self.digests)

        check()
        for board, old, new in [
                ("s3", "role=leader", "role=router"), ("mp10", "rx=18 tx=17", "rx=17 tx=18"),
                ("mp10", "channel=20", "channel=21"), ("waveshare", "partition=12", "partition=13"),
                ("p4", "1000 partition", "0400 partition"), ("p4", "role=router", "role=leader"),
                ("p4", "rcp=test", "rcp=unknown"), ("p4", "role=router", "role=child"),
                ("p4", "ready=1", "ready=0"), ("p4", "fault=0", "fault=1"),
                ("p4", "halted=0", "halted=1"), ("p4", "usb ready", "missing")]:
            path = self.root / f"{board}.log"
            original = path.read_text()
            path.write_text(original.replace(old, new))
            with self.subTest(board=board, field=old), self.assertRaises(ValueError):
                check()
            path.write_text(original)

    def test_txpower_is_a_fresh_read(self):
        path = self.root / "s3.log"
        boot = "Next boot: idle\n"
        read = "ot txpower\n0 dBm\nDone\n"
        for value in ("-128", "0", "127"):
            path.write_text(boot + read.replace("0 dBm", value + " dBm") + "open-br> ")
            btmf_fleet.check_radio("s3", path)
        for bad in (boot, read + boot, read + boot + read, boot + read * 2,
                    boot + read.replace("txpower", "txpower 0"),
                    boot + read.replace("Done", "Error 6: InvalidArgs"),
                    boot + read.replace("Done", ""), boot + read + "Done\n",
                    boot + "ot txpower\nError 28: ResponseTimeout\n",
                    *(boot + read.replace("0 dBm", value)
                      for value in ("-129 dBm", "128 dBm", "-0 dBm", "01 dBm", "+1 dBm", "0", "0 dB"))):
            path.write_text(bad)
            with self.subTest(capture=bad), self.assertRaises(ValueError):
                btmf_fleet.check_radio("s3", path)

    def test_usb_status_follows_probe_and_has_clean_history(self):
        path = self.root / "p4.log"
        boot = "Next boot: idle\n"
        probe = "ot txpower\n2 dBm\nDone\n"
        usb = ("lab usb\nusb ready=1 fault=0 halted=0 disconnects=0 errors=0 overflows=0 "
               "tx_failures=0 attempts=0 reopens=0 restore_requests=0\n")
        path.write_text(boot + probe + usb)
        btmf_fleet.check_radio("p4", path)
        for field in "disconnects errors overflows tx_failures attempts reopens restore_requests".split():
            path.write_text(boot + probe + usb.replace(field + "=0", field + "=1"))
            with self.subTest(counter=field), self.assertRaises(ValueError):
                btmf_fleet.check_radio("p4", path)
        for bad in (boot + usb + probe, usb + boot + probe + usb, boot + probe + usb * 2,
                    boot + probe + usb.removeprefix("lab usb\n"), boot + probe):
            path.write_text(bad)
            with self.subTest(capture=bad), self.assertRaises(ValueError):
                btmf_fleet.check_radio("p4", path)

    def test_unexpected_experiment(self):
        self.cache("mp10", FLAGS.format(board="mp10") + "LAB_EXTRA:BOOL=ON\n")
        with self.assertRaises(ValueError):
            self.verify()

    def test_duplicate_elf_across_boards(self):
        self.digests["p4"] = self.digests["s3"]
        with self.assertRaises(ValueError):
            self.verify()


if __name__ == "__main__":
    unittest.main()
