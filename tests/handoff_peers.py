"""Synthetic firmware and Thread CLI captures only."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from handoff_matrix import _peer_roles
from handoff_peers import BOARDS, build_directory, digest, stable_peers

OMR = "fd23:4567::/64"


def profile(board, btmf=False):
    features = ("SRP", "SRP_MDNS", "BBR", "BTMF", "FAST_NUD", "OTA", "OTA_RECOVERY", "USB_RECOVERY")
    return f"LAB_BOARD:STRING={board}\n" + "".join(
        f"LAB_{key}:BOOL={'ON' if btmf and key in features[:4] else 'OFF'}\n" for key in features)


def fixture_build(root, board):
    build = root / build_directory(board)
    (build / "config").mkdir(parents=True)
    (build / "CMakeCache.txt").write_text(profile(board))
    elf = build / "open_br_ping.elf"
    elf.write_bytes(board.encode() + b"\0withdrawal_ra=%s cleanup=%s\n\0")
    if board == "p4":
        flags = dict(IDF_TARGET='"esp32p4"', P4_ZBT2_USB_VID="0x303a",
                     P4_ZBT2_USB_PID="0x831a", P4_ZBT2_BAUDRATE="460800")
        host = "host=esp32p4 usb_cdc=303a:831a"
    else:
        rx, tx = (18, 17) if board == "mp10" else (17, 18)
        flags = dict(IDF_TARGET='"esp32s3"', LAB_RCP_UART="1", LAB_RCP_RX=rx,
                     LAB_RCP_TX=tx, LAB_RCP_BAUD="460800")
        host = f"host=esp32s3 uart=1 rx={rx} tx={tx}"
    (build / "config/sdkconfig.h").write_text("".join(f"#define CONFIG_{k} {v}\n" for k, v in flags.items()))
    return elf, host


class Peers(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.before, self.after = (self.root / name for name in ("before", "after"))
        self.before.mkdir()
        self.after.mkdir()
        self.expected = {}
        for index, (label, board) in enumerate(BOARDS.items()):
            elf, host = fixture_build(self.root, board)
            role = "router" if index else "leader"
            rloc = index << 10
            status = (f"open-br> lab status\napp_elf_sha256={digest(elf)}\n"
                      f"{host} baud=460800 role={role} channel=20 rcp=test radio\n"
                      f"thread_router rloc16={rloc:04x} partition=17\n")
            log = (status + "ot ipaddr -v\n"
                   f"fd10::ff:fe00:{rloc:x} origin:thread plen:64 preferred:0 valid:1\n"
                   "fe80::a origin:thread plen:64 preferred:1 valid:1\n"
                   "fd99::b origin:slaac plen:64 preferred:1 valid:1\n"
                   f"fd23:4567:0:0:0:0:0:{index+1} origin:slaac plen:64 preferred:1 valid:1\nDone\n" + status)
            self.expected[label] = f"fd23:4567::{index+1}"
            for directory in (self.before, self.after):
                (directory / (label + ".log")).write_text(log)
        self.output = self.root / "private.json"

    def read(self, prefix=OMR, **kwargs):
        return stable_peers(self.before, self.after, prefix, self.root, **kwargs)

    def test_stable(self):
        self.assertEqual(self.read(), self.expected)
        for board in BOARDS.values():
            (self.root / build_directory(board)).rename(self.root / build_directory(board, True))
        with self.assertRaises(ValueError):
            self.read(btmf=True)
        for board in BOARDS.values():
            (self.root / build_directory(board, True) / "CMakeCache.txt").write_text(profile(board, True))
        self.assertEqual(self.read(btmf=True), self.expected)

    def test_status_boot_id_coverage(self):
        for label, board in BOARDS.items():
            key = "p4_boot_id" if board == "p4" else "uart_boot_id"
            tag = key + "=0123456789abcdef\n"
            elf = self.root / build_directory(board) / "open_br_ping.elf"
            old = digest(elf)
            elf.write_bytes(elf.read_bytes() + key.encode() + b"=%016llx\n\x00")
            paths = [directory / (label + ".log") for directory in (self.before, self.after)]
            bare = paths[0].read_text().replace(old, digest(elf))
            good = bare.replace("partition=17\n", "partition=17\n" + tag)
            for path in paths:
                path.write_text(bare)
            with self.assertRaises(ValueError):
                self.read()
            for path in paths:
                path.write_text(good)
            self.assertEqual(self.read(), self.expected)
            for bad in (good.replace(tag, "", 1), good.replace(tag, tag * 2, 1),
                        good.replace(tag, tag.replace("abcdef", "123456"))):
                paths[1].write_text(bad)
                with self.assertRaises(ValueError):
                    self.read()
            paths[1].write_text(good)

    def test_mixed_fleet_profile(self):
        cache = self.root / build_directory("p4") / "CMakeCache.txt"
        for contents in (profile("p4", True), profile("p4") + "LAB_BTMF:BOOL=ON\n",
                         profile("p4").replace("LAB_OTA:BOOL=OFF", "LAB_OTA:BOOL=ON")):
            cache.write_text(contents)
            with self.assertRaises(ValueError):
                self.read()

    def test_omr_locator_iid(self):
        original = (self.before / "p.log").read_text()

        def replace_peer(address):
            log = original.replace("fd23:4567:0:0:0:0:0:4", address)
            for directory in (self.before, self.after):
                (directory / "p.log").write_text(log)

        for tail in ("400", "fc00", "ffff"):
            with self.subTest(tail=tail):
                replace_peer(f"fd23:4567::ff:fe00:{tail}")
                with self.assertRaises(ValueError):
                    self.read()
        replace_peer("fd23:4567::ff:fe01:400")
        self.assertEqual(self.read()["p"], "fd23:4567::ff:fe01:400")

    def test_extra_router_locator(self):
        log = self.before / "s.log"
        original = log.read_text()

        def extra(locator):
            row = f"fd10::ff:fe00:{locator} origin:thread plen:64 preferred:0 valid:1\n"
            log.write_text(original.replace("Done", row + "Done"))

        extra("fc00")  # Leader ALOC is not a second router locator.
        self.assertEqual(self.read(), self.expected)
        extra("400")
        with self.assertRaises(ValueError):
            self.read()

    def test_malformed_or_changed(self):
        log = self.after / "p.log"
        good = log.read_text()
        host = "fd23:4567:0:0:0:0:0:4 origin:slaac plen:64 preferred:1 valid:1"
        for old, new in [
            ("Done", ""), ("Done", "Done\nDone"), ("ipaddr -v", "ipaddr"),
            ("test radio", "unknown"), ("303a:831a", "303a:831b"),
            ("app_elf_sha256=", "app_elf_sha256=1"), ("partition=17", "partition=80"),
            ("role=router", "role=leader"), ("channel=20", "channel=21"),
            ("fe00:c00", "fe00:400"), ("fd10::", "fd11::"),
            (host, ""), (host, host.replace(":4 ", ":5 ")), (host, host.replace(":4 ", ":4%en0 ")),
            (host, host.replace("slaac", "manual")), (host, host.replace("64", "63")),
            (host, host.replace("valid:1", "valid:0")), (host, host.replace("preferred:1", "preferred:0")),
            (host, host + "\n" + host), (host, host + "\n" + host.replace(":4 ", ":5 ")),
        ]:
            with self.subTest(old=old, new=new):
                self.assertIn(old, good)
                log.write_text(good.replace(old, new, 1))
                with self.assertRaises(ValueError):
                    self.read()

    def test_inconsistent_fleet(self):
        good = (self.after / "p.log").read_text()
        for old, new in [("partition=17", "partition=18"), ("channel=20", "channel=21"),
                         ("role=router", "role=leader"), ("fd10::", "fd11::"),
                         (":0:4 origin", ":0:1 origin"), ("0c00 partition", "0400 partition")]:
            with self.subTest(old=old):
                self.assertIn(old, good)
                for directory in (self.before, self.after):
                    changed = good.replace(old, new)
                    if old == "0c00 partition":
                        changed = changed.replace("fe00:c00", "fe00:400")
                    (directory / "p.log").write_text(changed)
                with self.assertRaises(ValueError):
                    self.read()

    def test_wrong_build_or_reused_capture(self):
        cache = self.root / build_directory("s3") / "CMakeCache.txt"
        cache.write_text(profile("waveshare"))
        with self.assertRaises(ValueError):
            self.read()
        cache.write_text(profile("s3"))
        log = self.after / "s.log"
        log.unlink()
        os.link(self.before / "s.log", log)
        with self.assertRaises(ValueError):
            self.read()

    def cli(self, *extra):
        return subprocess.run([sys.executable, TOOLS / "handoff_peers.py", self.before, self.after,
                               "--build-root", self.root, "--omr", OMR, "--output", self.output, *extra],
                              capture_output=True, text=True)

    def test_private_cli(self):
        result = self.cli()
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)
        self.assertEqual(json.loads(self.output.read_text()), self.expected)
        self.assertEqual(set(_peer_roles(self.output).values()), set(BOARDS))
        self.output.write_text("keep")
        self.assertEqual(self.cli().returncode, 2)
        self.assertEqual(self.output.read_text(), "keep")
        self.output.unlink()
        self.output.symlink_to(self.root / "missing")
        self.assertEqual(self.cli().returncode, 2)
        self.assertFalse(self.output.exists())

    def test_invalid_cli(self):
        for arg in (OMR, "fd23:4567::%en0/64", "fd23:4567::1/64", "fd23:4567::/48", "fd12::/64"):
            result = self.cli(arg) if arg == OMR else self.cli("--omr", arg)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, "")
            self.assertNotIn("fd", result.stderr)
            self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
