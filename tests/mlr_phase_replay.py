"""Synthetic periodic MLR standby logs at the five-minute reservation boundary."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from mlr_recovery import check
from mlr_phase import paired_summary
from mlr_links import deadline_summary


def recovery(registration, joined, delivered, *, primary=199000):
    return f"""standby primary by {primary} ms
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


def release(zero, via=108500, age=90450):
    return f"release via_until_ms={via} finite_until_ms={zero} age_ms={age} resets=2\n"


class Replay(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.log = Path(temp.name) / "phase.log"

    def replay(self, text, phase=PHASE, *, cadence=None, adaptive=False):
        self.log.write_text(text)
        if cadence is not None:
            return check(self.log, "cadence", cadence=cadence)
        return check(self.log, "adaptive-phase" if adaptive else "periodic-phase", phase=phase)

    def reject(self, original, changes, *, cadence=None, adaptive=False):
        for old, new in changes:
            altered = original.replace(old, new, 1)
            self.assertNotEqual(original, altered)
            with self.subTest(old=old, new=new), self.assertRaises(SystemExit):
                self.replay(altered, cadence=cadence, adaptive=adaptive)

    def test_adaptive_phase(self):
        # Healthy traffic still uses 5 s. Each sender's four misses start
        # at its own first scheduled send after the cut, 1 s apart.
        header = ("adaptive age=90000 offsets=500,3000 sent=22,22 "
                  "first_ms=90500,93000 last_ms=93500,96000 retry_expiries=4,4\n")
        quality = "zero_quality leader_ms=3600 parent_ms=6100\n"
        text = header + quality + LOSS + AUTO
        self.assertTrue(self.replay(text, adaptive=True)["automatic"])
        expired = header + quality + LOSS + EXPIRED
        self.assertFalse(self.replay(expired, adaptive=True)["automatic"])
        self.reject(text, (
            (header, ""), (header, header * 2), (header, SCHEDULE + header),
            (header, SCHEDULE), (header, header + release(3600)),
            ("offsets=500,3000", "offsets=3000,500"),
            ("sent=22,22", "sent=94,94"), ("sent=22,22", "sent=22,21"),
            ("90500,93000", "93000,90500"), ("90500,93000", "90500,93100"),
            ("93500,96000", "105500,108000"), ("93500,96000", "93500,95000"),
            ("retry_expiries=4,4", "retry_expiries=3,4"),
            ("209900", "210000"), (LOSS, ""), ("restored delivery by 600", "restored delivery by 0"),
        ), adaptive=True)
        self.reject(expired, (("215500", "215600"),), adaptive=True)
        self.reject(SCHEDULE + LINKS + AUTO, ((SCHEDULE, header + SCHEDULE),))
        for phase, schedule, zeros in (
                ((60000, 3000, 500), "adaptive age=60000 offsets=3000,500 sent=16,16 "
                 "first_ms=63000,60500 last_ms=66000,63500", (6100, 3600)),
                ((30000, 4500, 4500), "adaptive age=30000 offsets=4500,4500 sent=10,10 "
                 "first_ms=34500,34500 last_ms=37500,37500", (7600, 7600))):
            prefix = (schedule + " retry_expiries=4,4\n"
                      + f"zero_quality leader_ms={zeros[0]} parent_ms={zeros[1]}\n" + LOSS)
            with self.subTest(phase=phase):
                self.assertTrue(self.replay(prefix + AUTO, phase, adaptive=True)["automatic"])
                with self.assertRaises(SystemExit):
                    self.replay(text, phase, adaptive=True)
                # The same rearm would be premature for younger grants.
                with self.assertRaises(SystemExit):
                    self.replay(prefix + EXPIRED, phase, adaptive=True)

    def test_join_vs_delivery_deadline(self):
        early = dict(automatic=True, delivery=209900)
        tied = dict(automatic=True, delivery=210000)
        late = dict(automatic=False, delivery=216000)
        summary = paired_summary(90000, [early, tied, late], [late, early, early])
        self.assertEqual(summary, dict(fixed=2, adaptive=2, to_auto=1, to_rearm=1,
                                      fixed_before_expiry=1, adaptive_before_expiry=2,
                                      faster=2, slower=1, delivery_delta_ms="-6100/-100/6100"))
        with self.assertRaises(ValueError):
            paired_summary(90000, [early], [late, early])

    def test_cadence(self):
        # The period determines pre-cut traffic. Retry spacing determines
        # when the fourth unanswered probe is sent after the 90 s cut.
        for period, retry, sent, last in ((5000, 5000, 22, 105500),
                                          (5000, 1000, 22, 93500),
                                          (1000, 1000, 94, 93500)):
            cadence = period, retry
            header = (f"cadence period={period} retry={retry} sent={sent},{sent} "
                      f"first_ms=90500,90500 last_ms={last},{last} retry_expiries=4,4\n")
            zero = last - 90000 + 100
            route = release(zero)
            quality = f"zero_quality leader_ms={zero} parent_ms={zero}\n"
            prefix = header + route + quality + LOSS
            with self.subTest(cadence=cadence):
                result = self.replay(prefix + AUTO, cadence=cadence)
                self.assertTrue(result["automatic"])
                self.assertEqual((result["finite_until"], result["via_until"], result["age_ms"],
                                  result["after_via"]), (zero, 108500, 90450, 90500))
                self.assertFalse(self.replay(prefix + EXPIRED, cadence=cadence)["automatic"])
                self.reject(prefix + AUTO, (
                    (header, ""), (header, header * 2), (header, SCHEDULE + header),
                    (f"sent={sent},{sent}", f"sent={sent},{sent-1}"),
                    ("first_ms=90500,90500", "first_ms=90000,90500"),
                    (f"last_ms={last},{last}", f"last_ms={last},{last+retry}"),
                    ("retry_expiries=4,4", "retry_expiries=3,4"),
                    (route, ""), (route, route * 2), (route + quality, quality + route),
                    (route, release(zero + 100)), (route, release(zero - 100)),
                    (route, release(zero, 108501)), (route, release(zero, 109100, 89900)),
                    (route, release(zero, 107900, 91100)),
                    (route, release(zero, age=90400)), (route, release(zero, age=90501)),
                    ("resets=2", "resets=1"), ("resets=2", "resets=3"),
                    (LOSS, ""), ("209900", "210000"),
                ), cadence=cadence)
                # Removal follows the last via sample by 90–91 seconds.
                # Its age reading precedes removal by up to one poll minus 1 ms.
                for via, age in ((109000, 90000), (108000, 90901)):
                    self.replay(prefix.replace(route, release(zero, via, age)) + AUTO, cadence=cadence)
                # Keep the release interval valid while removing the
                # required period with a next hop but no finite path.
                removed = zero + 90500
                tied = (header + release(zero, zero) + quality
                        + f"links leader_ms={removed} parent_ms={removed} removed_ms={removed}\n"
                        + recovery(209500, "standby joined by 209900", "standby delivered by 210500",
                                   primary=removed))
                with self.assertRaises(SystemExit):
                    self.replay(tied, cadence=cadence)
                self.reject(prefix + EXPIRED, (("215500", "215400"),), cadence=cadence)
                stale = (5000, 1000) if cadence != (5000, 1000) else (5000, 5000)
                with self.assertRaises(SystemExit):
                    self.replay(prefix + AUTO, cadence=stale)
                if cadence == (5000, 1000):
                    # An internally consistent but unsupported 2 s retry schedule.
                    other = prefix.replace("retry=1000", "retry=2000").replace("93500", "96500")
                    with self.assertRaises(SystemExit):
                        self.replay(other + AUTO, cadence=(5000, 2000))

    def test_observation_bounds(self):
        header = ("cadence period=5000 retry=5000 sent=22,22 first_ms=90500,90500 "
                  "last_ms=105500,105500 retry_expiries=4,4\n")
        # The phase-only fixture can reach the observation boundary at 25 s.
        # Cadence additionally requires a full router ID release interval.
        early = (SCHEDULE + QUALITY + "links leader_ms=21000 parent_ms=22000 removed_ms=23000\n"
                 + recovery(24500, "standby joined by 25000", "standby delivered by 25600", primary=23000))
        self.assertTrue(self.replay(early)["automatic"])
        self.reject(early, (("25000", "24900"),))
        with self.assertRaises(SystemExit):
            self.replay(early.replace(SCHEDULE, header + release(15600)), cadence=(5000, 5000))
        for schedule, cadence in ((SCHEDULE, None), (header + release(15600), (5000, 5000))):
            # The last observation is at 419.9 s. The rearm delay follows it.
            late = schedule + LINKS + recovery(419900, "explicit rearm by 424900", "rearmed delivered by 425500")
            self.assertFalse(self.replay(late, cadence=cadence)["automatic"])
            invalid = late.replace("419900", "420000").replace("424900", "425000")
            with self.subTest(cadence=cadence), self.assertRaises(SystemExit):
                self.replay(invalid, cadence=cadence)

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
