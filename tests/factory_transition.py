"""Exercise offline app-slot comparison using synthetic factory readbacks."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import factory_transition as transition
from ota_layout import LAYOUTS, MB, LayoutError, build as layout
from qualify_targets import image
from qualify_fleet import INPUTS


LINKS = {
    "s3": "esp32s3 uart=1 rx=17 tx=18 baud=460800",
    "waveshare": "esp32s3 uart=1 rx=17 tx=18 baud=460800",
    "mp10": "esp32s3 uart=1 rx=18 tx=17 baud=460800",
    "p4": "esp32p4 usb_cdc=303a:831a baud=460800",
}


def header(board):
    profile = "experiments/p4-router/p4.defaults" if board == "p4" else f"boards/{board}.defaults"
    flags = {}
    for line in (transition.ROOT / profile).read_text().splitlines():
        if line.startswith("CONFIG_"):
            key, value = line[7:].split("=", 1)
            if value != "n":
                flags[key] = "1" if value == "y" else value
    flags["ESPTOOLPY_FLASHSIZE"] = '"8MB"' if board == "s3" else '"16MB"'
    flags.update(PARTITION_TABLE_FILENAME='"partitions.csv"', PARTITION_TABLE_CUSTOM_FILENAME='"partitions.csv"',
                 PARTITION_TABLE_OFFSET="0x8000", PARTITION_TABLE_CUSTOM=1, PARTITION_TABLE_MD5=1)
    if board == "p4":
        flags.update(P4_ZBT2_USB_VID="0x303a", P4_ZBT2_USB_PID="0x831a",
                     P4_ZBT2_CDC_INTERFACE=0, P4_ZBT2_BAUDRATE=460800)
    else:
        flags.update(SOC_UART_HP_NUM=3, SOC_GPIO_PIN_COUNT=49, ESP_CONSOLE_USB_SERIAL_JTAG=1,
                     ETH_USE_SPI_ETHERNET=1, ETHERNET_SPI_SUPPORT=1,
                     OPENTHREAD_RADIO_SPINEL_UART=1, ETHERNET_SPI_DEV1_NONE=1)
        if board == "mp10":
            flags.update(ETHERNET_SPI_USE_CH390=1)
        else:
            flags.update(ETHERNET_SPI_USE_W5500=1, OPENTHREAD_RX_ON_WHEN_IDLE=1)
    return "".join(f"#define CONFIG_{key} {value}\n" for key, value in flags.items())


def boot(stamp=0, version=1):
    data = bytearray(128)
    data[0], data[23], data[28], data[32] = 0xe9, 1, 80, 0x50
    data[36], data[72], data[-1] = version, stamp, version ^ stamp
    return data + sha256(data).digest()


class Transition(unittest.TestCase):
    def test_boot_difference(self):
        self.assertEqual(transition.boot_difference(boot(), boot()), "identical")
        self.assertEqual(transition.boot_difference(boot(), boot(1)), "timestamp_and_trailer_only")
        self.assertEqual(transition.boot_difference(boot(), boot(1, 2)), "other_changes")
        with self.assertRaisesRegex(ValueError, "digest"):
            transition.boot_difference(boot(), boot()[:-1] + b"x")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.evidence = self.root / "installation"
        self.evidence.mkdir()
        self.board = "mp10"
        self.build = self.root / "build-mp10"
        self.build.mkdir()
        self.app = image(self.board)
        self.table = layout(LAYOUTS["factory"])
        (self.build / "open_br_ping.elf").write_bytes(self.board.encode())
        (self.build / "config").mkdir()
        (self.build / "config/sdkconfig.h").write_text(header(self.board))
        (self.build / "CMakeCache.txt").write_text(
            "LAB_BOARD:STRING=mp10\nLAB_OTA:BOOL=OFF\nLAB_SRP:BOOL=OFF\nLAB_SRP_MDNS:BOOL=OFF\n")
        identity = "app_elf_sha256=" + sha256(self.board.encode()).hexdigest()
        self.status = identity + f"\nhost={LINKS[self.board]} role=router channel=20 rcp=test\n"
        log = ["board=mp10 " + identity]
        for name, data in zip(transition.FLASH, (b"boot", self.table, self.app)):
            path = self.build / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
            log.append(f"{sha256(data).hexdigest()} {len(data)} {name}")
        (self.evidence / "mp10.candidate").write_text("\n".join(log))
        (self.evidence / "mp10.status").write_text(self.status)
        for ext in ("pt", "freshpt"):
            (self.evidence / ("mp10." + ext)).write_bytes(self.table)

    def installed(self):
        return transition.installed(self.root, self.evidence, self.board)

    def slot(self, data):
        (self.evidence / "mp10.before.bin").write_bytes(data)
        (self.evidence / "mp10.before.sha256").write_text(sha256(data).hexdigest())
        matched, digest = transition.check_slot(self.evidence, self.board, self.app)
        self.assertEqual(digest, sha256(data).hexdigest())
        return matched

    def test_readback(self):
        self.assertEqual(self.installed()[0], self.app)
        self.assertTrue(self.slot(self.app.ljust(2 * MB, b"x")))
        self.assertFalse(self.slot(image("waveshare").ljust(2 * MB, b"x")))
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.slot(self.app)
        self.assertTrue(self.slot(self.app.ljust(2 * MB, b"x")))
        (self.evidence / "mp10.before.sha256").write_text("0" * 64)
        with self.assertRaisesRegex(ValueError, "corrupt"):
            transition.check_slot(self.evidence, self.board, self.app)

    def test_board_binding(self):
        status = self.evidence / "mp10.status"
        for bad in (self.status * 2, self.status.replace("rx=18", "rx=4"), self.status.replace("sha256=", "sha256=0")):
            status.write_text(bad)
            with self.assertRaises((SystemExit, ValueError)):
                self.installed()
        status.write_text(self.status)
        (self.build / "open_br_ping.bin").write_bytes(image("waveshare"))
        with self.assertRaisesRegex(SystemExit, "ELF"):
            self.installed()

    def test_current_radio_status(self):
        original, current = self.root / "original.status", self.root / "current.status"
        elf = sha256(self.board.encode()).hexdigest()
        for board in ("mp10", "p4"):
            (self.build / "config/sdkconfig.h").write_text(header(board))
            flags = transition.read_flags(self.build)
            status = self.status.replace(LINKS[self.board], LINKS[board])
            for role in ("disabled", "detached", "child", "router", "leader"):
                original.write_text(status)
                current.write_bytes(status.replace("router channel=20", role + " channel=11").replace(
                    "\n", "\r\n").encode())
                transition.check_current_status(current, original, flags, elf)
            for old, new in (("router", "invalid"), ("channel=20", "channel=999"),
                             ("host=", "ESP-ROM: reset\nhost="), ("rcp=test", "rcp=other"),
                             ("rcp=test", "rcp=Unknown"), ("rcp=test", "rcp=test\x00"),
                             ("rcp=test", "rcp=" + "x" * 127), ("rcp=test", "rcp=" + "é" * 64)):
                bad = status.replace(old, new)
                for a, b in ((status, bad), (bad, status), (bad, bad)):
                    if a == b and new == "rcp=other":
                        continue  # Matching, valid versions are allowed.
                    original.write_text(a)
                    current.write_text(b)
                    with self.subTest(board=board, replacement=new), self.assertRaises(ValueError):
                        transition.check_current_status(current, original, flags, elf)

    def test_tables(self):
        (self.evidence / "mp10.freshpt").write_bytes(layout(LAYOUTS["ota"]))
        with self.assertRaisesRegex(ValueError, "readback"):
            self.installed()
        (self.build / transition.FLASH[1]).write_bytes(layout(LAYOUTS["ota"]))
        with self.assertRaises(LayoutError):
            self.installed()

    def test_stale_or_linked_inputs(self):
        log = self.evidence / "mp10.candidate"
        log.write_text(log.read_text() + "\n" + log.read_text().splitlines()[-1])
        with self.assertRaisesRegex(ValueError, "artifacts changed"):
            self.installed()
        log.unlink()
        log.symlink_to(self.evidence / "mp10.status")
        with self.assertRaisesRegex(ValueError, "linked"):
            self.installed()

    def test_four_board_comparison(self):
        candidate = self.root / "candidate"
        logs = candidate / "build-fleet-qualification"
        logs.mkdir(parents=True)
        readback = self.root / "readback"
        readback.mkdir()
        report = dict(scope=transition.SCOPE, checkout=dict(commit="c"*40, dirty=False), builds=[])
        for name in transition.LOGS:
            (logs / (name + ".log")).write_text(name)
        for board in transition.PROFILES:
            lock = candidate / {"mp10": "dependencies.mp10.lock", "p4": "experiments/p4-router/dependencies.esp32p4.lock"
                                }.get(board, "dependencies.lock")
            lock.parent.mkdir(parents=True, exist_ok=True)
            lock.write_bytes(b"lock")
            for new in (False, True):
                base = candidate if new else self.root
                build = base / transition.build_directory(board, btmf=new)
                build.mkdir(exist_ok=True)
                for key in INPUTS:
                    path = build / key
                    path.parent.mkdir(exist_ok=True)
                    path.write_text("fixture")
                project = candidate / "build-p4-btmf-project" if board == "p4" else candidate
                (build / "project_description.json").write_text(json.dumps(dict(
                    project_path=str(project), build_dir=str(build), config_file=str(build / "sdkconfig"),
                    idf_path=str(self.root))))
                cache = f"LAB_BOARD:STRING={board}\n"
                for flag in ("SRP", "SRP_MDNS", "BBR", "BTMF", "FAST_NUD", "OTA", "OTA_RECOVERY", "USB_RECOVERY"):
                    enabled = new and flag in ("SRP", "SRP_MDNS", "BBR", "BTMF")
                    cache += f"LAB_{flag}:BOOL={'ON' if enabled else 'OFF'}\n"
                (build / "CMakeCache.txt").write_text(cache)
                elf = f"{board}-{new}".encode()
                (build / "open_br_ping.elf").write_bytes(elf)
                body = bytearray(image(board, flash=0x3f if board == "s3" else (0x40 if board == "p4" else 0x4f))[:-32])
                body[176:208] = sha256(elf).digest()
                app = bytes(body) + sha256(body).digest()
                identity = "app_elf_sha256=" + sha256(elf).hexdigest()
                log = [f"board={board} {identity}"]
                for name, data in zip(transition.FLASH, (boot(int(new)), self.table, app)):
                    path = build / name
                    path.parent.mkdir(exist_ok=True)
                    path.write_bytes(data)
                    log.append(f"{sha256(data).hexdigest()} {len(data)} {name}")
                (build / "config/sdkconfig.h").write_text(header(board))
                if new:
                    (logs / f"btmf-{board}.log").write_text("\n".join(log))
                    report["builds"].append(transition.record(candidate, logs, self.root, board))
                    continue
                (self.evidence / (board + ".candidate")).write_text("\n".join(log))
                (self.evidence / (board + ".freshpt")).write_bytes(self.table)
                for folder in (self.evidence, readback):
                    (folder / (board + ".pt")).write_bytes(self.table)
                    (folder / (board + ".status")).write_text(identity + f"\nhost={LINKS[board]} role=router channel=20 rcp=test\n")
                    data = (app if folder == readback else b"prior").ljust(2 * MB, b"x")
                    (folder / (board + ".before.bin")).write_bytes(data)
                    (folder / (board + ".before.sha256")).write_text(sha256(data).hexdigest())
        report["logs"] = {p.name: transition.digest(p) for p in logs.glob("*.log")}
        (logs / "report.json").write_text(json.dumps(report))

        with self.assertRaisesRegex(ValueError, "qualification digest mismatch"):
            transition.compare(self.root, candidate, self.evidence, readback, report_sha256="0"*64)
        pin = transition.digest(logs / "report.json")

        def compare(directory=None, expected=pin):
            with patch.object(transition, "git", side_effect=["c"*40, ""]), patch.object(transition, "check_p4_stage"):
                result = transition.compare(self.root, candidate, self.evidence, directory, report_sha256=expected)
                self.assertEqual(result["report_sha256"], expected)
                return result["boards"]

        self.assertTrue(all(not r["readback_checked"] and r["readback_slot_sha256"] is None
                            for r in compare().values()))
        rows = compare(readback)
        for board, row in rows.items():
            for folder, key in ((self.evidence, "historical_slot_sha256"), (readback, "readback_slot_sha256")):
                self.assertEqual(row[key], transition.digest(folder / (board + ".before.bin")))
        self.assertEqual(set(rows), set(transition.PROFILES))
        self.assertTrue(all(r["readback_checked"] and not r["historical_slot_matches_installed"] for r in rows.values()))
        status = readback / "p4.status"
        original = status.read_text()
        status.write_text(original.replace("rcp=test", "rcp=changed"))
        with self.assertRaisesRegex(ValueError, "radio version changed"):
            compare(readback)
        status.write_text(original)

        # Recompute the full-slot checksum in both cases. Only bytes beyond
        # the installed application's verified length may differ.
        slot = readback / "mp10.before.bin"
        length = (self.build / "open_br_ping.bin").stat().st_size
        original = slot.read_bytes()
        for offset in (length - 1, length):
            changed = bytearray(original)
            changed[offset] ^= 1
            slot.write_bytes(changed)
            checksum = sha256(changed).hexdigest()
            (readback / "mp10.before.sha256").write_text(checksum)
            if offset < length:
                with self.assertRaisesRegex(ValueError, "not the installed"):
                    compare(readback)
            else:
                self.assertNotEqual(checksum, rows["mp10"]["readback_slot_sha256"])
                self.assertEqual(compare(readback)["mp10"]["readback_slot_sha256"], checksum)
        # Keep each altered installation internally consistent. The board
        # defaults must still rule out another host's wiring or driver.
        wrong_uart = header("mp10").replace("LAB_RCP_RX 18", "LAB_RCP_RX 17").replace("LAB_RCP_TX 17", "LAB_RCP_TX 18")
        for board, bad, link in (
            ("mp10", header("mp10").replace("partitions.csv", "partitions-ota.csv", 1), LINKS["mp10"]),
            ("waveshare", header("waveshare").replace("0x8000", "0x9000"), LINKS["waveshare"]),
            ("p4", header("p4") + "#define CONFIG_BOOTLOADER_APP_ANTI_ROLLBACK 1\n", LINKS["p4"]),
            ("s3", header("s3").replace("PARTITION_TABLE_MD5 1", "PARTITION_TABLE_MD5 0"), LINKS["s3"]),
            ("s3", header("s3") + "#define CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM 1\n", LINKS["s3"]),
            ("p4", header("p4") + "#define CONFIG_OPENTHREAD_RADIO_SPINEL_UART 1\n", LINKS["p4"]),
            ("mp10", header("mp10").replace("ETH_USE_SPI_ETHERNET 1", "ETH_USE_SPI_ETHERNET 0"), LINKS["mp10"]),
            ("waveshare", header("waveshare").replace("ETHERNET_SPI_SUPPORT 1", "ETHERNET_SPI_SUPPORT 0"), LINKS["waveshare"]),
            ("mp10", wrong_uart, LINKS["waveshare"]),
            ("waveshare", header("waveshare").replace("W5500", "CH390"), LINKS["waveshare"]),
            ("p4", header("p4").replace("0x831a", "0x831b"), LINKS["p4"].replace("831a", "831b")),
        ):
            self.assertNotEqual(bad, header(board))
            config = self.root / transition.build_directory(board) / "config/sdkconfig.h"
            status = self.evidence / (board + ".status")
            original = status.read_text()
            config.write_text(bad)
            status.write_text(original.replace(LINKS[board], link))
            with self.subTest(board=board, source="installed"), self.assertRaises((ValueError, SystemExit)):
                compare()
            config.write_text(header(board))
            status.write_text(original)

            # Rebind the qualification digest so a stale report cannot
            # accidentally make the candidate rejection test pass.
            config = candidate / transition.build_directory(board, btmf=True) / "config/sdkconfig.h"
            altered = deepcopy(report)
            row = next(row for row in altered["builds"] if row["board"] == board)
            config.write_text(bad)
            row["inputs"]["config/sdkconfig.h"] = transition.digest(config)
            (logs / "report.json").write_text(json.dumps(altered))
            with self.subTest(board=board, source="candidate"), self.assertRaises((ValueError, SystemExit)):
                compare(expected=transition.digest(logs / "report.json"))
            config.write_text(header(board))
            (logs / "report.json").write_text(json.dumps(report))
        with self.assertRaisesRegex(ValueError, "reused"):
            compare(self.evidence)
        for suffix in (".before.bin", ".before.sha256"):
            (readback / ("waveshare" + suffix)).write_bytes((readback / ("mp10" + suffix)).read_bytes())
        with self.assertRaisesRegex(ValueError, "not the installed"):
            compare(readback)
        path = candidate / "build-btmf-mp10/CMakeCache.txt"
        path.write_text(path.read_text().replace("mp10", "waveshare"))
        with self.assertRaisesRegex(ValueError, "unexpected"):
            compare()

    def test_report_source(self):
        directory = self.root / "build-fleet-qualification"
        directory.mkdir()
        report = dict(scope=transition.SCOPE, checkout=dict(commit="a"*40, dirty=False))
        (directory / "report.json").write_text(json.dumps(report))
        for answers in (["b"*40], ["a"*40, " M main/main.c"]):
            with patch.object(transition, "git", side_effect=answers), self.assertRaisesRegex(ValueError, "checkout"):
                transition.compare(self.root, self.root, self.evidence)


if __name__ == "__main__":
    unittest.main()
