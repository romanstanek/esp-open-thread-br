"""Synthetic Nexus SRP lease output. No firmware, subprocess or radio required."""
import unittest

from srp_lease import loss_time, parse


BASE = """lease_s=60 early=1 renewals=10 bytes=3200 remaining_ms=52000
cut_delay_ms=315000
"""
CUT = BASE + """timeouts_before_selection=3
first_tx=22100 zero_out=25000 link_lost=33200
removed=181000 selected=27000 committed=29200 resolved=30800
incomplete_ms=400 first_update=30600
PASS  measured SRP renewal traffic, takeover, UDP delivery and withdrawal
"""
HEALTHY = BASE + """duplicates=1 other=0 selected_first=1
miss=3 remaining=0 timeouts=3 switch=27543 overlap=0 gap=0 original=1 standby=0 registered=1
PASS  transient response loss recovers on the original server
"""


def cut(text):
    return parse(text, 60, True, 315)


def healthy(text):
    return loss_time(text, 3)


class Measurements(unittest.TestCase):
    def test_distinct_outcomes(self):
        self.assertEqual(cut(CUT)["selected"], 27000)
        long_lease = CUT.replace("lease_s=60", "lease_s=180").replace("renewals=10 bytes=3200", "renewals=4 bytes=1280")
        long_lease = long_lease.replace("52000", "112000").replace("315000", "330000")
        self.assertEqual(parse(long_lease, 180, True, 330)["renewals"], 4)
        with self.assertRaises(ValueError):
            parse(long_lease, 60, True, 330)
        self.assertEqual(healthy(HEALTHY), 27543)  # callback, not a 100 ms poll
        two = HEALTHY.replace("duplicates=1", "duplicates=0").replace("miss=3", "miss=2").replace(
            "timeouts=3", "timeouts=2").replace("switch=27543", "switch=0")
        self.assertEqual(loss_time(two, 2), 0)
        with self.assertRaises(ValueError):
            loss_time(two.replace("switch=0", "switch=1"), 2)
        stock = CUT.replace("early=1", "early=0").replace("181000", "27000").replace("33200", "26000")
        self.assertEqual(parse(stock, 60, False, 315)["remaining"], 52000)
        with self.assertRaises(ValueError):
            parse(CUT.replace("early=1", "early=0"), 60, False, 315)

    def test_missing_or_repeated_outcome(self):
        for check, text in ((healthy, HEALTHY), (cut, CUT)):
            for row in text.splitlines(keepends=True):
                for replacement in ("", row + row):
                    with self.subTest(row=row, replacement=replacement), self.assertRaises(ValueError):
                        check(text.replace(row, replacement))

    def test_mixed_outcomes(self):
        for check, text, other in ((healthy, HEALTHY, CUT), (cut, CUT, HEALTHY)):
            with self.assertRaises(ValueError):
                check(other)
            for row in other.splitlines()[2:]:
                with self.subTest(row=row), self.assertRaises(ValueError):
                    check(row + "\n" + text)
            for prefix in ("cut_delay_ms=330000", "lease_s=180 early=1 renewals=3 bytes=960 remaining_ms=90100"):
                with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                    check(prefix + "\n" + text)

    def test_renewal_measurements(self):
        for check, text in ((healthy, HEALTHY), (cut, CUT)):
            for old, new in (("renewals=10", "renewals=0"), ("bytes=3200", "bytes=10"),
                             ("remaining_ms=52000", "remaining_ms=60001"), ("remaining_ms=52000", "remaining_ms=0"),
                             ("renewals=10", "renewals=x"), ("early=1", "early=0"),
                             ("315000", "330000"), ("PASS  ", "not PASS  ")):
                with self.subTest(check=check, new=new), self.assertRaises(ValueError):
                    check(text.replace(old, new))

    def test_healthy_loss(self):
        for old, new in (("duplicates=1", "duplicates=0"), ("other=0", "other=1"),
                         ("selected_first=1", "selected_first=0"), ("remaining=0", "remaining=1"),
                         ("timeouts=3", "timeouts=2"), ("switch=27543", "switch=0"),
                         ("switch=27543", "switch=360001"), ("overlap=0", "overlap=100"),
                         ("gap=0", "gap=100"), ("original=1", "original=0"),
                         ("standby=0", "standby=1"), ("registered=1", "registered=0")):
            with self.subTest(new=new), self.assertRaises(ValueError):
                healthy(HEALTHY.replace(old, new))
        for drops in (0, 1, 4):
            with self.subTest(drops=drops), self.assertRaises(ValueError):
                loss_time(HEALTHY.replace("duplicates=1", "duplicates=0").replace("switch=27543", "switch=0")
                          .replace("miss=3", f"miss={drops}").replace("timeouts=3", f"timeouts={drops}"), drops)

    def test_power_cut(self):
        for old, new in (("selection=3", "selection=2"), ("181000", "30800"),
                         ("22100", "0"), ("22100", "27100"), ("22100", "22101"),
                         ("25000", "181100"), ("25000", "25001"), ("33200", "0"), ("33200", "181100"), ("33200", "33201"),
                         ("27000", "0"), ("27000", "27001"), ("29200", "26900"),
                         ("30600", "29200"), ("30800", "30500"), ("181000", "600100"),
                         ("incomplete_ms=400", "incomplete_ms=30900")):
            with self.subTest(new=new), self.assertRaises(ValueError):
                cut(CUT.replace(old, new))


if __name__ == "__main__":
    unittest.main()
