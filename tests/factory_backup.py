"""No serial access. Exercise attended backup against a simulated ROM and flash."""
from contextlib import contextmanager
from pathlib import Path
from runpy import run_path
import sys
import unittest
from unittest.mock import patch

fixtures = run_path(str(Path(__file__).with_name("factory_transition.py")))
import factory_backup as backup


class Loader:
    IS_STUB = secure_download_mode = False
    def __init__(self, board, mac):
        self.CHIP_NAME, self.number, _ = backup.chip(board)
        self.mac = mac

    def get_chip_id(self):
        return self.number

    def uses_usb_jtag_serial(self):
        return True

    def get_secure_boot_enabled(self):
        return False

    def get_flash_encryption_enabled(self):
        return False

    def read_mac(self, kind):
        assert kind == "BASE_MAC"
        return tuple(self.mac)


class Tool:
    __version__ = "5.7.0"

    def __init__(self, board, mac, table, image):
        self.rom = Loader(board, mac)
        self.stub = Loader(board, mac)
        self.stub.IS_STUB = True
        self.size = "8MB" if board == "s3" else "16MB"
        self.offset = 0x2000 if board == "p4" else 0
        self.data = {0x8000: table, self.offset: b"boot".ljust(0x8000-self.offset, b"z"),
                     0x20000: image.ljust(2097152, b"x")}
        self.calls = []
        self.fault = None
        self.closed = False

    @contextmanager
    def connect(self):
        try:
            yield self.rom
        finally:
            self.closed = True

    def run_stub(self, rom):
        assert rom is self.rom
        return self.stub

    def attach_flash(self, stub):
        assert stub is self.stub

    def detect_flash_size(self, stub):
        return self.size

    def read_flash(self, stub, start, length, *, no_progress):
        assert stub is self.stub and no_progress
        self.calls.append((start, length))
        data = self.data[start]
        assert len(data) == length
        if self.fault == len(self.calls):
            return data[:-1] + bytes([data[-1] ^ 1])
        return data


class Backup(unittest.TestCase):
    def setUp(self):
        self.fixture = f = fixtures["Transition"]()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.output = f.root / "current"
        self.output.mkdir(mode=0o700)
        (self.output / "mp10.status").write_text(f.status)
        for index, board in enumerate(backup.PROFILES):
            self.identity(board, index)
        self.ids = backup.inventory(f.evidence)
        self.api = Tool("mp10", self.ids["mp10"], f.table, f.app)

    def identity(self, board, index):
        mac = f"02:00:00:00:00:{index:02x}"
        (self.fixture.evidence / (board + ".ident.log")).write_text(
            f"Chip type: {backup.chip(board)[0]} (revision v1.0)\nUSB mode: USB-Serial/JTAG\nMAC: {mac}\nMAC: {mac}\n")

    def collect(self):
        with patch.dict(sys.modules, esptool=self.api):
            return backup.collect("mp10", self.fixture.evidence, self.output, self.api.connect, root=self.fixture.root)

    def test_regions(self):
        for board, mac in self.ids.items():
            api = Tool(board, mac, self.fixture.table, self.fixture.app)
            backup.read_device(api, api.rom, board, mac, self.fixture.table, self.fixture.app)
            first = [(0x8000, 3072), (api.offset, 0x8000-api.offset), (0x20000, 2097152)]
            self.assertEqual(api.calls, first + first[::-1])

    def test_private_non_overwriting_files(self):
        report = self.collect()
        self.assertTrue(self.api.closed and report["boot_matches_generated"])
        for suffix in backup.SUFFIXES:
            self.assertEqual((self.output / ("mp10"+suffix)).stat().st_mode & 0o777, 0o600)
        with self.assertRaisesRegex(ValueError, "already used"):
            self.collect()
        def review():
            return backup.review("mp10", self.fixture.evidence, self.output, root=self.fixture.root)
        self.assertEqual(review(), report)
        for suffix in backup.SUFFIXES + (".status",):
            path = self.output / ("mp10"+suffix)
            saved = path.read_bytes()
            path.write_bytes(saved + b"x")
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                review()
            path.write_bytes(saved)

    def test_failed_read(self):
        for index in range(1, 7):
            self.api.calls.clear()
            self.api.fault = index
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.collect()
            self.assertTrue(self.api.closed)
            self.assertEqual([p.name for p in self.output.iterdir()], ["mp10.status"])

    def test_wrong_target(self):
        for obj, key, bad in ((self.api.rom, "mac", self.ids["s3"]), (self.api.stub, "mac", self.ids["p4"]),
                              (self.api.rom, "number", 18), (self.api, "size", "8MB"),
                              (self.api.rom, "IS_STUB", True), (self.api.rom, "secure_download_mode", True),
                              (self.api.rom, "get_flash_encryption_enabled", lambda: True),
                              (self.api.rom, "get_secure_boot_enabled", lambda: True),
                              (self.api.rom, "uses_usb_jtag_serial", lambda: False)):
            with self.subTest(key=key), patch.object(obj, key, bad), self.assertRaises(ValueError):
                self.collect()
            self.assertFalse(self.api.calls)
        self.identity("mp10", 0)
        self.api.closed = False
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.collect()
        self.assertFalse(self.api.closed)

    def test_interrupted_publication(self):
        original = backup.write
        def interrupt(path, data):
            if path.name.endswith(".before.sha256"):
                raise OSError("interrupted")
            original(path, data)
        with patch.object(backup, "write", interrupt), self.assertRaises(OSError):
            self.collect()
        self.assertFalse((self.output / "mp10.backup.json").exists())
        with self.assertRaisesRegex(ValueError, "already used"):
            self.collect()


if __name__ == "__main__":
    unittest.main()
