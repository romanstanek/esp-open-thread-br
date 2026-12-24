"""Synthetic Ethernet advertisements around B's second power cut."""
import unittest

from renumber_cut_nexus import OLD, NEW, ROUTERS, SECOND
from renumber_restore_packets import A, B, packet
from renumber_second_routes import verify_routes
from route_expiry_packets import ra_frame, rio_option, sllao_option

START = 500 * SECOND


def trace(automatic):
    winner = NEW if automatic else OLD
    frames = [packet(480, A, winner), packet(485, B, winner), packet(490, B, winner)]
    if automatic:
        frames.append(packet(505, A, NEW))
    frames.append(packet(550, A, OLD))
    if automatic:
        frames.extend([packet(550, A, NEW, 300, 3), packet(650, A, NEW, 200, 3),
                       packet(850, A, NEW, 0, 3)])
    frames.append(packet(2300, A, OLD))
    return frames


def replay(frames, automatic):
    return verify_routes(frames, START, OLD, NEW, automatic)


class SecondRoutes(unittest.TestCase):
    def reject(self, frames, automatic):
        with self.assertRaises((AssertionError, ValueError)):
            replay(frames, automatic)

    def test_deadline_from_final_b_advertisement(self):
        for automatic in (False, True):
            frames = trace(automatic)
            with self.subTest(automatic=automatic):
                self.assertEqual(replay(frames, automatic), dict(
                    deadline=2290 * SECOND, old=550 * SECOND, last=2300 * SECOND,
                    low=550 * SECOND if automatic else None, zero=850 * SECOND if automatic else None))
                for stamp in (2289, 2290, 2600, 2601):
                    with self.subTest(last=stamp):
                        self.reject(frames[:-1] + [packet(stamp, A, OLD)], automatic)
                self.reject(frames[:-1], automatic)

    def test_both_winner_routes_needed_before_cut(self):
        for automatic in (False, True):
            frames = trace(automatic)
            winner = NEW if automatic else OLD
            for missing in (frames[1:], frames[:1] + frames[3:]):
                with self.subTest(automatic=automatic, missing=missing):
                    self.reject(missing, automatic)
            for router in (A, B):
                with self.subTest(automatic=automatic, router=router):
                    retained = [f for f in frames if f[0] >= START or f[1][6:12] != router]
                    self.reject([packet(100, router, winner, 400), *retained], automatic)
                    withdrawn = packet(499, router, winner, 0, 3)
                    self.reject(frames[:3] + [withdrawn] + frames[3:], automatic)

    def test_old_continuity_through_final_reply(self):
        for automatic in (False, True):
            frames = trace(automatic)
            with self.subTest(automatic=automatic):
                # A renewal must precede expiry. A still-live B route does
                # not cover a gap in A's advertisements.
                i = frames.index(packet(550, A, OLD))
                for life in (301, 1750):
                    self.reject(frames[:i] + [packet(550, A, OLD, life)] + frames[i+1:], automatic)
                # The final reply must arrive strictly before 2620 s.
                for life in (301, 310, 319):
                    self.reject(frames[:-1] + [packet(2300, A, OLD, life)], automatic)
                valid = frames[:-1] + [packet(2300, A, OLD, 320)]
                self.assertEqual(replay(valid, automatic), replay(frames, automatic))
                # A more recent, shorter lifetime supersedes the prior one.
                self.reject(frames + [packet(2301, A, OLD, 301)], automatic)
                # A genuine refresh during the probes can extend a live route.
                renewed = frames[:-1] + [packet(2300, A, OLD, 310), packet(2605, A, OLD)]
                self.assertEqual(replay(renewed, automatic), replay(frames, automatic))

    def test_high_continuity_starts_before_cut(self):
        frames = trace(False)
        self.reject([packet(100, A, OLD, 450), *frames[1:]], False)
        self.assertEqual(replay([packet(100, A, OLD, 451), *frames[1:]], False), replay(frames, False))

    def test_silent_b_and_valid_a(self):
        for automatic in (False, True):
            frames = trace(automatic)
            duplicate = ra_frame(ROUTERS[0], [sllao_option(A), rio_option(OLD, 1800),
                                              rio_option(OLD, 1800)], src_mac=A)
            wrong = ra_frame(ROUTERS[1], [sllao_option(A), rio_option(OLD, 1800)], src_mac=A)
            for extra in (packet(500, B, OLD), packet(501, B, NEW), packet(2350, B, OLD),
                          (710 * SECOND, wrong), (710 * SECOND, duplicate),
                          packet(710, A, OLD, 0, 3), packet(710, A, OLD, 300, 3),
                          packet(710, A, OLD, 0xffffffff)):
                with self.subTest(automatic=automatic, extra=extra):
                    self.reject(sorted([*frames, extra], key=lambda f: f[0]), automatic)

    def test_high_never_advertises_new_after_cut(self):
        frames = trace(False)
        for lifetime in (0, 300, 1800):
            with self.subTest(lifetime=lifetime):
                self.reject(frames[:-1] + [packet(650, A, NEW, lifetime, 3), frames[-1]], False)

    def test_automatic_new_countdown(self):
        frames = trace(True)
        low, refresh, zero = frames[5:8]

        def countdown(*events):
            return frames[:5] + list(events) + frames[8:]

        combined = ra_frame(ROUTERS[0], [sllao_option(A), rio_option(OLD, 1800),
                                         rio_option(NEW, 300, prf=3)], src_mac=A)
        self.assertEqual(replay(frames[:4] + [(low[0], combined)] + frames[6:], True), replay(frames, True))
        # A whole-second lifetime can round down by less than a second.
        rounded = (refresh[0] - SECOND // 2, refresh[1])
        self.assertEqual(replay(countdown(low, rounded, zero), True), replay(frames, True))
        for events in ((), (low,), (zero,), (low, packet(650, A, NEW, 200), zero),
                       (low, packet(650, A, NEW, 199, 3), zero),
                       (low, packet(650, A, NEW, 201, 3), zero),
                       (low, packet(650, A, NEW), zero),
                       (low, packet(848, A, NEW, 0, 3)), (low, packet(861, A, NEW, 0, 3)),
                       (low, zero, packet(900, A, NEW, 1, 3)), (low, zero, packet(900, A, NEW))):
            with self.subTest(events=events):
                self.reject(countdown(*events), True)


if __name__ == "__main__":
    unittest.main()
