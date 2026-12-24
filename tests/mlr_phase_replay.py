"""Synthetic periodic MLR standby logs at the five-minute reservation boundary."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from mlr_recovery import check
from mlr_links import deadline_summary


def recovery(registration, joined, delivered):
    return f"""standby primary by 199000 ms
original registration observed by {registration} ms
{joined} ms
{delivered} ms
PASS  sleepy proxy registers with alternate primary and returns after failback
restored router by 7000 ms
restored delivery by 600 ms
PASS  regrant after restoration drops the old queued packet and delivers the fresh packet once
PASS  restored router stays secondary and sleepy delivery uses the survivor
PASS  sleepy proxy recovers after abrupt primary power cut
"""


AUTO = recovery(209500, "standby joined by 209900", "standby delivered by 210500")
EXPIRED = recovery(210500, "explicit rearm by 215500", "rearmed delivered by 216000")
PHASE = (90000, 500, 3000)
SCHEDULE = "phase age=90000 offsets=500,3000 sent=22,22 retry_expiries=4,4\n"
QUALITY = "zero_quality leader_ms=15600 parent_ms=18100\n"
LOSS = "links leader_ms=121000 parent_ms=123400 removed_ms=199000\n"
LINKS = QUALITY + LOSS


class Replay(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.log = Path(temp.name) / "phase.log"

    def replay(self, text, phase=PHASE):
        self.log.write_text(text)
        return check(self.log, "periodic-phase", phase=phase)

    def reject(self, original, changes):
        for old, new in changes:
            altered = original.replace(old, new, 1)
            self.assertNotEqual(original, altered)
            with self.subTest(old=old, new=new), self.assertRaises(SystemExit):
                self.replay(altered)

    def test_schedule(self):
        text = SCHEDULE + LINKS + AUTO
        self.replay(text)
        for stale in ((60000, 500, 3000), (90000, 3000, 500), (90000, 1000, 1000)):
            with self.subTest(stale=stale), self.assertRaises(SystemExit):
                self.replay(text, stale)
        self.reject(text, (
            (SCHEDULE, ""), (SCHEDULE, SCHEDULE * 2),
            (SCHEDULE, "periodic age=90000 sent=22 retry_expiries=4,4\n"),
            ("sent=22,22", "sent=22,21"), ("retry_expiries=4,4", "retry_expiries=3,4"),
        ))

    def test_link_observations(self):
        text = SCHEDULE + LINKS + AUTO
        tied = text.replace("15600", "121000").replace("18100", "123400")
        self.assertTrue(self.replay(tied)["automatic"])
        self.reject(text, (
            (LINKS, ""), (QUALITY, ""), (LOSS, ""), (LINKS, LINKS * 2), (LINKS, LOSS + QUALITY),
            (SCHEDULE + LINKS, LINKS + SCHEDULE),
            ("leader_ms=15600", "leader_ms=0"), ("parent_ms=18100", "parent_ms=0"),
            ("leader_ms=15600", "leader_ms=121100"), ("parent_ms=18100", "parent_ms=123500"),
            ("leader_ms=121000", "leader_ms=199100"), ("parent_ms=123400", "parent_ms=210000"),
            ("leader_ms=15600", "leader_ms=15601"), ("parent_ms=123400", "parent_ms=123401"),
            ("removed_ms=199000", "removed_ms=198900"), ("removed_ms=199000", "removed_ms=199100"),
        ))
        # The extra five seconds before rearming contain no link observations.
        self.reject(SCHEDULE + LINKS + EXPIRED, (("parent_ms=123400", "parent_ms=210600"),))

    def test_first_missed_deadline(self):
        # Promotion and listener observations on the deadline are too late.
        early = EXPIRED.replace("210500", "209900").replace("215500", "215000")
        listener = EXPIRED.replace("210500", "210000").replace("215500", "215000")
        late = (SCHEDULE + LINKS + listener).replace("199000", "210000")
        rows = [self.replay(SCHEDULE + LINKS + case) for case in (AUTO, early, listener)]
        rows.append(self.replay(late))
        self.assertEqual(deadline_summary(rows, 90000), "late_primary=1 late_listener=1 late_join=1")

    def test_automatic(self):
        # Standby must join before expiry at cut + 210 s. Delivery may follow it.
        text = SCHEDULE + LINKS + AUTO
        result = self.replay(text)
        self.assertTrue(result["automatic"])
        self.assertEqual(result["ready"], 209900)
        self.reject(text, (
            ("209900", "210000"), ("209500", "208800"), ("209500", "198900"), ("209900", "209901"),
            ("210500", "209900"), ("210500", "230000"),
            ("standby delivered", "rearmed delivered"),
            ("standby joined", "explicit rearm by 215000 ms\nstandby joined"),
            ("restored router by 7000", "restored router by 200100"),
            ("restored delivery by 600", "restored delivery by 20100"),
            ("PASS  restored router", "FAIL  restored router"),
        ))

    def test_expired(self):
        text = SCHEDULE + LINKS + EXPIRED
        result = self.replay(text)
        self.assertFalse(result["automatic"])
        self.assertEqual(result["ready"], 215500)
        # Rewriting the schedule alone cannot move the same expiry to
        # another age. A 60 s old reservation has 240 s left at cut.
        younger = text.replace("age=90000", "age=60000").replace("sent=22,22", "sent=16,16")
        with self.assertRaises(SystemExit):
            self.replay(younger, (60000, 500, 3000))
        # Both candidate rearm times exceed expiry + 5 s, but neither
        # is exactly five seconds after the later registration.
        self.reject(text, (
            ("215500", "215100"), ("215500", "215600"),
            ("explicit rearm", "standby joined"),
            ("rearmed delivered", "standby delivered"),
            ("explicit rearm", "standby joined by 209900 ms\nexplicit rearm"),
        ))
        # An earlier registration can still miss the next worker tick.
        early = text.replace("210500", "209900").replace("215500", "215000")
        self.assertFalse(self.replay(early)["automatic"])
        self.reject(early, (("215000", "214900"), ("209900", "208900")))


if __name__ == "__main__":
    unittest.main()
