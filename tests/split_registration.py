"""Read-only split registration using synthetic firmware replies and add receipts."""
import importlib.util
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import split_registration as trial

spec = importlib.util.spec_from_file_location("pub_fixture", Path(__file__).with_name("split_publishers.py"))
pub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pub)

STATS = """manual_reverse_echo=0 reverse_requests=8 reverse_replies=7
auto_reverse_echo=0
manual_service=off service_requests=19 service_replies=15 service_errors=2 service_unreachable=1
auto_matter=0
matter_grants=3 matter_remaining_ms=0 matter_peers=0
manual_service_reports=0
"""
GROUP = "group active=0 joined=0 port=5540 queued=9 sent=7 dropped=2 ethernet=3 errors=1 rejected=4 pending=0\n"


def fixture(enabled=False):
    replies, adds = {}, {}
    for board in pub.DIGESTS:
        replies[board, "lab group status"] = GROUP
        sections = re.split(r"(?m)^((?:ot .*|lab status|lab srp status))\n", pub.sample(board))
        for command, value in zip(sections[1::2], sections[2::2]):
            if command.startswith("ot srp client service add "):
                adds[board] = (command, value)
                continue
            if command == "lab status":
                value = "Next boot: off\n" + value + STATS
                if board in trial.GATEWAYS:
                    value = value.replace("lab enabled=", "Route update failures=0\nlab enabled=")
            if command == "lab srp status":
                value += """dnssd_success=0 dnssd_srp=0 dnssd_name_error=0 dnssd_failure=0
mdns enabled=0 owned=0 bound=0 listening=0 tx_multicast=0 tx_unicast=0 tx_dropped=0 rx=0 rx_dropped=0 open_failed=0
mdns_lwip bound=0 open=0 socket=0 opened=0 open_failed=0 tx=0 tx_dropped=0 rx=0 rx_dropped=0 stale=0 stops=0 released=1
mdns_required=0
"""
                if enabled:
                    value = value.replace("enabled=0 owned=0 bound=0 listening=0", "enabled=1 owned=1 bound=1 listening=1")
                    value = value.replace("bound=0 open=0 socket=0 opened=0", "bound=1 open=1 socket=1 opened=2")
                    value = value.replace("released=1", "released=0")
            replies[board, command] = value
    return replies, adds


def flags(path):
    if "mp10" in path.name:
        return dict(pub.UART, LAB_RCP_RX="18", LAB_RCP_TX="17")
    return pub.USB if "p4" in path.name else pub.UART


class Registration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "registration"
        self.replies, self.adds = fixture()
        self.calls = []

    def exchange(self, board, command):
        self.calls.append((board, command))
        return self.replies[board, command]

    def capture(self, *, enabled=False):
        with patch.object(pub.trial, "verify_fleet", return_value=pub.DIGESTS), \
             patch.object(pub.trial, "boot_capable", return_value=True), \
             patch.object(pub.trial, "read_flags", side_effect=flags):
            return trial.collect(self.path, pub.SERVERS, pub.PEERS, self.root, self.exchange, self.adds, enabled=enabled)

    def test_read_only(self):
        self.assertEqual(self.capture(), {"mp10": 53531, "p4": 53532})
        self.assertCountEqual(self.calls, self.replies.keys())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o700)
        for board in pub.DIGESTS:
            self.assertLess(self.calls.index((board, "lab group status")), self.calls.index((board, "lab status")))
            file = self.path / (board + ".log")
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(file.read_text().splitlines(), [line.strip() for line in pub.sample(board).splitlines()])
        self.calls.clear()
        with self.assertRaises(FileExistsError):
            self.capture()
        self.assertFalse(self.calls)

    def test_reject_active_forwarding(self):
        changes = (("manual_reverse_echo=0", "manual_reverse_echo=1"),
                   ("auto_reverse_echo=0", "auto_reverse_echo=1"),
                   ("manual_service=off", "manual_service=udp/5540"),
                   ("auto_matter=0", "auto_matter=1"),
                   ("matter_remaining_ms=0", "matter_remaining_ms=1"),
                   ("matter_peers=0", "matter_peers=1"),
                   ("manual_service_reports=0", "manual_service_reports=1"))
        for board in pub.DIGESTS:
            for old, new in changes:
                self.path = self.root / f"{board}-{old}"
                self.replies, self.adds = fixture()
                key = board, "lab status"
                self.replies[key] = self.replies[key].replace(old, new)
                with self.subTest(board=board, field=old), self.assertRaises(ValueError):
                    self.capture()

    def test_reject_incomplete_stats(self):
        for index, line in enumerate(STATS.splitlines(True)):
            for name, bad in (("missing", ""), ("duplicate", line * 2), ("malformed", line[:-1] + "x\n")):
                self.path = self.root / f"{index}-{name}"
                self.replies, self.adds = fixture()
                key = ("mp10" if index % 2 else "waveshare"), "lab status"
                self.replies[key] = self.replies[key].replace(line, bad)
                with self.subTest(row=index, name=name), self.assertRaises(ValueError):
                    self.capture()

    def test_reject_active_or_invalid_group(self):
        for board in pub.DIGESTS:
            for index, value in enumerate(("", GROUP * 2, GROUP.replace("active=0", "active=1"),
                                           GROUP.replace("joined=0", "joined=1"),
                                           GROUP.replace("pending=0", "pending=1"),
                                           GROUP.replace("queued=9", "queued=bad"),
                                           GROUP.replace("port=5540", "port=65536"))):
                self.path = self.root / f"{board}-{index}"
                self.replies[board, "lab group status"] = value
                with self.subTest(board=board, group=value), self.assertRaises(ValueError):
                    self.capture()
            self.replies[board, "lab group status"] = GROUP

    def test_recheck_before_withdrawal(self):
        self.replies, self.adds = fixture(enabled=True)
        self.assertEqual(self.capture(enabled=True), {"mp10": 53531, "p4": 53532})
        self.path = self.root / "wrong-phase"
        with self.assertRaises(ValueError):
            self.capture()
        self.path = self.root / "one-open"
        key = ("mp10", "lab srp status")
        self.replies[key] = fixture()[0][key]
        with self.assertRaises(ValueError):
            self.capture(enabled=True)

    def test_require_receipts_before_queries(self):
        first, second = self.adds.values()
        for value in ({}, {**self.adds, "p4": second}, dict(s3=second, waveshare=first),
                      dict(self.adds, s3=(first[0], "Error 1\nDone")),
                      dict(self.adds, s3=(first[0], "Done\nDone")),
                      dict(self.adds, s3=(first[0] + "\nlab stop", "Done"))):
            self.adds = value
            with self.assertRaises(ValueError):
                self.capture()
            self.assertFalse(self.path.exists())
            self.assertFalse(self.calls)

    def test_restore_and_stop_history(self):
        for i, withdrawal in enumerate(("none", "sent")):
            self.path = self.root / str(i)
            self.replies, self.adds = fixture()
            key = ("s3", "lab status")
            armed = ("boot_restore=armed started_ms=500 finished_ms=10500 role_waits=3 "
                     "link_waits=0 role_retries=1 link_retries=0")
            stopped = (f"withdrawal_ra={withdrawal} cleanup=ok\nautomatic routes inactive\n"
                       "Route update failures=0\nlab enabled=0")
            self.replies[key] = self.replies[key].replace("Next boot: off", armed).replace("lab enabled=0", stopped)
            gateway = ("mp10", "lab status")
            self.replies[gateway] = self.replies[gateway].replace(
                "routes ready", "withdrawal_ra=none cleanup=none\nroutes ready")
            self.assertEqual(self.capture(), {"mp10": 53531, "p4": 53532})

    def test_reject_unsettled_publishers(self):
        for i, history in enumerate(("boot_restore=pending", "withdrawal_ra=sent cleanup=failed",
                                     "withdrawal_ra=missing cleanup=ok", "withdrawal_ra=queued cleanup=ok",
                                     "withdrawal_ra=output_failed cleanup=ok", "withdrawal_ra=enqueue_failed cleanup=ok")):
            self.path = self.root / str(i)
            self.replies, self.adds = fixture(enabled=True)
            key = ("waveshare", "lab status")
            if history.startswith("boot_restore"):
                self.replies[key] = self.replies[key].replace("Next boot: off", history)
            else:
                self.replies[key] = self.replies[key].replace(
                    "lab enabled=0", history + "\nautomatic routes inactive\nRoute update failures=0\nlab enabled=0")
            with self.subTest(history=history), self.assertRaises(ValueError):
                self.capture(enabled=True)

    def test_reject_partial_and_inconsistent_replies(self):
        for index, (board, command, old, new) in enumerate([
            ("s3", "lab status", "lab enabled=0", "lab enabled=1"),
            ("s3", "lab status", "Next boot: off", "boot_restore=pending"),
            ("mp10", "lab status", "Next boot: off", "withdrawal_ra=none cleanup=failed"),
            ("mp10", "lab status", "failures=0", "failures=1"),
            ("p4", "lab status", "partition=42", "partition=43"),
            ("s3", "lab status", pub.boot_line("s3"), ""),
            ("mp10", "lab status", pub.boot_line("mp10"), pub.boot_line("p4")),
            ("p4", "lab status", pub.boot_line("p4"), "ignored row\n" + pub.boot_line("p4")),
            ("waveshare", "lab status", "Next boot: off", "extra " + pub.boot_line("waveshare")),
            ("s3", "lab status", "Next boot: off", "app_elf_sha256=duplicate"),
            ("p4", "lab srp status", "socket=0", "socket=1"),
            ("p4", "lab srp status", "mdns_required=0", "mdns_required=0\nmdns_follow=1 pending=1"),
            ("waveshare", "ot srp client state", "Done", ""),
            ("s3", "ot srp client service", "Registered", "Removed"),
            ("mp10", "ot srp server service", "v=31", "v=32"),
        ]):
            self.path = self.root / str(index)
            self.replies, self.adds = fixture()
            self.assertIn(old, self.replies[board, command])
            self.replies[board, command] = self.replies[board, command].replace(old, new)
            with self.subTest(board=board, command=command), self.assertRaises(ValueError):
                self.capture()


if __name__ == "__main__":
    unittest.main()
