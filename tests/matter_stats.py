"""Offline automatic-routing lab stats replies with Matter service counters."""
from ipaddress import IPv6Network
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from matter_stats import parse_stats


def stats(grants=0, remaining_ms=0, peers=0, requests=0, replies=0, errors=0, unreachable=0):
    """Return the echo-free infra_status() and lab_stats() console lines."""
    return f"""withdrawal_ra=none cleanup=none
routes ready ethernet=fd00:1::/64 thread=fd00:2::/64
Route update failures=0
ND sent=0 received=0 dropped=0
RA rio64_positive=0 rio64_zero=0 rejected=0 failed=0
lab enabled=1 requests=0 replies=0 denied=0
manual_reverse_echo=0 reverse_requests=0 reverse_replies=0
auto_reverse_echo=0
manual_service=off service_requests={requests} service_replies={replies} service_errors={errors} service_unreachable={unreachable}
auto_matter={int(remaining_ms > 0)}
matter_grants={grants} matter_remaining_ms={remaining_ms} matter_peers={peers}
manual_service_reports=0
election promotions=0 enqueued=0 reinjected=0 expired=0 cancelled=0 full=0 no_memory=0 max_wait_ms=0"""


class MatterStats(unittest.TestCase):
    def test_grants_and_service_counters(self):
        for grants, remaining, peers in ((0, 0, 0), (3, 0, 0), (1, 1, 1), (0xffffffff, 300000, 2)):
            values = dict(grants=grants, remaining_ms=remaining, peers=peers,
                          requests=0xffffffff, replies=19, errors=3, unreachable=2)
            for sep in ("\n", "\r\n"):
                text = stats(**values).replace("\n", sep)
                for end in ("", sep):
                    with self.subTest(values=values, sep=sep, end=end):
                        result = parse_stats(text + end)
                        self.assertEqual(result, dict(values, ethernet=IPv6Network("fd00:1::/64"),
                                                      thread=IPv6Network("fd00:2::/64")))
                        self.assertTrue(all(type(result[key]) is int for key in values))

    def test_grant_consistency(self):
        for fields in ((0, 1, 1), (1, 300001, 2), (1, 0, 1), (2, 1000, 0), (2, 1000, 3)):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                parse_stats(stats(*fields))
        for reply in (stats().replace("auto_matter=0", "auto_matter=1"),
                      stats(1, 500, 2).replace("auto_matter=1", "auto_matter=0")):
            with self.assertRaises(ValueError):
                parse_stats(reply)

    def test_automatic_service_only(self):
        for old, new in (
            ("lab enabled=1", "lab enabled=0"),
            ("manual_reverse_echo=0", "manual_reverse_echo=1"),
            ("auto_reverse_echo=0", "auto_reverse_echo=1"),
            ("manual_service=off", "manual_service=udp/5540"),
            ("manual_service_reports=0", "manual_service_reports=1"),
            ("routes ready ethernet=fd00:1::/64 thread=fd00:2::/64", "automatic routes inactive"),
            ("fd00:1::/64", "fd00:1::1/64"), ("fd00:2::/64", "fd00:1::/64"),
            ("fd00:2::/64", "fd00:2::/48"), ("fd00:2::/64", "fe80::/64"),
            ("withdrawal_ra=none cleanup=none", "withdrawal_ra=sent cleanup=ok"),
            ("ND sent=", "Experimental RA reachable_time_ms=5000 when unspecified\nND sent="),
        ):
            with self.subTest(new=new), self.assertRaises(ValueError):
                parse_stats(stats().replace(old, new))

    def test_unsigned_counters(self):
        for key in ("matter_grants", "service_requests", "service_replies", "service_errors",
                    "service_unreachable", "reverse_requests", "rio64_zero", "max_wait_ms"):
            for malformed in ("-1", "+1", "00", "1.0", "１", "4294967296"):
                with self.subTest(key=key, malformed=malformed), self.assertRaises(ValueError):
                    parse_stats(stats().replace(key + "=0", key + "=" + malformed))

    def test_complete_single_reply(self):
        text = stats(1, 172345, 2, 11, 17)
        for invalid in ("", "lab stats\n" + text, text + "\nDone", text + "\nopen-br>",
                        text + "\n" + text, text.replace("service_errors=0", "service_errors=0 service_errors=0")):
            with self.assertRaises(ValueError):
                parse_stats(invalid)
        rows = text.splitlines()
        for i in range(len(rows)):
            for replacement in ([], [rows[i], rows[i]]):
                with self.subTest(row=i, count=len(replacement)), self.assertRaises(ValueError):
                    parse_stats("\n".join(rows[:i] + replacement + rows[i+1:]))


if __name__ == "__main__":
    unittest.main()
