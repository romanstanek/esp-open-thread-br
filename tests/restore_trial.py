"""Offline automatic restore replay with synthetic status, health and ping records."""
from pathlib import Path
import sys
import tempfile
import unittest

from soak_fixtures import record, wired

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from restore_trial import verify


ELF = "a" * 64
ARMED = ("boot_restore=armed started_ms=500 finished_ms=10500 role_waits=3 link_waits=0 "
         "role_retries=1 link_retries=0")
BOOT = "Next boot: automatic, OMR=auto RIO=med (requires matching dataset)"
USB = ("usb ready=1 fault=0 halted=0 disconnects=0 errors=0 overflows=0 "
       "tx_failures=0 attempts=0 reopens=0 restore_requests=0\n")
PING = wired(0, "fd22::ab", 8)
MAC = (" mac_tx=10 mac_rx=8 mac_ack_req=6 mac_acked=5 mac_direct_exp=0 mac_indirect_exp=0"
       " mac_cca=0 mac_abort=0 mac_busy=0 mac_dup=0 mac_fcs=0")
AFTER_MAC = MAC.replace("mac_tx=10", "mac_tx=12").replace("mac_rx=8", "mac_rx=10")
SPINEL = " rcp_timeout=0 rcp_reset=0 rcp_restore=0 spinel_parse=0"
UART_FAULT = "UART RCP reset failed. Forwarding disabled. Waiting 30 seconds.\n"
INCOMPATIBLE = "UART RCP incompatible. Forwarding disabled. Waiting 30 seconds.\r\n"
UART_RESTART = "uart_restart start_us=905000000 elapsed_us=30000000\n"
WITHHELD = "UART restart withheld. No confirmed running slot.\n"
POWER_ON = "reset=poweron reset_code=1"
SOFTWARE = "reset=sw reset_code=3"
QUIET = """manual_reverse_echo=0 reverse_requests=0 reverse_replies=0
auto_reverse_echo=0
manual_service=off service_requests=0 service_replies=0 service_errors=0 service_unreachable=0
auto_matter=0
matter_grants=0 matter_remaining_ms=0 matter_peers=0
manual_service_reports=0
"""


def fixture(directory, board, *, counters="", boot_check=False):
    if board == "p4":
        flags = dict(IDF_TARGET='"esp32p4"', P4_ZBT2_USB_VID="0x303a", P4_ZBT2_USB_PID="0x831a",
                     P4_ZBT2_BAUDRATE="460800")
        host = "esp32p4 usb_cdc=303a:831a baud=460800"
    else:
        rx, tx = ("18", "17") if board == "mp10" else ("17", "18")
        flags = dict(IDF_TARGET='"esp32s3"', LAB_RCP_UART="1", LAB_RCP_RX=rx,
                     LAB_RCP_TX=tx, LAB_RCP_BAUD="460800")
        host = f"esp32s3 uart=1 rx={rx} tx={tx} baud=460800"

    for phase, uptime, count in (("before", 900, 30), ("ready", 60, 4), ("after", 120, 6)):
        state = "boot_restore=not_started" if phase == "before" else ARMED
        status = f"""{state}
app_elf_sha256={ELF}
host={host} role=router channel=20 rcp=test
thread_router rloc16=0400 partition=12
routes ready ethernet=fd11::/64 thread=fd22::/64
Route update failures=0
lab enabled=1 requests={count} replies={count} denied=0
{BOOT}
"""
        if board == "p4":
            status += USB
        if boot_check:
            status = status.replace(BOOT, BOOT + "\nboot_check=match")
        ip_count = 3 if phase == "after" else uptime // 60
        metrics = counters.replace(MAC, AFTER_MAC) if phase == "after" else counters
        health = record(board, ip_count, uptime // ip_count).replace(" sample_s=", metrics + " sample_s=")
        (directory / f"{phase}.log").write_text(status + health)
    (directory / "wired.txt").write_text(PING)
    return flags


class RestoreTrial(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_live_boot_check(self):
        for board in ("s3", "waveshare", "mp10", "p4"):
            flags = fixture(self.root, board)
            self.assertFalse(verify(self.root, board, flags, ELF)["boot_check"])
            with self.assertRaisesRegex(ValueError, "live boot check"):
                verify(self.root, board, flags, ELF, require_boot_check=True)
            fixture(self.root, board, boot_check=True)
            self.assertTrue(verify(self.root, board, flags, ELF, require_boot_check=True)["boot_check"])
            for phase in ("before", "ready", "after"):
                path = self.root / (phase + ".log")
                original = path.read_text()
                match = "boot_check=match\n"
                for bad in ("", "boot_check=unverified\n", match * 2, "boot_check=match extra\n",
                            "other\n" + match):
                    path.write_text(original.replace(match, bad))
                    with self.subTest(board=board, phase=phase, bad=bad), self.assertRaisesRegex(
                            ValueError, "live boot check"):
                        verify(self.root, board, flags, ELF)
                path.write_text(original)

    def test_host_boot_change(self):
        for board, kind in (("s3", "uart"), ("p4", "p4")):
            required = {f"require_{kind}_id": True}
            checked = kind + "_boot_id_checked"
            flags = fixture(self.root, board)
            self.assertFalse(verify(self.root, board, flags, ELF)[checked])
            with self.assertRaises(ValueError):
                verify(self.root, board, flags, ELF, **required)
            for ids in (("a", "b", "b"), ("a", "a", "a"), ("a", "b", "c"),
                        ("", "b", "b"), ("a", "", "b"), ("a", "b", "")):
                fixture(self.root, board)
                for phase, value in zip(("before", "ready", "after"), ids):
                    if value:
                        path = self.root / (phase + ".log")
                        path.write_text(path.read_text().replace("routes ready",
                                        kind + "_boot_id=" + value * 16 + "\nroutes ready"))
                with self.subTest(board=board, ids=ids):
                    if ids == ("a", "b", "b"):
                        report = verify(self.root, board, flags, ELF, **required)
                        self.assertTrue(report[checked])
                        self.assertFalse(report["uart_boot_id_checked" if board == "p4" else "p4_boot_id_checked"])
                        self.assertNotIn("b" * 16, str(report))
                    else:
                        with self.assertRaises(ValueError):
                            verify(self.root, board, flags, ELF)

    def test_status_boot_id_format_and_transport(self):
        for board, kind, other in (("s3", "uart", "p4"), ("p4", "p4", "uart")):
            for bad in ("wrong", "mixed", "duplicate", "uppercase", "short", "misplaced"):
                flags = fixture(self.root, board)
                for phase, value in (("before", "a"), ("ready", "b"), ("after", "b")):
                    path = self.root / (phase + ".log")
                    good = kind + "_boot_id=" + value * 16
                    wrong = other + "_boot_id=" + value * 16
                    line = {"wrong": wrong, "mixed": good + "\n" + wrong,
                            "duplicate": good + "\n" + good, "uppercase": good[:-16] + value.upper() * 16,
                            "short": good[:-1], "misplaced": good}[bad]
                    marker = "Route update failures=" if bad == "misplaced" else "routes ready"
                    path.write_text(path.read_text().replace(marker, line + "\n" + marker))
                with self.subTest(board=board, bad=bad), self.assertRaises(ValueError):
                    verify(self.root, board, flags, ELF, **{f"require_{kind}_id": True})

    def test_usb_health_agrees_with_status(self):
        flags = fixture(self.root, "p4")
        for phase in ("before", "ready", "after"):
            path = self.root / (phase + ".log")
            text = path.read_text()
            row = next(line for line in text.splitlines() if line.startswith("usb ready="))
            block = "".join(" usb_" + field for field in row.split()[1:])
            path.write_text(text.replace("alloc_blocks=20", "alloc_blocks=20" + block))
        verify(self.root, "p4", flags, ELF)
        saved = path.read_text()
        path.write_text(saved.replace("usb_disconnects=", "usb_disconnects=9"))
        with self.assertRaisesRegex(ValueError, "USB changed"):
            verify(self.root, "p4", flags, ELF)
        path.write_text(saved.replace(block, ""))
        with self.assertRaisesRegex(ValueError, "mixed USB"):
            verify(self.root, "p4", flags, ELF)

    def test_all_boards(self):
        for board in ("s3", "waveshare", "mp10", "p4"):
            for counters in ("", MAC, MAC + SPINEL):
                with self.subTest(board=board, counters=counters):
                    flags = fixture(self.root, board, counters=counters)
                    result = verify(self.root, board, flags, ELF)
                    self.assertEqual(result["rcp_coverage_complete"], SPINEL in counters)
                    self.assertEqual(result["rcp_samples"], 3 if SPINEL in counters else 0)

    def uart_fixture(self, board="s3", counters=MAC + SPINEL):
        flags = fixture(self.root, board, counters=counters)
        for name in ("ready.log", "after.log"):
            path = self.root / name
            path.write_text(path.read_text().replace(POWER_ON, SOFTWARE))
        (self.root / "fault.log").write_text("radio timeout\n" + UART_FAULT + "link down\n" +
                                             UART_RESTART + "booting\n")
        return flags

    def test_uart_restart(self):
        for board in ("s3", "waveshare", "mp10"):
            with self.subTest(board=board):
                flags = self.uart_fixture(board)
                result = verify(self.root, board, flags, ELF, uart_restart=True)
                self.assertEqual((result["reset"], result["uart_delay_us"]), ("sw", 30000000))
                with self.assertRaises(ValueError):
                    verify(self.root, board, flags, ELF)
        flags = self.uart_fixture("p4")
        with self.assertRaises(ValueError):
            verify(self.root, "p4", flags, ELF, uart_restart=True)

    def test_uart_fault_evidence(self):
        flags = self.uart_fixture()
        path = self.root / "fault.log"
        # Exact lower bound at the pre-fault uptime and a longer wait.
        path.write_text(UART_FAULT + "uart_restart start_us=900000000 elapsed_us=31000000\n")
        self.assertEqual(verify(self.root, "s3", flags, ELF, uart_restart=True)["uart_delay_us"], 31000000)
        valid = UART_FAULT + UART_RESTART
        path.write_text("open-br> " + valid)
        self.assertEqual(verify(self.root, "s3", flags, ELF, uart_restart=True)["uart_delay_us"], 30000000)
        for text in ("", UART_FAULT, UART_RESTART, UART_RESTART + UART_FAULT,
                     UART_FAULT + "open-br> lab   auto\n" + UART_RESTART,
                     UART_FAULT + "open-br> lab srp mdns follow\n" + UART_RESTART,
                     UART_FAULT + "mdns_follow=1 pending=1\n" + UART_RESTART,
                     "open-br>" + valid, "open-br> open-br> " + valid, "some log " + valid,
                     UART_FAULT + "open-br> " + UART_RESTART,
                     UART_FAULT + valid, valid + UART_RESTART, valid + WITHHELD,
                     UART_FAULT + WITHHELD + UART_RESTART,
                     valid.replace("905000000", "899999999"), valid.replace("30000000", "29999999"),
                     valid.replace("905000000", str(2**63 - 30000000)),
                     valid.replace("905000000", "-1"), valid.replace("elapsed_us", "elapsed_ms")):
            path.write_text(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                verify(self.root, "s3", flags, ELF, uart_restart=True)
        path.unlink()
        with self.assertRaises((OSError, ValueError)):
            verify(self.root, "s3", flags, ELF, uart_restart=True)

    def test_uart_incompatible_is_not_a_missing_radio(self):
        flags = self.uart_fixture()
        valid = UART_FAULT + UART_RESTART
        startup = INCOMPATIBLE.replace("RCP incompatible", "OpenThread startup failed")
        for text in (startup + valid, valid + startup, INCOMPATIBLE + UART_RESTART, "open-br> " + INCOMPATIBLE + valid,
                     UART_FAULT + INCOMPATIBLE + UART_RESTART, valid + INCOMPATIBLE):
            (self.root / "fault.log").write_text(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                verify(self.root, "s3", flags, ELF, uart_restart=True)
        for stage in ("before", "ready", "after"):
            flags = self.uart_fixture()
            path = self.root / (stage + ".log")
            path.write_text(path.read_text() + INCOMPATIBLE)
            with self.subTest(stage=stage), self.assertRaises(ValueError):
                verify(self.root, "s3", flags, ELF, uart_restart=True)

    def test_uart_restart_context(self):
        for counters in ("", MAC, " mac_counters=unavailable" + SPINEL):
            flags = self.uart_fixture(counters=counters)
            with self.subTest(counters=counters), self.assertRaises(ValueError):
                verify(self.root, "s3", flags, ELF, uart_restart=True)
        for file, old, new in (("before.log", "partition=12", "partition=13"),
                               ("before.log", MAC, " mac_counters=unavailable"),
                               ("before.log", SPINEL, ""),
                               ("ready.log", SOFTWARE, POWER_ON),
                               ("after.log", SOFTWARE, "reset=task_wdt reset_code=6"),
                               ("ready.log", ARMED, "boot_restore=not_started"),
                               ("after.log", "rcp_restore=0", "rcp_restore=1"),
                               ("after.log", "replies=6", "replies=5"),
                               ("wired.txt", PING, "")):
            flags = self.uart_fixture()
            path = self.root / file
            self.assertIn(old, path.read_text())
            path.write_text(path.read_text().replace(old, new))
            with self.subTest(file=file, old=old), self.assertRaises(ValueError):
                verify(self.root, "s3", flags, ELF, uart_restart=True)

    def test_radio_clean_since_power_on(self):
        for field in SPINEL.split():
            for phases in (("ready", "after"), ("ready",), ("after",)):
                with self.subTest(field=field, phases=phases):
                    flags = fixture(self.root, "s3", counters=MAC + SPINEL)
                    for phase in phases:
                        path = self.root / f"{phase}.log"
                        path.write_text(path.read_text().replace(field, field[:-1] + "1"))
                    with self.assertRaises(ValueError):
                        verify(self.root, "s3", flags, ELF)
        for phase in ("before", "ready", "after"):
            flags = fixture(self.root, "p4", counters=MAC + SPINEL)
            path = self.root / f"{phase}.log"
            path.write_text(path.read_text().replace(SPINEL, ""))
            with self.subTest(missing=phase), self.assertRaises(ValueError):
                verify(self.root, "p4", flags, ELF)
        flags = fixture(self.root, "p4", counters=MAC + SPINEL)
        path = self.root / "before.log"
        path.write_text(path.read_text().replace("rcp_reset=0", "rcp_reset=2")
                        .replace("mac_tx=10", "mac_tx=90").replace("disconnects=0", "disconnects=1"))
        self.assertTrue(verify(self.root, "p4", flags, ELF)["rcp_coverage_complete"])

    def test_mac_layout_across_reboot(self):
        extra = " mac_unknown=3 mac_sec=1"
        for extended in (True, False):
            flags = fixture(self.root, "mp10", counters=MAC + (extra if extended else "") + SPINEL)
            with self.assertRaisesRegex(ValueError, "MAC counters disagree"):
                verify(self.root, "mp10", flags, ELF, expected_mac_extra=not extended)
            mac = verify(self.root, "mp10", flags, ELF, expected_mac_extra=extended)["probe_traffic"]["mac"]
            self.assertEqual("mac_unknown" in mac, extended)
            for phase in ("before", "ready", "after"):
                path = self.root / f"{phase}.log"
                saved = path.read_text()
                path.write_text(saved.replace(extra, "") if extended else saved.replace(SPINEL, extra + SPINEL))
                with self.subTest(extended=extended, phase=phase), self.assertRaisesRegex(ValueError, "mixed MAC"):
                    verify(self.root, "mp10", flags, ELF)
                path.write_text(saved)

    def test_transport_continuity(self):
        for key in ("disconnects", "errors", "overflows", "tx_failures", "attempts", "reopens", "restore_requests"):
            for phase in ("ready", "after"):
                self.reject(phase + ".log", key + "=0", key + "=1", "p4")
        self.reject("before.log", "attempts=0", "attempts=4294967296", "p4")
        for block in (MAC.replace("mac_tx=10", "mac_tx=9"), " mac_counters=unavailable"):
            flags = fixture(self.root, "mp10", counters=MAC + SPINEL)
            path = self.root / "after.log"
            path.write_text(path.read_text().replace(AFTER_MAC, block))
            with self.subTest(block=block), self.assertRaises(ValueError):
                verify(self.root, "mp10", flags, ELF)

    def reject(self, filename, old, new, board="s3"):
        with self.subTest(board=board, file=filename, old=old, new=new):
            flags = fixture(self.root, board)
            path = self.root / filename
            original = path.read_text()
            self.assertIn(old, original)
            path.write_text(original.replace(old, new, 1))
            with self.assertRaises(ValueError):
                verify(self.root, board, flags, ELF)

    def test_phase_and_clock(self):
        for state in ("boot_restore=not_started", "boot_restore=pending", ARMED.replace("armed", "unarmed"),
                      "open-br> " + ARMED, "boot_restore=pending\n" + ARMED, "", ARMED + "\norphan"):
            self.reject("ready.log", ARMED, state)
        # Keep both records identical so an invalid clock fails on its own.
        for bad in (ARMED.replace("10500", "499"), ARMED.replace("10500", "64000"),
                    ARMED.replace("role_waits=3", "role_waits=4294967296")):
            flags = fixture(self.root, "s3")
            for name in ("ready.log", "after.log"):
                path = self.root / name
                path.write_text(path.read_text().replace(ARMED, bad))
            with self.subTest(clock=bad), self.assertRaises(ValueError):
                verify(self.root, "s3", flags, ELF)
        self.reject("after.log", "role_retries=1", "role_retries=2")
        self.reject("before.log", record("s3", 15, 60), record("s3", 1, 60))
        self.reject("after.log", record("s3", 3, 40), record("s3", 3, 20))

    def test_identity_and_health(self):
        for phase in ("before", "ready", "after"):
            self.reject(phase + ".log", ELF, "b" * 64)
        self.reject("ready.log", "role=router", "role=child")
        self.reject("ready.log", "rx=18 tx=17", "rx=17 tx=18", "mp10")
        self.reject("after.log", "partition=12", "partition=13")
        self.reject("after.log", "sample_s=120", "sample_s=60")
        self.reject("after.log", "ip_tx_ok=3", "ip_tx_ok=0")
        self.reject("ready.log", "infra=900", "infra=inactive")
        self.reject("ready.log", "Route update failures=0\nlab enabled=1 requests=4 replies=4 denied=0",
                    "lab enabled=1 requests=4 replies=4 denied=0\nRoute update failures=0")
        self.reject("after.log", "reset=poweron reset_code=1", "reset=task_wdt reset_code=6")
        for old, new in ((USB, ""), ("ready=1", "ready=0"), ("fault=0", "fault=1"), ("halted=0", "halted=1")):
            self.reject("ready.log", old, new, "p4")

    def test_probe_traffic(self):
        for key in ("ip_tx_ok", "ip_rx_ok"):
            for value in (1, 2):
                self.reject("after.log", f"{key}=3", f"{key}={value}")
        for uart in (False, True):
            flags = self.uart_fixture() if uart else fixture(self.root, "s3", counters=MAC)
            path = self.root / "after.log"
            text = path.read_text()
            for old, new in (("mac_tx=12", "mac_tx=11"), ("mac_rx=10", "mac_rx=9"),
                             ("mac_acked=5", "mac_acked=6")):
                path.write_text(text.replace(old, new))
                with self.subTest(uart=uart, key=old), self.assertRaises(ValueError):
                    verify(self.root, "s3", flags, ELF, uart_restart=uart)
            path.write_text(text.replace("ip_tx_ok=3 ip_tx_err=0", "ip_tx_ok=2 ip_tx_err=1"))
            evidence = verify(self.root, "s3", flags, ELF, uart_restart=uart)["probe_traffic"]
            self.assertEqual(evidence["ip"]["ip_tx_err"], 1)
            self.assertEqual(evidence["mac"]["mac_rx"], 2)

    def test_worker_delay_lower_bounds(self):
        # Four backoffs at 100 Hz allow four partial ticks. Link timeouts
        # require another 60 polls plus their own one-second backoff.
        for hz, link, minimum in ((100, 0, 3960), (100, 1, 10350), (1000, 1, 10935)):
            for delta in (0, -1):
                flags = fixture(self.root, "s3")
                flags["FREERTOS_HZ"] = str(hz)
                state = ARMED.replace("10500", str(500 + minimum + delta)).replace(
                    "link_retries=0", f"link_retries={link}")
                for name in ("ready.log", "after.log"):
                    path = self.root / name
                    path.write_text(path.read_text().replace(ARMED, state))
                with self.subTest(tick_rate=hz, link_retries=link, delta=delta):
                    if delta:
                        with self.assertRaises(ValueError):
                            verify(self.root, "s3", flags, ELF)
                    else:
                        verify(self.root, "s3", flags, ELF)

    def test_postboot_thread_continuity(self):
        for uart in (False, True):
            flags = self.uart_fixture() if uart else fixture(self.root, "s3")
            # Recovery itself can change role and router locator.
            path = self.root / "before.log"
            path.write_text(path.read_text().replace("role=router", "role=leader")
                            .replace("rloc16=0400", "rloc16=0800").replace("mle_leader=0", "mle_leader=1"))
            verify(self.root, "s3", flags, ELF, uart_restart=uart)
            path = self.root / "after.log"
            text = path.read_text()
            for key in ("mle_part_chg", "mle_detached", "mle_child", "mle_router", "mle_leader"):
                old = 1 if key == "mle_router" else 0
                path.write_text(text.replace(f"{key}={old}", f"{key}=2"))
                with self.subTest(uart=uart, key=key), self.assertRaises(ValueError):
                    verify(self.root, "s3", flags, ELF, uart_restart=uart)
            path.write_text(text.replace("mle_attach=1", "mle_attach=2"))
            verify(self.root, "s3", flags, ELF, uart_restart=uart)

    def test_permissions_recorded_on_restart(self):
        flags = fixture(self.root, "s3")
        path = self.root / "ready.log"
        text = path.read_text().replace("routes ready", "withdrawal_ra=none cleanup=none\nroutes ready")
        text = text.replace(BOOT, QUIET + BOOT)
        path.write_text(text)
        verify(self.root, "s3", flags, ELF)
        for old, new in (("withdrawal_ra=none", "withdrawal_ra=sent"), ("cleanup=none", "cleanup=failed"),
                         ("matter_grants=0", "matter_grants=1"), ("auto_matter=0", "auto_matter=1"),
                         ("auto_reverse_echo=0", "auto_reverse_echo=1"), ("reverse_requests=0", "reverse_requests=1"),
                         ("manual_service=off", "manual_service=udp/5540"), ("service_requests=0", "service_requests=1"),
                         ("manual_service_reports=0", "manual_service_reports=1")):
            path.write_text(text.replace(old, new))
            with self.subTest(field=old), self.assertRaises(ValueError):
                verify(self.root, "s3", flags, ELF)

    def test_probe_span(self):
        flags = fixture(self.root, "s3")
        path = self.root / "after.log"
        path.write_text(path.read_text().replace("uptime_s=120 uptime=0d00h02m00s", "uptime_s=61 uptime=0d00h01m01s")
                        .replace("sample_s=120", "sample_s=61"))
        ping = self.root / "wired.txt"
        ping.write_text(PING.replace("12:00:00.", "23:59:59.").replace("12:00:01.", "00:00:00."))
        verify(self.root, "s3", flags, ELF)
        ping.write_text(PING.replace("12:00:01.", "12:00:10."))
        with self.assertRaises(ValueError):
            verify(self.root, "s3", flags, ELF)
        # Reordered replies after a timeout. A longer first RTT must not
        # disappear from the bound just because that reply arrived last.
        for delay in (1200, 2400):
            lines = PING.splitlines()
            lines[1:3] = ["12:00:01.000000 Request timeout for seq 0",
                          lines[2].replace(".000000 ", ".032000 "),
                          lines[1].replace("12:00:00.000000", f"12:00:0{delay//1000}.{delay%1000:03}000")
                          .replace("30.000 ms", f"{delay}.000 ms")]
            lines[-1] = (f"round-trip min/avg/max/std-dev = 32.000/{(delay+32)/2:.3f}/"
                         f"{delay}.000/{(delay-32)/2:.3f} ms")
            ping.write_text("\n".join(lines) + "\n")
            if delay == 1200:
                self.assertTrue(verify(self.root, "s3", flags, ELF)["interim_timeout"])
            else:
                with self.assertRaises(ValueError):
                    verify(self.root, "s3", flags, ELF)

    def test_permission_and_forwarding(self):
        for command in ("auto", "stop", "publish", "boot save", "boot off", "  stop", "boot\toff",
                        "reverse on", "service udp 5540", "srp on", "srp mdns require", "srp  mdns\tfollow",
                        "mld off", "btmf on", "group standby ff35::1 5540 fd11::1"):
            self.reject("ready.log", BOOT, f"open-br> lab {command}\n{BOOT}")
        for command in ("ot thread start", "ot dataset commit active", "ot state router",
                        "open-br> ot ifconfig up", "open-br> ot reset", "ot br enable", "open-br>ot br disable",
                        "open-br> ot br routeprf low", "ot br\trioprf  clear", "ot br omrconfig auto",
                        "ot br omrconfig disable", "ot br omrconfig custom fd22::/64 med"):
            self.reject("ready.log", BOOT, f"{command}\n{BOOT}")
        for stage in ("before", "ready", "after"):
            for pending in (0, 1):
                self.reject(stage + ".log", BOOT, f"mdns_follow=1 pending={pending}\n{BOOT}")
        flags = fixture(self.root, "s3")
        path = self.root / "ready.log"
        path.write_text(path.read_text() + "open-br> ot state\nopen-br> lab group status\nopen-br> lab srp status\n"
                        "ot br state\nopen-br> ot br routeprf\not br rioprf\nopen-br> ot br omrconfig\n")
        verify(self.root, "s3", flags, ELF)
        self.reject("before.log", BOOT, "Next boot: idle")
        self.reject("after.log", "RIO=med", "RIO=low")
        for old, new in (("enabled=1", "enabled=0"), ("thread=fd22", "thread=fd33"),
                         ("failures=0", "failures=1"), ("denied=0", "denied=1"),
                         ("requests=6", "requests=5"), ("replies=6", "replies=7")):
            self.reject("after.log", old, new)

    def test_ping(self):
        for bad in ("", PING * 2, PING.replace("seq=1", "seq=0"), PING.replace("2 packets received", "1 packet received"),
                    PING.replace("fd11::1", "fd33::1"), wired(0, "fd33::ab", 8)):
            self.reject("wired.txt", PING, bad)


if __name__ == "__main__":
    unittest.main()
