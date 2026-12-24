"""Synthetic same-boot P4 USB recovery evidence, no transport or device access."""
from pathlib import Path
import sys
import tempfile
import unittest

from soak_fixtures import record, wired

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from usb_trial import verify


ELF = "a" * 64
FLAGS = dict(IDF_TARGET='"esp32p4"', P4_ZBT2_USB_VID="0x303a", P4_ZBT2_USB_PID="0x831a",
             P4_ZBT2_BAUDRATE="460800")
ARMED = ("boot_restore=armed started_ms=500 finished_ms=10500 role_waits=3 link_waits=0 "
         "role_retries=1 link_retries=0")
AUTO = "Next boot: automatic, OMR=auto RIO=med (requires matching dataset)"
BOOT_ID = "usb_boot_id=0123456789abcdef"
PING = wired(0, "fd22::ab", 1232)
PHASES = ("before", "ready", "after")


def fixture(root, *, idle=False, attempts=3, automatic=True, owner=None, spinel=None):
    if owner is None:
        owner = idle
    if spinel is None:
        spinel = not idle
    for i, phase in enumerate(PHASES):
        recovered = int(i > 0)
        count = 10 + int(not idle) * recovered + 2 * (i == 2)
        activity = 10 + 2 * i
        status = f"""{ARMED if automatic else 'boot_restore=not_started'}
app_elf_sha256={ELF}
host=esp32p4 usb_cdc=303a:831a baud=460800 role=router channel=20 rcp=test
thread_router rloc16=0400 partition=12
routes ready ethernet=fd11::/64 thread=fd22::/64
Route update failures=0
lab enabled=1 requests={count} replies={count} denied=0
manual_reverse_echo=0 reverse_requests=0 reverse_replies=0
auto_reverse_echo=0
manual_service=off service_requests=0 service_replies=0 service_errors=0 service_unreachable=0
auto_matter=0
matter_grants=0 matter_remaining_ms=0 matter_peers=0
manual_service_reports=0
{AUTO if automatic else 'Next boot: idle'}
usb ready=1 fault=0 halted=0 disconnects={recovered} errors=0 overflows=0 tx_failures=0 attempts={recovered*attempts} reopens={recovered} restore_requests=0
usb_recovery episodes={recovered} restart_due_uptime_ms=0
{BOOT_ID}
usb_quarantined=0 idle_attempts={recovered*owner} spinel_confirmations={recovered}
"""
        counters = (f" mac_tx={activity} mac_rx={activity} mac_ack_req={activity} mac_acked={activity}"
                    " mac_direct_exp=0 mac_indirect_exp=0 mac_cca=0 mac_abort=0 mac_busy=0 mac_dup=0 mac_fcs=0"
                    f" rcp_timeout={recovered*spinel} rcp_reset=0 rcp_restore={recovered*spinel} spinel_parse=0")
        health = record("p4", i + 1, 60).replace("esp_timer=900", "esp_timer=900 usb_watch=900")
        health = health.replace(f"ip_tx_ok={i+1}", f"ip_tx_ok={activity}").replace(
            f"ip_rx_ok={i+1}", f"ip_rx_ok={activity}")
        (root / f"{phase}.log").write_text(status + health.replace(" sample_s=", counters + " sample_s="))
    (root / "wired.txt").write_text(PING)


class UsbTrial(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def reject(self, phases, old, new, *, idle=False):
        with self.subTest(phases=phases, old=old, new=new, idle=idle):
            fixture(self.root, idle=idle)
            for phase in phases:
                path = self.root / f"{phase}.log"
                text = path.read_text()
                self.assertIn(old, text)
                path.write_text(text.replace(old, new, 1))
            with self.assertRaises(ValueError):
                verify(self.root, FLAGS, ELF, idle=idle)

    def test_mac_layout(self):
        extended = "mac_fcs=0 mac_unknown=3 mac_sec=1"
        for phases in (("before",), ("ready", "after"), ("ready",)):
            self.reject(phases, "mac_fcs=0", extended)
        fixture(self.root)
        with self.assertRaisesRegex(ValueError, "MAC counters disagree"):
            verify(self.root, FLAGS, ELF, expected_mac_extra=True)
        for phase in PHASES:
            path = self.root / f"{phase}.log"
            path.write_text(path.read_text().replace("mac_fcs=0", extended))
        with self.assertRaisesRegex(ValueError, "MAC counters disagree"):
            verify(self.root, FLAGS, ELF, expected_mac_extra=False)
        result = verify(self.root, FLAGS, ELF, idle=False, expected_mac_extra=True)
        self.assertEqual(result["probe_traffic"]["mac"]["mac_unknown"], 0)

    def test_routing_intervention(self):
        for command in ("open-br> ot br routeprf low", "ot br rioprf clear", "ot br disable\nDone\not br enable"):
            self.reject(("ready",), "routes ready", command + "\nDone\nroutes ready")

    def test_usb_health_agrees_with_status(self):
        fixture(self.root)
        flags = FLAGS
        for phase in ("before", "ready", "after"):
            path = self.root / (phase + ".log")
            text = path.read_text()
            row = next(line for line in text.splitlines() if line.startswith("usb ready="))
            block = "".join(" usb_" + field for field in row.split()[1:])
            path.write_text(text.replace("alloc_blocks=20", "alloc_blocks=20" + block))
        verify(self.root, flags, ELF)
        saved = path.read_text()
        path.write_text(saved.replace("usb_disconnects=", "usb_disconnects=9"))
        with self.assertRaisesRegex(ValueError, "USB changed"):
            verify(self.root, flags, ELF)
        path.write_text(saved.replace(block, ""))
        with self.assertRaisesRegex(ValueError, "mixed USB"):
            verify(self.root, flags, ELF)

    def test_recovery(self):
        for idle in (False, True):
            for automatic in (False, True):
                for attempts in (1, 5):
                    with self.subTest(idle=idle, automatic=automatic, attempts=attempts):
                        fixture(self.root, idle=idle, attempts=attempts, automatic=automatic)
                        verify(self.root, FLAGS, ELF, idle=idle)
            fixture(self.root, idle=idle, owner=True, spinel=True)
            verify(self.root, FLAGS, ELF, idle=idle)

    def test_false_readiness(self):
        for field, bad in (("ready=1", "ready=0"), ("fault=0", "fault=1"), ("halted=0", "halted=1"),
                           ("usb_quarantined=0", "usb_quarantined=1"),
                           ("restart_due_uptime_ms=0", "restart_due_uptime_ms=180000"),
                           ("usb_watch=900", "usb_watch=inactive"), (" usb_watch=900", ""),
                           ("routes ready", "routes inactive"), ("Route update failures=0", "Route update failures=1"),
                           ("lab enabled=1", "lab enabled=0"), ("rcp_restore=1 ", ""),
                           (" sample_s=120", "")):
            self.reject(("ready",), field, bad)
        self.reject(("ready",), BOOT_ID, BOOT_ID + "\n" + BOOT_ID)
        self.reject(("ready",), BOOT_ID + "\n", "")
        episode = "usb_recovery episodes=1 restart_due_uptime_ms=0"
        self.reject(("ready",), episode + "\n" + BOOT_ID, BOOT_ID + "\n" + episode)
        self.reject(("ready",), BOOT_ID, BOOT_ID + "\nintervening status")

    def test_p4_status_boot_id(self):
        fixture(self.root)
        self.assertFalse(verify(self.root, FLAGS, ELF)["p4_boot_id_checked"])
        with self.assertRaises(ValueError):
            verify(self.root, FLAGS, ELF, require_p4_id=True)
        marker = BOOT_ID.replace("usb_", "p4_")
        for phase in PHASES:
            path = self.root / f"{phase}.log"
            path.write_text(path.read_text().replace("routes ready", marker + "\nroutes ready"))
        report = verify(self.root, FLAGS, ELF, require_p4_id=True)
        self.assertTrue(report["p4_boot_id_checked"])
        self.assertNotIn("0123456789abcdef", str(report))
        saved = path.read_text()
        for modified in (saved.replace(marker + "\n", ""), saved.replace(marker, marker[:-1] + "0"),
                         saved.replace("0123456789abcdef", "0123456789abcde0")):
            path.write_text(modified)
            with self.assertRaises(ValueError):
                verify(self.root, FLAGS, ELF)
        path.write_text(saved)
        # Stable IDs from different status and USB transcripts must not match.
        for phase in PHASES:
            path = self.root / f"{phase}.log"
            path.write_text(path.read_text().replace(marker, marker[:-1] + "0"))
        with self.assertRaisesRegex(ValueError, "boot IDs disagree"):
            verify(self.root, FLAGS, ELF)

    def test_same_boot(self):
        self.reject(("ready", "after"), BOOT_ID, "usb_boot_id=0123456789abcde0")
        for old, new in ((BOOT_ID, "usb_boot_id=0123456789abcde0"), (ELF, "b" * 64),
                         (AUTO, "Next boot: idle"), (ARMED, "boot_restore=not_started"),
                         ("reset=poweron reset_code=1", "reset=sw reset_code=3"),
                         ("role=router", "role=child"), ("partition=12", "partition=13"),
                         ("thread=fd22", "thread=fd33"), ("rcp=test", "rcp=changed"),
                         ("ip_tx_ok=14", "ip_tx_ok=0"), ("mac_tx=14", "mac_tx=0")):
            self.reject(("after",), old, new)
        fixture(self.root)
        path = self.root / "after.log"
        path.write_text(path.read_text().replace("uptime_s=180 uptime=0d00h03m00s",
                                                 "uptime_s=120 uptime=0d00h02m00s")
                        .replace("sample_s=180", "sample_s=120"))
        with self.assertRaises(ValueError):
            verify(self.root, FLAGS, ELF)

    def test_probe_traffic(self):
        for key in ("ip_tx_ok", "ip_rx_ok", "mac_tx", "mac_rx"):
            for value in (12, 13):
                self.reject(("after",), f"{key}=14", f"{key}={value}")
        fixture(self.root)
        traffic = verify(self.root, FLAGS, ELF)["probe_traffic"]
        self.assertEqual(traffic["ip"]["ip_rx_ok"], 2)
        self.assertEqual(traffic["mac"]["mac_tx"], 2)

    def test_recovery_backoff(self):
        # The same six-second interval accommodates a first-try reopen,
        # but cannot fit the five scheduled sleeps (1 + 2 + 4 + 8 + 12).
        for attempts in (1, 5):
            fixture(self.root, attempts=attempts)
            path = self.root / "ready.log"
            path.write_text(path.read_text().replace("uptime_s=120 uptime=0d00h02m00s",
                                                     "uptime_s=66 uptime=0d00h01m06s")
                            .replace("sample_s=120", "sample_s=66"))
            if attempts == 1:
                verify(self.root, FLAGS, ELF)
            else:
                with self.assertRaises(ValueError):
                    verify(self.root, FLAGS, ELF)

    def test_fault_counts(self):
        for field in ("disconnects", "episodes", "reopens", "spinel_confirmations"):
            for bad in (0, 2):
                self.reject(("ready", "after"), f"{field}=1", f"{field}={bad}")
            self.reject(("before",), f"{field}=0", f"{field}=1")
        for bad in (0, 6, 4294967296):
            self.reject(("ready", "after"), " attempts=3", f" attempts={bad}")
        for name in ("disconnects", "episodes", "reopens", "spinel_confirmations", "rcp_timeout", "rcp_restore"):
            self.reject(("after",), f"{name}=1", f"{name}=2")
        for name in ("errors", "overflows", "tx_failures", "restore_requests", "idle_attempts",
                     "rcp_reset", "spinel_parse"):
            self.reject(("after",), f" {name}=0", f" {name}=1")
        self.reject(("after",), " attempts=3", " attempts=4")

    def test_prior_recovery_does_not_count_again(self):
        fixture(self.root, attempts=5)
        # Include an older, already confirmed episode from this same boot.
        for i, phase in enumerate(PHASES):
            path = self.root / f"{phase}.log"
            text = path.read_text()
            count = int(i > 0)
            for field in ("disconnects", "episodes", "reopens", "spinel_confirmations"):
                text = text.replace(f"{field}={count}", f"{field}={count + 1}")
            path.write_text(text.replace(f" attempts={count*5}", f" attempts={count*5 + 1}"))
        verify(self.root, FLAGS, ELF)
        before = self.root / "before.log"
        ready = (self.root / "ready.log").read_text()
        old = before.read_text()
        before.write_text(old[:old.index("usb ready=")] +
                          ready[ready.index("usb ready="):ready.index("health uptime_s=")] +
                          old[old.index("health uptime_s="):])
        with self.assertRaises(ValueError):
            verify(self.root, FLAGS, ELF)

    def test_idle_path(self):
        self.reject(("ready", "after"), "idle_attempts=1", "idle_attempts=0", idle=True)
        self.reject(("ready", "after"), "idle_attempts=1", "idle_attempts=2", idle=True)
        # Only the pre-fault counters differ. The two measured echoes still match.
        self.reject(("before",), "requests=10 replies=10", "requests=9 replies=9", idle=True)

    def test_permissions_and_transit(self):
        self.reject(("ready",), AUTO, "open-br> lab srp mdns follow\n" + AUTO)
        self.reject(("after",), AUTO, "mdns_follow=1 pending=0\n" + AUTO, idle=True)
        for name in ("manual_reverse_echo", "auto_reverse_echo", "auto_matter", "matter_remaining_ms",
                     "matter_peers", "manual_service_reports"):
            self.reject(("ready", "after"), name + "=0", name + "=1")
        self.reject(("ready", "after"), "manual_service=off", "manual_service=udp/5540")
        self.reject(("ready",), "auto_matter=0\n", "")
        for old, new in (("requests=13", "requests=12"), ("replies=13", "replies=14"), ("denied=0", "denied=1")):
            self.reject(("after",), old, new)

    def test_probe_role_continuity(self):
        for idle in (False, True):
            for key in ("mle_part_chg", "mle_detached", "mle_child", "mle_router", "mle_leader"):
                old = int(key == "mle_router")
                self.reject(("after",), f"{key}={old}", f"{key}={old+1}", idle=idle)
            # During the fault the router may detach and rejoin. A later
            # attach attempt alone does not establish another role change.
            fixture(self.root, idle=idle)
            for phase in ("ready", "after"):
                path = self.root / f"{phase}.log"
                text = path.read_text().replace("mle_detached=0", "mle_detached=1").replace(
                    "mle_router=1", "mle_router=2")
                if phase == "after":
                    text = text.replace("mle_attach=1", "mle_attach=2")
                path.write_text(text)
            verify(self.root, FLAGS, ELF, idle=idle)

    def test_intervening_permissions(self):
        # Even when every grant reads off, these cumulative totals expose
        # other forwarding or a new Matter grant between snapshots.
        fields = ("reverse_requests", "reverse_replies", "service_requests", "service_replies",
                  "service_errors", "service_unreachable", "matter_grants")
        for idle in (False, True):
            for key in fields:
                for phases in (("ready", "after"), ("after",), ("before",)):
                    self.reject(phases, key + "=0", key + "=1", idle=idle)
            fixture(self.root, idle=idle)
            for phase in PHASES:
                path = self.root / f"{phase}.log"
                text = path.read_text()
                for key in fields:
                    text = text.replace(key + "=0", key + "=17")
                path.write_text(text)
            verify(self.root, FLAGS, ELF, idle=idle)
        self.reject(PHASES, "matter_grants=0", "matter_grants=4294967296")

    def test_probe_timing(self):
        for idle in (False, True):
            fixture(self.root, idle=idle)
            path = self.root / "after.log"
            path.write_text(path.read_text().replace("uptime_s=180 uptime=0d00h03m00s",
                                                     "uptime_s=121 uptime=0d00h02m01s")
                            .replace("sample_s=180", "sample_s=121"))
            ping = self.root / "wired.txt"
            ping.write_text(PING.replace("12:00:00.", "23:59:59.").replace("12:00:01.", "00:00:00."))
            verify(self.root, FLAGS, ELF, idle=idle)
            ping.write_text(PING.replace("12:00:01.", "12:00:10."))
            with self.assertRaises(ValueError):
                verify(self.root, FLAGS, ELF, idle=idle)

    def test_wired(self):
        fixture(self.root)
        for bad in ("", PING * 2, PING.replace("seq=1", "seq=0"), wired(0, "fd22::ab", 8),
                    PING.replace("fd11::1", "fd33::1"), wired(0, "fd33::ab", 1232)):
            (self.root / "wired.txt").write_text(bad)
            with self.subTest(ping=bad), self.assertRaises(ValueError):
                verify(self.root, FLAGS, ELF)


if __name__ == "__main__":
    unittest.main()
