"""Synthetic pinned OpenThread child table and qualified UART/USB parent evidence."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import sleepy_child as check


def transcript(board, parent, child):
    host = ("esp32p4 usb_cdc=303a:831a baud=460800 role=leader" if board == "p4" else
            "esp32s3 uart=1 rx=17 tx=18 baud=460800 role=router")
    status = f"""open-br> lab status
app_elf_sha256={hashlib.sha256(board.encode()).hexdigest()}
host={host} channel=20 rcp=sample-radio
thread_router rloc16={parent:04x} partition=12345
"""
    rloc = parent + child
    table = f"""open-br> ot child table
| ID  | RLOC16 | Timeout    | Age        | LQ In | C_VN |R|D|N|Ver|CSL|QMsgCnt|Suprvsn| Extended MAC     |
+-----+--------+------------+------------+-------+------+-+-+-+---+---+-------+-------+------------------+
|   1 | 0x{parent+1:04x} |        240 |         24 |     3 |  131 |1|0|0|  3| 0 |     0 |   129 | 4ecede68435358ac |
| {child:3d} | 0x{rloc:04x} |        240 |          2 |     3 |  131 |0|0|0|  3| 1 |     0 |   129 | a672a601d2ce37d8 |
Done
"""
    return status + table + f"""ot childip
{parent+1:04x}: fd22::3
{rloc:04x}: fd33::1
{rloc:04x}: fd22:0:0:0:0:0:0:4
Done
""" + table + status


class Child(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.before = self.root / "before"
        self.after = self.root / "after"
        self.before.write_text(transcript("s3", 0, 2))
        self.after.write_text(transcript("p4", 0xc800, 511))
        rows = []
        for board in check.PROFILES:
            build = self.root / check.build_directory(board, btmf=True)
            (build / "config").mkdir(parents=True)
            (build / "open_br_ping.elf").write_text(board)
            settings = (dict(IDF_TARGET='"esp32p4"', P4_ZBT2_USB_VID="0x303a",
                             P4_ZBT2_USB_PID="0x831a", P4_ZBT2_BAUDRATE=460800) if board == "p4" else
                        dict(IDF_TARGET='"esp32s3"', LAB_RCP_UART=1, LAB_RCP_RX=17, LAB_RCP_TX=18, LAB_RCP_BAUD=460800))
            (build / "config/sdkconfig.h").write_text("".join(f"#define CONFIG_{k} {v}\n" for k, v in settings.items()))
            (build / "CMakeCache.txt").write_text(f"""LAB_BBR:BOOL=ON
LAB_BOARD:STRING={board}
LAB_BTMF:BOOL=ON
LAB_FAST_NUD:BOOL=OFF
LAB_OTA:BOOL=OFF
LAB_OTA_RECOVERY:BOOL=OFF
LAB_SRP:BOOL=ON
LAB_SRP_MDNS:BOOL=ON
LAB_USB_RECOVERY:BOOL=OFF
""")
            rows.append(dict(board=board, profile="btmf", layout="factory",
                             app_elf_sha256=check.digest(build / "open_br_ping.elf"),
                             inputs={name: check.digest(build / name) for name in ("CMakeCache.txt", "config/sdkconfig.h")}))
        self.report = self.root / "build-fleet-qualification/report.json"
        self.report.parent.mkdir()
        self.report.write_text(json.dumps(dict(scope=check.SCOPE, builds=rows, checkout={"dirty": False})))

    def verify(self, board="p4", **kwargs):
        return check.verify(self.root, "fd22::4", "fd22::/64", 12345, ("s3", self.before), (board, self.after), **kwargs)

    def test_roaming_and_same_parent(self):
        self.assertEqual(self.verify(), dict(parent_changed=True, locator_changed=True,
                                            before=dict(age_s=2, timeout_s=240), after=dict(age_s=2, timeout_s=240)))
        self.after.write_text(transcript("s3", 0, 2))
        self.assertFalse(self.verify("s3")["parent_changed"])
        self.after.write_text(transcript("s3", 0, 3).replace("partition=12345", "partition=4321"))
        with self.assertRaises(ValueError):
            self.verify("s3")
        self.assertTrue(self.verify("s3", after_partition=4321)["locator_changed"])

    def test_always_on_observations(self):
        for first in (True, False):
            for last in (True, False):
                # An awake full device and an awake minimal device are both allowed.
                before = transcript("s3", 0, 2).replace("|1|0|0|", "|1|1|0|")
                after = transcript("p4", 0xc800, 511)
                self.before.write_text(before if first else before.replace("0001: fd22::3\n", ""))
                self.after.write_text(after if last else after.replace("c801: fd22::3\n", ""))
                result = self.verify(always_on="fd22:0:0:0:0:0:0:3")
                self.assertIs(result["before"]["always_on_seen"], first)
                self.assertIs(result["after"]["always_on_seen"], last)

    def test_always_on_contradictions(self):
        for address in ("fd22::4", "fd22::", "fd33::3", "fd22::3%en0"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                self.verify(always_on=address)
        for path, locator, sleepy in ((self.before, "0001", "0002"), (self.after, "c801", "c9ff")):
            original = path.read_text()
            row = locator + ": fd22::3"
            mac = "4ecede68435358ac"
            for bad in (original.replace(row, sleepy + ": fd22::3"),
                        original.replace(row, row + "\n" + row),
                        original.replace(row, row + "\n" + sleepy + ": fd22::3"),
                        original.replace("|1|0|0|", "|0|0|0|", 1),
                        original.replace("|1|0|0|", "|0|0|0|").replace("|0|0|0|", "|1|0|0|", 1),
                        original.replace("|1|0|0|", "|0|0|0|"),
                        original.replace(" 24 |", "240 |"),
                        original.replace(mac, "0" * 16),
                        original.replace(mac, "a" * 16, 1),
                        original.replace(mac, "a" * 16)):
                self.assertNotEqual(bad, original)
                path.write_text(bad)
                with self.assertRaises(ValueError):
                    self.verify(always_on="fd22::3")
            path.write_text(original)

    def test_bad_or_ambiguous_excerpts(self):
        original = self.before.read_text()
        for old, new in (("role=router", "role=child"), ("channel=20", "channel=11"),
                         ("partition=12345", "partition=1"), ("rx=17", "rx=18"), ("sample-radio", "unknown"),
                         ("app_elf_sha256=", "app_elf_sha256=1"), ("rloc16=0000", "rloc16=0400"),
                         ("0x0002", "0x0202"), ("|   2 |", "|   1 |"), ("|0|0|0|", "|1|0|0|"),
                         ("|0|0|0|", "|0|1|0|"), (" 240 |", "   2 |"), (" 240 |", "   0 |"),
                         ("a672a601d2ce37d8", "4ecede68435358ac"), ("a672a601d2ce37d8", "0000000000000000"),
                         ("a672a601d2ce37d8", "a672a601d2ce37d9"), ("Suprvsn|", ""),
                         ("0002: fd22:", "0001: fd22:"), ("fd22::3", "fd22::4"), ("fd22:0:", "fd99:0:"),
                         ("ot childip", "ot childip max"), ("Done", "Error 6: InvalidArgs"),
                         ("Done", "Done\nDone"), ("ot child table", "ot child list")):
            self.assertIn(old, original)
            self.before.write_text(original.replace(old, new))
            with self.subTest(old=old, new=new), self.assertRaises(ValueError):
                self.verify()
        for bad in (original.replace("a672a601d2ce37d8", "aaaaaaaaaaaaaaaa", 1),
                    original.replace("role=router", "role=leader", 1),
                    original.replace("|0|0|0|", "|1|0|0|", 1), original + original, original.rsplit("Done", 1)[0]):
            self.before.write_text(bad)
            with self.assertRaises(ValueError):
                self.verify()

    def test_bad_build(self):
        for name in ("open_br_ping.elf", "config/sdkconfig.h", "CMakeCache.txt"):
            path = self.root / "build-btmf-s3" / name
            old = path.read_bytes()
            path.write_bytes(old + b"x")
            with self.assertRaises(ValueError):
                self.verify()
            path.write_bytes(old)
        self.report.write_text(self.report.read_text().replace('"btmf"', '"mdns"'))
        with self.assertRaises(ValueError):
            self.verify()

    def test_wrong_experiment_even_with_matching_hash(self):
        path = self.root / "build-btmf-s3/CMakeCache.txt"
        path.write_text(path.read_text().replace("LAB_BTMF:BOOL=ON", "LAB_BTMF:BOOL=OFF"))
        report = json.loads(self.report.read_text())
        for row in report["builds"]:
            if row["board"] == "s3":
                row["inputs"]["CMakeCache.txt"] = check.digest(path)
        self.report.write_text(json.dumps(report))
        with self.assertRaises(ValueError):
            self.verify()

    def test_network_and_capture_inputs(self):
        for address, prefix in (("fd22::3", "fd22::/64"), ("fd22::4", "fd33::/64"),
                                ("fd22::4", "fd22::/48"), ("fd22::4%en0", "fd22::/64")):
            with self.subTest(address=address, prefix=prefix), self.assertRaises(ValueError):
                check.verify(self.root, address, prefix, 12345, ("s3", self.before), ("p4", self.after))
        with self.assertRaises(ValueError):
            check.verify(self.root, "fd22::4", "fd22::/64", 12345, ("s3", self.before), ("s3", self.before))

    def test_cli_privacy(self):
        command = [sys.executable, check.__file__, "fd22::4", "fd22::/64", "--partition", "12345",
                   "--build-root", str(self.root), "--before", "s3", str(self.before), "--after", "p4", str(self.after)]
        for extra, code in (([], 0), (["--always-on", "fd22::3"], 0), (["--always-on", "fd22::4"], 2),
                            (["fd22::4"], 2), ([], 2)):
            if not extra and code:
                self.before.write_text("a672a601d2ce37d8")
            result = subprocess.run(command + extra, capture_output=True, text=True)
            self.assertEqual(result.returncode, code)
            for sensitive in ("a672a601d2ce37d8", "4ecede68435358ac", "fd22", "12345", "sample-radio",
                              str(self.root), "c9ff"):
                self.assertNotIn(sensitive, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
