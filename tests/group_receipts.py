"""Offline receipt evidence for the OpenThread UDP multicast trial."""
from ipaddress import IPv6Address
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from group_receipts import verify_receipts


ID = "0123456789abcdef"
BRACKET = [ID, "Done"]
FIRST = "23 bytes from fd12::2 49000 OBR1-0123456789abcdef-1"
SECOND = "23 bytes from fd12::3 49001 OBR1-0123456789abcdef-2"
EXPECTED = [(IPv6Address("fd12::2"), 49000, b"OBR1-0123456789abcdef-1"),
            (IPv6Address("fd12::3"), 49001, b"OBR1-0123456789abcdef-2")]


class Receipts(unittest.TestCase):
    def reject(self, lines, expected=EXPECTED):
        with self.assertRaises(ValueError) as failure:
            verify_receipts(lines, expected)
        for sensitive in (ID, "fd12", "49000", "OBR1-", "PRIVATE"):
            self.assertNotIn(sensitive, str(failure.exception))

    def test_out_of_order_and_prompts(self):
        for prefix in ("", "> ", "open-br> "):
            with self.subTest(prefix=prefix):
                lines = (["open-br> ot extaddr"] + BRACKET + ["ot udp open", "Done", prefix + SECOND,
                         prefix + FIRST.replace("fd12::2", "FD12:0:0:0:0:0:0:2"), "ot extaddr"] + BRACKET)
                self.assertEqual(verify_receipts((line + "\r\n" for line in lines), EXPECTED), ID)

    def test_unsubscribed_still_requires_identity(self):
        self.assertEqual(verify_receipts(BRACKET + ["open-br> "] + BRACKET, []), ID)
        for lines in ([], BRACKET, BRACKET + [ID], BRACKET + [FIRST] + BRACKET,
                      BRACKET + ["PRIVATE OBR1-"] + BRACKET):
            self.reject(lines, [])

    def test_exactly_once(self):
        for received in ([], [FIRST], [SECOND, SECOND], [FIRST, SECOND, FIRST],
                         [FIRST, SECOND, "OBR1-PRIVATE"], [FIRST, SECOND, "noise " + FIRST]):
            self.reject(BRACKET + received + BRACKET)
        self.reject(BRACKET + [FIRST, SECOND] + BRACKET, EXPECTED + EXPECTED[:1])

    def test_receiver_restart_during_drain(self):
        # Both deliveries and matching extaddr replies survive in the log.
        # A rising counter across a restart cannot prove four further polls.
        start = BRACKET + [FIRST, SECOND, "> counters mac", "TxDataPoll: 3", "Done", "> counters mac"]
        end = ["TxDataPoll: 8", "Done"] + BRACKET
        self.assertEqual(verify_receipts(start + end, EXPECTED), ID)
        for fault in ("ESP-ROM:esp32s3-20210327", "> rst:0x1 (POWERON),boot:0x8",
                      "  open-br> Guru Meditation Error: PRIVATE", "UART restart withheld"):
            with self.subTest(fault=fault):
                self.reject(start + [fault] + end)
                self.reject(BRACKET + [fault] + BRACKET, [])

    def test_malformed_or_wrong_delivery(self):
        for bad in (FIRST.replace("23 bytes", "22 bytes"), FIRST.replace("23 bytes", "24 bytes"),
                    FIRST.replace("fd12::2", "fd12::3"), FIRST.replace("fd12::2", "fd12:::2"),
                    FIRST.replace("49000", "49001"), FIRST.replace("49000", "0"),
                    FIRST.replace("OBR1-", "OBR1-OBR1-"), FIRST[:-1], FIRST + " PRIVATE",
                    FIRST + "\0", FIRST + "\nPRIVATE", "garbled " + FIRST, "open-br>" + FIRST):
            self.reject(BRACKET + [bad, SECOND] + BRACKET)

    def test_partial_and_cross_receiver_logs(self):
        data = [FIRST, SECOND]
        for lines in (data, data + BRACKET, BRACKET + data, BRACKET + data + [ID],
                      [ID, "Error"] + data + BRACKET, BRACKET + data + [ID.upper(), "Done"],
                      BRACKET + data + ["1123456789abcdef", "Done"], BRACKET + data + BRACKET * 2,
                      [FIRST] + BRACKET + [SECOND] + BRACKET, BRACKET + [FIRST] + BRACKET + [SECOND],
                      BRACKET + data + BRACKET + ["ot extaddr"]):
            self.reject(lines)

    def test_identity_must_belong_to_its_command(self):
        command = ["open-br> ot extaddr "]
        received = [FIRST, SECOND]
        self.assertEqual(verify_receipts(command + BRACKET + received + command + BRACKET, EXPECTED), ID)
        # A displaced hex row in another command's output cannot replace
        # the closing identity or hide a receiver change across the window.
        for changed in ([], ["1123456789abcdef "], ["1123456789ABCDEF"]):
            self.reject(command + BRACKET + received + command + changed +
                        ["Done", "ot counters mac", "TxDataPoll: 9"] + BRACKET)
        self.reject(command + BRACKET + received + ["ot counters mac"] + BRACKET)
        self.reject(BRACKET + received + command + BRACKET)


if __name__ == "__main__":
    unittest.main()
