"""Negative controls for simulated power-return advertisement replay."""
import unittest

from renumber_cut_nexus import OLD, NEW, SECOND, ROUTERS
from renumber_restore import A, B, after_return
from route_expiry_packets import ra_frame, rio_option, sllao_option


def packet(t, mac, prefix, lifetime=1800, preference=0):
    options = [sllao_option(mac), rio_option(prefix, lifetime, prf=preference)]
    return t * SECOND, ra_frame(ROUTERS[int(mac == B)], options, src_mac=mac)


class ReturnReplay(unittest.TestCase):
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
