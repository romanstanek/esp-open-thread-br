"""Replay paired Nexus SRP grants with deliberately inconsistent evidence."""

import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

from srp_grant_age import CACHE, TIMING, compare, fields, parse


def simulate(mode):
    return subprocess.check_output(
        [BUILD / "openbr-srp-handoff", f"--wired-{mode}"],
        env=dict(os.environ, OT_NEXUS_SEED="1"), stderr=subprocess.STDOUT,
        text=True, timeout=30)


def replace_row(log, prefix, replacement):
    row, = (line for line in log.splitlines() if line.startswith(prefix))
    return log.replace(row, replacement)


def boundary(log, request, reply, forwarded, received):
    # Hold recovery fixed and move the two policy decisions independently.
    log = replace_row(log, "removed=", "removed=140000 selected=140000 committed=149000 resolved=149900")
    log = replace_row(log, "incomplete_ms=", "incomplete_ms=0 first_update=149900")
    log = replace_row(log, "wired token=2 ",
                      f"wired token=2 via=2 attempts=1 forwarded={forwarded} delivered={forwarded} "
                      f"returned={forwarded} received={received} reply_via={2 * forwarded}")
    return replace_row(log, "wired_age ", f"wired_age request_ms={request} return_ms={reply}")


class GrantControls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.aged = simulate("aged")
        cls.fresh = simulate("fresh")
        compare(parse(cls.aged, "aged"), parse(cls.fresh, "fresh"))

    def test_wired_boundary(self):
        lines = simulate("boundary").splitlines()
        rows = [line for line in lines if not re.match(r"^\d\d:\d\d:\d\d\.\d+ ", line)]
        self.assertEqual(len(rows), 9)
        self.assertEqual(rows[-1], lines[-1])
        self.assertEqual(rows[-1], "PASS  same-router reply expiry and rearm")
        self.assertRegex(rows[0], r"^wired token=1 via=1 attempts=1 forwarded=1 delivered=1 "
                                  r"returned=1 received=1 reply_via=[12]$")
        removed, selected, committed, resolved = fields(TIMING, rows[1])
        incomplete, updated = fields(CACHE, rows[7])
        self.assertTrue(0 < removed == selected <= committed < updated <= resolved <= 600000)
        self.assertLess(incomplete, resolved)
        for token, row, received in ((2, 2, 1), (3, 3, 0), (4, 5, 1)):
            self.assertEqual(rows[row], f"wired token={token} via=2 attempts=1 forwarded=1 "
                                       f"delivered=1 returned=1 received={received} reply_via=2")
        for row, request in ((4, 299999), (6, 0)):
            match = re.fullmatch(rf"wired_boundary request_ms={request} return_ms=(\d+) floor_ms=1",
                                 rows[row])
            self.assertIsNotNone(match, rows[row])
            self.assertTrue(request + 1 <= int(match[1]) <= request + 3000)

    def test_expiry(self):
        for request, reply, forwarded, received in (
                (299998, 299999, 1, 1), (299999, 300000, 1, 0), (300000, -1, 0, 0)):
            with self.subTest(request=request):
                aged = parse(boundary(self.aged, request, reply, forwarded, received), "aged")
                fresh = parse(boundary(self.fresh, request - 150000,
                                       reply - 150000 if forwarded else 150001, 1, 1), "fresh")
                compare(aged, fresh)

        for case in ((299998, 299999, 1, 0), (299999, 300000, 1, 1),
                     (299999, -1, 0, 0), (300000, 300001, 1, 0),
                     (300000, 300001, 0, 0), (299999, 299998, 1, 1),
                     (299899, 299999, 1, 1), (299999, 302901, 1, 0)):
            with self.subTest(case=case), self.assertRaises(ValueError):
                parse(boundary(self.aged, *case), "aged")

    def test_pair(self):
        aged = parse(boundary(self.aged, 299997, 299999, 1, 1), "aged")
        control = boundary(self.fresh, 149997, 149999, 1, 1)
        compare(aged, parse(control, "fresh"))
        # Either baseline egress is valid on its own, but the pair must agree.
        baseline = next(line for line in control.splitlines() if line.startswith("wired token=1 "))
        alternate = baseline[:-1] + ("2" if baseline.endswith("1") else "1")
        unmatched = parse(control.replace(baseline, alternate), "fresh")
        with self.assertRaises(ValueError):
            compare(aged, unmatched)
        for old, new in (("request_ms=149997", "request_ms=149998"),
                         ("return_ms=149999", "return_ms=149998"),
                         ("committed=149000", "committed=149100"),
                         ("first_update=149900", "first_update=149800")):
            with self.subTest(field=old):
                other = parse(control.replace(old, new), "fresh")
                with self.assertRaises(ValueError):
                    compare(aged, other)

    def test_wrong_path_or_cut(self):
        for old, new in (("token=1 via=1", "token=1 via=2"),
                         ("age_ms=150000", "age_ms=150001"),
                         ("refreshed=1", "refreshed=0"),
                         ("token=2 via=2", "token=2 via=1"),
                         ("token=3 via=2", "token=3 via=1"),
                         ("token=3 via=2", "token=2 via=2"),
                         ("reply_via=2", "reply_via=1")):
            with self.subTest(field=old):
                changed = self.fresh.replace(old, new)
                self.assertNotEqual(changed, self.fresh)
                with self.assertRaises(ValueError):
                    parse(changed, "fresh")


if __name__ == "__main__":
    BUILD = Path(sys.argv.pop(1))
    unittest.main()
