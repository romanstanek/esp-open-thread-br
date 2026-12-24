"""Synthetic same-boot UART Spinel recovery on the three automatic gateways."""
from pathlib import Path
from runpy import run_path
import sys
import tempfile
import unittest

from soak_fixtures import record, wired

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from uart_trial import verify


RESTORE = run_path(str(Path(__file__).with_name("restore_trial.py")))
ELF = RESTORE["ELF"]
BOOT_ID = "uart_boot_id=0123456789abcdef"
PHASES = ("before", "ready", "after")
PING = wired(0, "fd22::ab", 1232)
POWER = "ot txpower\n-7 dBm\nDone\n"


def fixture(root, board="s3", fault="reset"):
    # Reuse the actual UART identities from the reboot trial, with one
    # continuous boot and two forwarded probes only after the radio returns.
    flags = RESTORE["fixture"](root, board)
    for i, phase in enumerate(PHASES):
        path = root / f"{phase}.log"
        status = path.read_text().split("routes ready")[0].replace("boot_restore=not_started", RESTORE["ARMED"])
        count = 10 + 2 * (phase == "after")
        status += f"""{BOOT_ID}
withdrawal_ra=none cleanup=none
routes ready ethernet=fd11::/64 thread=fd22::/64
Route update failures=0
lab enabled=1 requests={count} replies={count} denied=0
{RESTORE["QUIET"]}{RESTORE["BOOT"]}
"""
        mac = RESTORE["AFTER_MAC" if phase == "after" else "MAC"]
        radio = RESTORE["SPINEL"]
        if phase != "before":
            radio = radio.replace(f"rcp_{fault}=0", f"rcp_{fault}=1").replace("rcp_restore=0", "rcp_restore=1")
        health = record(board, i + 1, 60).replace(" sample_s=", mac + radio + " sample_s=")
        if phase == "after":
            health = health.replace("ip_tx_ok=3", "ip_tx_ok=4").replace("ip_rx_ok=3", "ip_rx_ok=4")
        path.write_text(status + POWER + health)
    (root / "wired.txt").write_text(PING)
    return flags


class UartTrial(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def reject(self, old, new, phases=("ready",), fault="reset"):
        with self.subTest(old=old, new=new, phases=phases, fault=fault):
            flags = fixture(self.root, fault=fault)
            for phase in phases:
                path = self.root / f"{phase}.log"
                text = path.read_text()
                self.assertIn(old, text)
                path.write_text(text.replace(old, new, 1))
            with self.assertRaises(ValueError):
                verify(self.root, "s3", flags, ELF, fault=fault)

    def test_one_recovery(self):
        for board in ("s3", "waveshare", "mp10"):
            for fault in ("reset", "timeout"):
                with self.subTest(board=board, fault=fault):
                    flags = fixture(self.root, board, fault)
                    result = verify(self.root, board, flags, ELF, fault=fault)
                    self.assertEqual((result["board"], result["fault"]), (board, fault))
                    self.assertEqual(result["observation_window_s"], 60)
                    self.assertEqual(result["radio_deltas"], dict(rcp_timeout=int(fault == "timeout"),
                                     rcp_reset=int(fault == "reset"), rcp_restore=1, spinel_parse=0))
                    self.assertEqual(result["probe_traffic"]["ip"]["ip_rx_ok"], 2)
                    self.assertEqual(result["probe_traffic"]["mac"]["mac_tx"], 2)
                    self.assertEqual(tuple(result["wired_rtt_ms"]), (30, 32))
                    self.assertFalse(result["interim_timeout"])
                    with self.assertRaises(ValueError):
                        verify(self.root, board, flags, ELF, fault="timeout" if fault == "reset" else "reset")

    def test_mac_layout(self):
        extended = "mac_fcs=0 mac_unknown=3 mac_sec=1"
        for phases in (("before",), ("ready", "after"), ("after",)):
            self.reject("mac_fcs=0", extended, phases)
        flags = fixture(self.root)
        with self.assertRaisesRegex(ValueError, "MAC counters disagree"):
            verify(self.root, "s3", flags, ELF, fault="reset", expected_mac_extra=True)
        for phase in PHASES:
            path = self.root / f"{phase}.log"
            path.write_text(path.read_text().replace("mac_fcs=0", extended))
        with self.assertRaisesRegex(ValueError, "MAC counters disagree"):
            verify(self.root, "s3", flags, ELF, fault="reset", expected_mac_extra=False)
        result = verify(self.root, "s3", flags, ELF, fault="reset", expected_mac_extra=True)
        self.assertEqual(result["probe_traffic"]["mac"]["mac_sec"], 0)

    def test_routing_intervention(self):
        for command in ("open-br> ot br routeprf low", "ot br rioprf clear", "ot br disable\nDone\not br enable"):
            self.reject("routes ready", command + "\nDone\nroutes ready")

    def test_fresh_power_reads(self):
        for bad in ("", POWER + POWER, "ot txpower -7\nDone\n", "ot txpower\nError 1: Failed\n",
                    POWER.replace("-7", "128"), POWER.replace("-7", "-8")):
            self.reject(POWER, bad, ("ready", "after"))

    def test_same_boot(self):
        for bad in ("", BOOT_ID.replace("abcdef", "ABCDEF"), BOOT_ID[:-1], BOOT_ID + "0",
                    BOOT_ID + "\n" + BOOT_ID):
            self.reject(BOOT_ID, bad, PHASES)
        self.reject(BOOT_ID, BOOT_ID[:-1] + "0", ("ready", "after"))
        self.reject(BOOT_ID, BOOT_ID[:-1] + "0", ("after",))
        self.reject(BOOT_ID, "intervening status\n" + BOOT_ID, PHASES)
        self.reject(BOOT_ID, BOOT_ID + "\n" + RESTORE["USB"])
        self.reject("withdrawal_ra=none cleanup=none", "withdrawal_ra=sent cleanup=ok")
        self.reject("withdrawal_ra=none cleanup=none\n", "")
        for old, new in ((ELF, "b" * 64), ("rcp=test", "rcp=changed"), ("partition=12", "partition=13"),
                         (RESTORE["POWER_ON"], RESTORE["SOFTWARE"]), ("thread=fd22", "thread=fd33"),
                         ("channel=20", "channel=21"), ("rx=17 tx=18", "rx=18 tx=17"),
                         (RESTORE["BOOT"], "Next boot: idle"), (RESTORE["ARMED"], "boot_restore=not_started")):
            self.reject(old, new, ("ready", "after"))
        self.reject("mle_detached=0", "mle_detached=1", ("after",))
        self.reject("rloc16=0400", "rloc16=0800", ("after",))
        flags = fixture(self.root)
        path = self.root / "ready.log"
        path.write_text(path.read_text().replace("uptime_s=120 uptime=0d00h02m00s",
                                                 "uptime_s=60 uptime=0d00h01m00s")
                        .replace("sample_s=120", "sample_s=60"))
        with self.assertRaises(ValueError):
            verify(self.root, "s3", flags, ELF, fault="reset")

    def test_rejoined_router_with_prior_recovery(self):
        flags = fixture(self.root)
        for phase in PHASES:
            path = self.root / f"{phase}.log"
            text = path.read_text()
            if phase != "before":
                text = text.replace("rloc16=0400", "rloc16=0800").replace("mle_detached=0", "mle_detached=1")
                text = text.replace("mle_router=1", "mle_router=2")
            value = int(phase != "before")
            for name in ("rcp_reset", "rcp_restore"):
                text = text.replace(f"{name}={value}", f"{name}={value+1}")
            path.write_text(text)
        result = verify(self.root, "s3", flags, ELF, fault="reset")
        self.assertEqual(result["radio_deltas"]["rcp_restore"], 1)

    def test_only_the_requested_fault(self):
        self.reject(RESTORE["SPINEL"], "", ("before",))
        self.reject(RESTORE["MAC"], "", ("ready",))
        for fault in ("reset", "timeout"):
            for name in ("rcp_" + fault, "rcp_restore"):
                for bad in ("", name + "=0 ", name + "=2 "):
                    self.reject(name + "=1 ", bad, ("ready", "after"), fault)
                self.reject(name + "=1", name + "=2", ("after",), fault)
                self.reject(name + "=0", name + "=1", ("before",), fault)
            other = "rcp_timeout" if fault == "reset" else "rcp_reset"
            for name in (other, "spinel_parse"):
                self.reject(name + "=0", name + "=1", ("ready", "after"), fault)

    def test_quiet_automatic_forwarding(self):
        for old, new in (("manual_reverse_echo=0", "manual_reverse_echo=1"),
                         ("auto_reverse_echo=0", "auto_reverse_echo=1"),
                         ("manual_service=off", "manual_service=udp/5540"),
                         ("auto_matter=0", "auto_matter=1"), ("matter_grants=0", "matter_grants=1"),
                         ("service_requests=0", "service_requests=1"),
                         ("manual_service_reports=0", "manual_service_reports=1"),
                         ("auto_matter=0\n", ""), ("routes ready", "routes inactive"),
                         ("lab enabled=1", "lab enabled=0"),
                         (BOOT_ID, BOOT_ID + "\nopen-br> lab srp mdns follow")):
            self.reject(old, new, ("ready", "after"))
        for old, new in (("requests=12", "requests=11"), ("replies=12", "replies=13"),
                         ("denied=0", "denied=1"), ("mac_tx=12", "mac_tx=11"),
                         ("mac_rx=10", "mac_rx=9"), ("ip_rx_ok=4", "ip_rx_ok=3"),
                         ("ip_tx_ok=4", "ip_tx_ok=3")):
            self.reject(old, new, ("after",))

    def test_missing_or_wrong_probes(self):
        flags = fixture(self.root)
        path = self.root / "wired.txt"
        for text in ("", PING.split("12:00:01")[0], PING + PING, wired(0, "fd22::ab", 8),
                     PING.replace("fd22::ab", "fd33::ab"), PING.replace("fd11::1", "fd33::1")):
            path.write_text(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                verify(self.root, "s3", flags, ELF, fault="reset")
        path.unlink()
        with self.assertRaises((ValueError, FileNotFoundError)):
            verify(self.root, "s3", flags, ELF, fault="reset")


if __name__ == "__main__":
    unittest.main()
