"""Synthetic checks for a fourth Thread router joining at withdrawal."""
import unittest
from unittest.mock import Mock

from withdraw_four import unrelated
from withdraw_payload import check
from withdraw_payload_test import mixed, replay


ORDER = "large-first"
JOIN = "four_join ms=150000"
ROUTER = "four_router ms=150300 loc=4096"
HOP = "four_hop ms=150400 loc=4096"
END = "four_end loc=4096 partition=1 dataset=1"
MARKERS = (JOIN, ROUTER, HOP, END)
FRAME = "withdraw_frame id=151 bytes=1232"


def fixture(mode):
    # Let the stock fixture add its precise timestamps and validate the
    # unmodified three-router stream before adding the optional evidence.
    control = replay(mixed(ORDER, "stop-now"), size=ORDER)[0] if mode != "stop-now" else None
    capture = Mock(side_effect=lambda text: text)
    replay(mixed(ORDER, mode), size=ORDER, mode=mode, control=control, change=capture)
    text, = capture.call_args.args
    return text.replace(FRAME, "\n".join((FRAME, JOIN, ROUTER, HOP))) + "\n" + END


def run(text, mode="stop-now", control=None, *, four=True):
    log = Mock()
    log.read_text.return_value = text
    return check(log, ORDER, mode, control, four=four)


class FourthRouter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.baseline = fixture("stop-now")
        cls.adaptive = fixture("stop-adaptive").replace("link=1 hop=3072", "link=0 hop=4096", 1)

    def test_unrelated_release_requires_only_the_newcomer(self):
        poll = dict(ms="150500", prior="1025", cache="-1", before="2", now="12")
        arm = Mock(growth={151: [poll]}, trace=(None, {"four": [(150400, 4096)]}), retries={151: 286})
        self.assertTrue(unrelated(arm, 151))
        for change in (dict(now="1a"), dict(now="2"), dict(before="12"), dict(ms="150750"),
                       dict(prior="1024"), dict(prior="-1"), dict(cache="-2"), dict(cache="1025")):
            arm.growth[151] = [dict(poll, **change)]
            self.assertFalse(unrelated(arm, 151))
        arm.growth[151] = [poll]
        arm.retries.clear()
        self.assertFalse(unrelated(arm, 151))

    def test_retry_via_new_router(self):
        control, counts, _ = run(self.baseline)
        self.assertEqual(counts["first_missing"], 2)
        self.assertIn("retry_route id=286 peer=3072 survivor=1024 link=0 hop=4096", self.adaptive)
        _, counts, times = run(self.adaptive, "stop-adaptive", control)
        self.assertEqual(times, [520, 920])
        self.assertEqual(counts["rescued"], 2)

    def test_optional_only_as_complete_set(self):
        for marker in MARKERS:
            with self.subTest(marker=marker):
                with self.assertRaises(RuntimeError):
                    run(self.baseline.replace(marker, ""))
                with self.assertRaises(RuntimeError):
                    run(self.baseline.replace(marker, marker + "\n" + marker))
                stock = "\n".join(row for row in self.baseline.splitlines()
                                  if row == marker or row not in MARKERS)
                with self.assertRaises(RuntimeError):
                    run(stock, four=False)

    def test_invalid_join_or_identity(self):
        for old, new in ((JOIN, "four_join ms=150001"),
                         (FRAME + "\n" + JOIN, JOIN + "\n" + FRAME),
                         (ROUTER, ROUTER.replace("150300", "149999")),
                         (HOP, HOP.replace("150400", "150299")),
                         (HOP, HOP.replace("150400", "285001")),
                         (HOP, HOP.replace("4096", "5120")),
                         (END, END.replace("4096", "5120")),
                         ("partition=1 dataset=1", "partition=0 dataset=1"),
                         ("partition=1 dataset=1", "partition=1 dataset=0")):
            with self.subTest(change=new), self.assertRaises(RuntimeError):
                run(self.baseline.replace(old, new))
        for loc in (1024, 3072, 4097, 0xfc00):
            with self.subTest(locator=loc), self.assertRaises(RuntimeError):
                run(self.baseline.replace("loc=4096", f"loc={loc}"))

    def test_next_hop_requires_reachability(self):
        for old, new in (("hop=4096", "hop=5120"), (HOP, HOP.replace("150400", "150501"))):
            control = run(self.baseline.replace(old, new))[0]
            with self.subTest(change=new), self.assertRaises(RuntimeError):
                run(self.adaptive.replace(old, new), "stop-adaptive", control)

    def test_matched_history_before_first_retry(self):
        stock = "\n".join(row for row in self.baseline.splitlines() if row not in MARKERS)
        with self.assertRaises(RuntimeError):
            run(self.adaptive, "stop-adaptive", run(stock, four=False)[0])
        for old, new in (("loc=4096", "loc=5120"), (ROUTER, ROUTER.replace("150300", "150301")),
                         (HOP, HOP.replace("150400", "150401"))):
            control = run(self.baseline.replace(old, new))[0]
            with self.subTest(change=new), self.assertRaises(RuntimeError):
                run(self.adaptive, "stop-adaptive", control)


if __name__ == "__main__":
    unittest.main()
