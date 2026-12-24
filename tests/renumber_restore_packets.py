"""Negative controls for simulated power-return advertisement replay."""
import unittest

from renumber_cut_nexus import OLD, NEW, SECOND, ROUTERS
from renumber_overlap import overlap
from renumber_restore import A, B, after_return, first_old_rio
from route_expiry_packets import ra_frame, rio_option, sllao_option


def packet(t, mac, prefix, lifetime=1800, preference=0):
    options = [sllao_option(mac), rio_option(prefix, lifetime, prf=preference)]
    return t * SECOND, ra_frame(ROUTERS[int(mac == B)], options, src_mac=mac)


class ReturnReplay(unittest.TestCase):
    def test_first_old_after_second_cut(self):
        prior = [packet(1, B, OLD), packet(2, A, OLD), packet(5, A, NEW)]
        cut = 4 * SECOND
        restored = [packet(7, A, OLD), packet(12, A, OLD)]
        self.assertEqual(first_old_rio(prior + restored, cut, OLD[17]), 3000)
        for bad in ([], [packet(6, B, OLD)], [packet(6, A, OLD, 300, 3)] + restored,
                    [packet(6, A, OLD, 0)], [packet(6, A, OLD, 0xffffffff)]):
            with self.assertRaises(AssertionError):
                first_old_rio(prior + bad, cut, OLD[17])

    def test_overlap(self):
        baseline = [packet(1, A, OLD), packet(2, B, OLD), packet(10, B, NEW), packet(10, B, OLD, 300, 3)]
        for high in (False, True):
            def replay(frames):
                return overlap(frames, OLD, NEW, 3 * SECOND, 20 * SECOND, 30 * SECOND, high)

            winner, loser = (OLD, NEW) if high else (NEW, OLD)
            low = 31 if high else 10
            returned = [packet(31, B, winner)]
            if high:
                returned.append(packet(31, B, NEW, 300, 3))
            returned.extend([packet(32, A, winner), packet(60, B, loser, 300 + low - 60, 3),
                             packet(low + 300, B, loser, 0, 3)])
            frames = baseline + returned
            with self.subTest(high=high):
                self.assertEqual(replay(frames), ({B: 31 * SECOND, A: 32 * SECOND},
                                                  low * SECOND, (low + 300) * SECOND, (low + 300) * SECOND))
                # A later advertisement truncates the fractional lifetime.
                rounded = frames[:-2] + [(frames[-2][0] - SECOND // 2, frames[-2][1]), frames[-1]]
                self.assertEqual(replay(rounded)[3], (low + 300) * SECOND - SECOND // 2)
            for i, missing in enumerate(("A OLD", "B OLD", "B NEW", "B deprecated OLD")):
                with self.subTest(high=high, missing=missing), self.assertRaises(AssertionError):
                    replay(frames[:i] + frames[i+1:])
            for case, invalid in (
                    ("A while off", baseline + [packet(12, A, OLD)] + returned),
                    ("A before enable", baseline + [packet(29, A, winner)] + returned),
                    ("early withdrawal", baseline + [packet(15, B, OLD, 0, 3)] + returned),
                    ("OLD extended", baseline + [packet(15, B, OLD, 296, 3)] + returned),
                    ("OLD reset", baseline + [packet(21, B, OLD)] + returned),
                    ("missing A winner", frames[:-3] + frames[-2:]),
                    ("missing B winner", baseline + returned[1:]),
                    ("loser extended", frames[:-2] + [packet(60, B, loser, 301 + low - 60, 3), frames[-1]]),
                    ("loser not low", frames[:-2] + [packet(60, B, loser, 300 + low - 60), frames[-1]]),
                    ("missing zero", frames[:-1]),
                    ("early zero", frames[:-1] + [packet(low + 298, B, loser, 0, 3)]),
                    ("late zero", frames[:-1] + [packet(low + 311, B, loser, 0, 3)]),
                    ("revived loser", frames + [packet(low + 301, B, loser)])):
                with self.subTest(high=high, case=case), self.assertRaises(AssertionError):
                    replay(invalid)

    def test_auto(self):
        frames = [packet(1, B, NEW), packet(3, B, NEW), packet(4, A, NEW)]
        first, low, zero = after_return(frames, OLD, NEW, 2 * SECOND, False)
        self.assertEqual(first, {A: 4 * SECOND, B: 3 * SECOND})
        self.assertIsNone(low)
        self.assertIsNone(zero)
        for invalid in (frames[:2], frames[::2], frames + [packet(5, A, OLD)],
                        [packet(1, A, NEW)] + frames):
            with self.assertRaises(AssertionError):
                after_return(invalid, OLD, NEW, 2 * SECOND, False)

    def test_high(self):
        frames = [packet(3, B, OLD), packet(3, B, NEW, 300, 3), packet(4, A, OLD),
                  packet(103, B, NEW, 200, 3), packet(303, B, NEW, 0, 3)]
        _, low, zero = after_return(frames, OLD, NEW, 2 * SECOND, True)
        self.assertEqual(zero - low, 300 * SECOND)
        for invalid in ([packet(1, B, OLD)] + frames, frames[:-1],
                        frames + [packet(304, B, NEW)], frames + [packet(304, B, NEW, 1, 3)],
                        frames[:3] + [packet(103, B, NEW, 201, 3)] + frames[-1:],
                        frames[:3] + [packet(103, B, NEW, 200)] + frames[-1:],
                        frames[:-1] + [packet(200, B, NEW, 0, 3)]):
            with self.assertRaises(AssertionError):
                after_return(invalid, OLD, NEW, 2 * SECOND, True)


if __name__ == "__main__":
    unittest.main()
