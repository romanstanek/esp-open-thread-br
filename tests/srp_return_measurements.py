"""Synthetic timing evidence for both SRP power-return scenarios. No Nexus process."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from runpy import run_path
import unittest

runner = run_path(str(Path(__file__).with_name("srp_handoff.py")))
parse = runner["return_measurements"]
compare = runner["compare_return"]
NOW, LATE = "aged-return", "aged-return-late"
CUT = "cut_delay_ms=315000"
TIMES = dict(power=5000, router=8500, ready=19000, opt_in=19000, advertised=21000,
             removed=12000, committed=18000, fresh=20000, warm=0, gap=0, updated=1000)


def row(owner="B", **changes):
    times = {**TIMES, **changes}
    return "return_ms " + " ".join(f"{key}={value}" for key, value in times.items()) + f" owner={owner}"


class ReturnMeasurements(unittest.TestCase):
    def test_fault_stages_are_paired_before_subtraction(self):
        def sample(selection, registration, browse):
            return dict(selected=selection, registration_after_selection=registration, cold_browse=browse,
                        resolved=selection + registration + browse)

        cuts = [sample(1000, 200, 100), sample(1500, 100, 200), sample(1200, 400, 200)]
        planned = [sample(100, 300, 200), sample(100, 100, 100), sample(100, 200, 100)]
        report = StringIO()
        with redirect_stdout(report):
            runner["compare_cut"](cuts, planned)
        self.assertIn("registration_after_selection min=-100 median=0 max=200 ms positive=1/3", report.getvalue())
        self.assertIn("resolved min=700 median=1400 max=1500 ms positive=3/3", report.getvalue())
        for incomplete in ([], cuts[:2], [*cuts[:2], dict(cuts[2], resolved=1801)]):
            with self.assertRaises(SystemExit):
                runner["compare_cut"](incomplete, planned)

    def test_pair_by_seed_before_summarizing(self):
        controls = [dict(removed=180000, committed=183000), dict(removed=170000, committed=180000)]
        now = [TIMES, dict(TIMES, committed=19000, fresh=22000)]
        later = [now[1], now[0]]
        report = StringIO()
        with redirect_stdout(report):
            compare(controls, now, later)
        self.assertIn("outage minus immediate committed min=161000 median=163000.0 max=165000", report.getvalue())
        self.assertIn("delayed minus immediate fresh min=-2000 median=0.0 max=2000 ms unchanged=0/2",
                      report.getvalue())
        for subset in [[], later[:1]]:
            with self.assertRaises(SystemExit):
                compare(controls, now, subset)

    def test_ownership_and_warm_gap_are_measurements(self):
        # B may commit before the rebooted A advertises. A may commit
        # in the same 100 ms sample in which its advertisement appears.
        for mode, owner, changes in (
                (NOW, "B", {}),
                (NOW, "A", dict(committed=21000, fresh=23000, warm=23000, gap=2000)),
                (LATE, "B", dict(opt_in=199000, advertised=201000)),
                (LATE, "A", dict(opt_in=199000, advertised=201000, committed=203000,
                                 fresh=205000, warm=205000, gap=42000, updated=60000))):
            with self.subTest(mode=mode, owner=owner):
                self.assertEqual(parse([CUT, row(owner, **changes)], mode, "fixture"),
                                 (owner, {**TIMES, **changes}))

    def test_impossible_clocks_and_owner(self):
        for change in (dict(power=5100), dict(router=5000), dict(ready=8400),
                       dict(opt_in=19100), dict(advertised=18900), dict(removed=5000),
                       dict(fresh=5000), dict(committed=5000), dict(owner="A", committed=20900),
                       dict(owner="C"), dict(warm=10000), dict(gap=100),
                       dict(warm=10000, gap=5100), dict(fresh=20001), dict(removed=600100),
                       dict(updated=0), dict(updated=60100)):
            with self.subTest(change=change), self.assertRaises(SystemExit):
                parse([CUT, row(**change)], NOW, "fixture")

    def test_delay_must_match_mode(self):
        for mode, opt_in in ((NOW, 199000), (LATE, 19000), (LATE, 198900), (LATE, 199100)):
            with self.subTest(mode=mode, opt_in=opt_in), self.assertRaises(SystemExit):
                parse([CUT, row(opt_in=opt_in, advertised=201000)], mode, "fixture")

    def test_incomplete_or_ambiguous_evidence(self):
        valid = row()
        for lines in ([CUT], [valid], [CUT, CUT, valid], [CUT, valid, valid],
                      ["cut_delay_ms=315100", valid], [CUT, valid, row(owner="A")],
                      [CUT, valid.partition(" owner=")[0]], [CUT, valid + " owner=A"],
                      [CUT, valid.replace(" removed=12000", "")], [CUT, valid.replace("gap=0", "gap=-1")]):
            with self.subTest(lines=lines), self.assertRaises(SystemExit):
                parse(lines, NOW, "fixture")


if __name__ == "__main__":
    unittest.main()
