"""Synthetic replies from the pinned OpenThread SRP server service command."""
from ipaddress import IPv6Address
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from studio_service import parse_service

PEER = IPv6Address("fd10::1")
NAME = "studio._demo._udp.default.service.arpa."


def reply(ms, peer):
    """Build one echo-free leader reply for the studio lifecycle trial."""
    if ms == "deleted":
        return f"""{NAME}
    deleted: true
    key-lease: 900
    remaining key-lease: 719.500
Done"""
    seconds, fraction = divmod(ms, 1000)
    return f"""{NAME}
    deleted: false
    subtypes: (null)
    port: 12347
    priority: 0
    weight: 0
    ttl: 180
    lease: 180
    key-lease: 900
    remaining lease: {seconds}.{fraction:03}
    remaining key-lease: {seconds+720}.{fraction:03}
    TXT: [v=33]
    host: lab-node.default.service.arpa.
    addresses: [{peer}]
Done"""


class Studio(unittest.TestCase):
    def test_remaining_service_milliseconds(self):
        for value in (1, 999, 1000, 153119, 171567, 180000, "deleted"):
            for sep in ("\n", "\r\n"):
                for end in ("", sep):
                    text = reply(value, PEER).replace("\n", sep) + end
                    with self.subTest(value=value, sep=sep, end=end):
                        result = parse_service(text, PEER)
                        self.assertIs(type(result), type(value))
                        self.assertEqual(result, value)

    def test_retained_bench_before_or_after_studio(self):
        for value in (1, 180000, "deleted"):
            studio = reply(value, PEER).removesuffix("Done")
            for remaining in ("0.001", "900.000"):
                bench = reply("deleted", PEER).replace("studio.", "bench.").replace(
                    "719.500", remaining).removesuffix("Done")
                for records in (bench + studio, studio + bench):
                    self.assertEqual(parse_service(records + "Done", PEER), value)
                for records in (bench, bench + studio + bench, studio + studio,
                                studio + bench.replace("bench.", "studio."),
                                studio + bench.replace("bench.", "other.")):
                    with self.assertRaises(ValueError):
                        parse_service(records + "Done", PEER)

    def test_live_identity_and_grant(self):
        text = reply(171567, PEER)
        self.assertEqual(parse_service(text.replace("ttl: 180", "ttl: 30"), PEER), 171567)
        for old, new in (
            ("studio.", "bench."), ("studio.", "studio2."), ("_udp.", "_tcp."),
            ("default.service.arpa.", "local."), ("deleted: false", "deleted: true"),
            ("subtypes: (null)", "subtypes: test"), ("12347", "12346"),
            ("priority: 0", "priority: 1"), ("weight: 0", "weight: 1"),
            ("ttl: 180", "ttl: 29"), ("ttl: 180", "ttl: 181"), ("lease: 180", "lease: 179"),
            ("key-lease: 900", "key-lease: 901"), ("[v=33]", "[v=32]"),
            ("lab-node.", "lab-node2."), ("fd10::1", "fd10::2"), ("fd10::1", "fd10::1%en0"),
            ("[fd10::1]", "[fd10::1, fd10::2]"), ("[fd10::1]", "[]"),
            ("171.567", "171.56"), ("171.567", "0171.567"),
            ("891.567", "891.568"), ("891.567", "891.5670"),
        ):
            with self.subTest(old=old, new=new), self.assertRaises(ValueError):
                parse_service(text.replace(old, new, 1), PEER)
        for ms in (0, 180001):
            with self.assertRaises(ValueError):
                parse_service(reply(ms, PEER), PEER)
        with self.assertRaises(ValueError):
            parse_service(text, IPv6Address("fd10::2"))

    def test_deleted_requires_retained_key(self):
        text = reply("deleted", PEER)
        for remaining in ("0.001", "900.000"):
            self.assertEqual(parse_service(text.replace("719.500", remaining), PEER), "deleted")
        for old, new in (("719.500", "0.000"), ("719.500", "900.001"), ("719.500", "12"),
                         ("deleted: true", "deleted: false"), ("key-lease: 900", "key-lease: 0"),
                         ("Done", "    port: 12347\nDone"), ("Done", "    remaining lease: 0.000\nDone")):
            with self.subTest(old=old, new=new), self.assertRaises(ValueError):
                parse_service(text.replace(old, new), PEER)

    def test_no_echo_or_partial_or_extra_reply(self):
        for value in (153119, "deleted"):
            text = reply(value, PEER)
            lines = text.splitlines()
            for invalid in ("", "Done", "Error 23: NotFound", "ot srp server service\n" + text,
                            text + "\nDone", text + "\nopen-br>", text.replace("Done", "Error"),
                            text + "\n" + reply("deleted", PEER)):
                with self.assertRaises(ValueError):
                    parse_service(invalid, PEER)
            for i in range(len(lines)):
                for replacement in ([], [lines[i]] * 2):
                    with self.subTest(value=value, line=i, count=len(replacement)), self.assertRaises(ValueError):
                        parse_service("\n".join(lines[:i] + replacement + lines[i+1:]), PEER)


if __name__ == "__main__":
    unittest.main()
