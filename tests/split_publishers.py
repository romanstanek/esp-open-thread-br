"""Replay synthetic pinned CLI excerpts for paired SRP publisher placement."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import split_publishers as trial

SERVERS = list(map(trial.address, ("fd00::1", "fd00::2")))
PEERS = list(map(trial.address, ("fd10::1", "fd10::2")))
DIGESTS = {board: str(i)*64 for i, board in enumerate(("mp10", "s3", "p4", "waveshare"), 1)}
USB = dict(IDF_TARGET='"esp32p4"', P4_ZBT2_USB_VID="0x303a", P4_ZBT2_USB_PID="0x831a",
           P4_ZBT2_BAUDRATE="460800")
UART = dict(IDF_TARGET='"esp32s3"', LAB_RCP_UART="1", LAB_RCP_RX="17", LAB_RCP_TX="18",
            LAB_RCP_BAUD="460800")


def boot_line(board):
    return ("p4" if board == "p4" else "uart") + "_boot_id=" + DIGESTS[board][:16]


def sample(board):
    gateway = board in ("mp10", "p4")
    radio = "esp32p4 usb_cdc=303a:831a" if board == "p4" else "esp32s3 uart=1 rx=17 tx=18"
    if board == "mp10":
        radio = "esp32s3 uart=1 rx=18 tx=17"
    role = "leader" if board == "mp10" else "router"
    routes = "routes ready ethernet=fd11:0:0:0::/64 thread=fd10:0:0:0::/64\n" if gateway else ""
    status = f"""lab status
app_elf_sha256={DIGESTS[board]}
host={radio} baud=460800 role={role} channel=20 rcp=test
thread_router rloc16={int(DIGESTS[board][0])*1024:04x} partition=42
{boot_line(board)}
{routes}lab enabled={int(gateway)} requests=0 replies=0 denied=0
"""
    n, label, host = (1, "desk", "left") if board in ("mp10", "s3") else (2, "lamp", "right")
    if gateway:
        return status + f"""ot ipaddr mleid
fd00::{n}
Done
lab srp status
srp state=running owned=1 port=5353{n} mode=unicast hosts=1 services=1
ot srp server service
{label}._demo._udp.default.service.arpa.
    deleted: false
    subtypes: (null)
    port: {12344+n}
    priority: 0
    weight: 0
    ttl: 180
    lease: 180
    key-lease: 900
    remaining lease: 171.567
    remaining key-lease: 891.567
    TXT: [v=3{n}]
    host: {host}.default.service.arpa.
    addresses: [fd10::{n}]
Done
"""
    return f"""ot srp client service add {label} _demo._udp {12344+n} 0 0 03763d3{n}
Done
{status}ot ipaddr -v
fd10:0:0:0:0:0:0:{n} origin:slaac plen:64 preferred:1 valid:1
fe80::{n} origin:thread plen:64 preferred:1 valid:1
Done
ot srp client state
Enabled
Done
ot srp client server
[fd00:0:0:0:0:0:0:{n}]:5353{n}
Done
ot srp client host
name:"{host}", state:Registered, addrs:[fd10::{n}]
Done
ot srp client service
instance:"{label}", name:"_demo._udp", state:Registered, port:{12344+n}, priority:0, weight:0
Done
"""


class Placement(unittest.TestCase):
    def check(self, *, legacy=(), **overrides):
        def flags(path):
            if "mp10" in path.name:
                return dict(UART, LAB_RCP_RX="18", LAB_RCP_TX="17")
            return USB if "p4" in path.name else UART

        with tempfile.TemporaryDirectory() as tmp, patch.object(trial, "verify_fleet", return_value=DIGESTS), \
                patch.object(trial, "boot_capable", side_effect=lambda root, board, btmf: btmf and board not in legacy), \
                patch.object(trial, "read_flags", side_effect=flags):
            for board in DIGESTS:
                (Path(tmp) / f"{board}.log").write_text(overrides.get(board, sample(board)))
            return trial.verify(Path(tmp), SERVERS, PEERS, Path(tmp))

    def test_split(self):
        self.assertEqual(self.check(), {"mp10": 53531, "p4": 53532})

    def test_active_lease_budget(self):
        for board in ("mp10", "p4"):
            original = sample(board)
            for ttl in (30, 179, 180):
                with self.subTest(board=board, ttl=ttl):
                    self.check(**{board: original.replace("ttl: 180", f"ttl: {ttl}")})
            # Keep the registration ages consistent even with a wrong grant.
            for case, wrong in (
                ("under", original.replace("ttl: 180", "ttl: 29")),
                ("over", original.replace("ttl: 180", "ttl: 181")),
                ("zero", original.replace("ttl: 180", "ttl: 0")),
                ("lease", original.replace("lease: 180", "lease: 181").replace("171.567", "172.567")),
                ("key", original.replace("key-lease: 900", "key-lease: 899").replace("891.567", "890.567")),
            ):
                with self.subTest(board=board, case=case), self.assertRaises(ValueError):
                    self.check(**{board: wrong})

    def test_radio_version(self):
        for board in DIGESTS:
            status = sample(board)
            for version in ("Unknown", "N/A", "-", "rcp\x00test", "x" * 127, "é" * 64):
                with self.subTest(board=board, version=version), self.assertRaisesRegex(ValueError, "radio version"):
                    self.check(**{board: status.replace("rcp=test", "rcp=" + version)})
            valid = status.replace("rcp=test", "rcp=" + "x" * 126)
            self.assertEqual(self.check(**{board: valid}), {"mp10": 53531, "p4": 53532})

    def test_boot_identity_matches_each_build(self):
        for board in DIGESTS:
            line = boot_line(board) + "\n"
            other = boot_line("s3" if board == "p4" else "p4") + "\n"
            for replacement in ("", line * 2, other, line[:-2] + "A\n", line[:-2] + "\n"):
                with self.subTest(board=board, replacement=replacement), self.assertRaises(ValueError):
                    self.check(**{board: sample(board).replace(line, replacement)})
            with self.assertRaises(ValueError):
                self.check(legacy=(board,))
            old = sample(board).replace(line, "")
            self.assertEqual(self.check(legacy=(board,), **{board: old}), {"mp10": 53531, "p4": 53532})

    def test_retained_names(self):
        deleted = """old._demo._udp.default.service.arpa.
    deleted: true
    key-lease: 900
    remaining key-lease: 0.001
"""
        start = "ot srp server service\n"
        before = sample("mp10").replace(start, start + deleted)
        end = "    addresses: [fd10::1]\n"
        former = deleted.replace("old.", "former.")
        both = before.replace(end, end + former)
        self.assertEqual(self.check(mp10=both), {"mp10": 53531, "p4": 53532})
        for bad in (deleted, deleted.replace("old.", "OLD."), deleted.replace("old.", "desk."),
                    deleted.replace("old.", "lamp."), former.replace("true", "false"),
                    former.replace("0.001", "0.000"), former.replace("0.001", "900.001"),
                    former.replace("    key-lease: 900\n", "")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.check(mp10=before.replace(end, end + bad))

    def test_swapped_publishers(self):
        with self.assertRaises(ValueError):
            self.check(s3=sample("waveshare"), waveshare=sample("s3"))

    def test_invalid_registration(self):
        for board, old, new in (
            ("s3", "]:53531", "]:53532"), ("p4", "port=53532", "port=53531"),
            ("waveshare", "0:2]:53532", "0:1]:53532"), ("s3", "preferred:1", "preferred:0"),
            ("s3", "03763d31", "03763d32"), ("mp10", "TXT: [v=31]", "TXT: [v=32]"),
            ("p4", "171.567", "0.000"), ("mp10", "addresses: [fd10::1]", "addresses: [fd10::2]"),
            ("p4", "171.567", "180.001"), ("mp10", "891.567", "891.566"),
            ("mp10", "key-lease: 900", "key-lease: 2147484"),
            ("waveshare", "Registered", "Registering"), ("p4", "partition=42", "partition=43"),
            ("s3", "rloc16=0800", "rloc16=0400"), ("p4", "fd11:", "fd12:"),
            ("s3", "lab enabled=0", "lab enabled=1"), ("s3", DIGESTS["s3"], DIGESTS["waveshare"]),
            ("waveshare", "Done\not srp client host", "Error 1: Failed\not srp client host"),
        ):
            with self.subTest(board=board, old=old):
                self.assertIn(old, sample(board))
                with self.assertRaises(ValueError):
                    self.check(**{board: sample(board).replace(old, new, 1)})


if __name__ == "__main__":
    unittest.main()
