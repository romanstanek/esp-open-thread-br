"""Synthetic dual-clock bounds for a gateway report observed during a UDP exchange."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from report_clock import bracket

MS = 1_000_000
BASE = (1_800_000_000_000_000_000, 80_000_000_000)


def times(offset):
    return [t + offset for t in BASE]


def command(begin, finish):
    return dict(start=times(begin), end=times(finish))


def event(offset):
    return dict(zip(("time_ns", "monotonic_ns"), times(offset)))


def trace():
    return [command(-14970 * MS, -14969 * MS), command(15030 * MS, 15031 * MS),
            event(0), event(60 * MS), 15_000_000, 30_000_000]


class ReportClock(unittest.TestCase):
    def test_both_commands_constrain_one_ingress(self):
        args = trace()
        self.assertEqual(bracket(*args), [30 * MS, 31 * MS])
        args[0]["start"][0] += 400_000
        args[1]["end"][1] -= 200_000
        self.assertEqual(bracket(*args), [30_200_000, 30_900_000])

    def test_one_rate_for_both_halves(self):
        args = trace()
        args[0]["end"] = args[0]["start"]
        args[1]["end"] = args[1]["start"]
        args[3] = event(30 * MS)
        self.assertEqual(bracket(*args), [30 * MS] * 2)
        # Independent drift in each half could incorrectly admit an earlier ingress.
        for axis in ("time_ns", "monotonic_ns"):
            args[3] = event(30 * MS)
            args[3][axis] -= 1
            with self.assertRaises(ValueError):
                bracket(*args)

    def test_duration_drift_limits(self):
        for sign in (-1, 1):
            args = trace()
            args[0]["end"] = args[0]["start"]
            end = 15030 * MS + sign * MS
            args[1] = command(end, end)
            self.assertEqual(bracket(*args), [30 * MS + sign * 500_000] * 2)
            args[1] = command(end + sign, end + sign)
            with self.assertRaises(ValueError):
                bracket(*args)

    def test_send_and_echo_inclusive_limits(self):
        args = trace()
        args[3] = event(131 * MS)
        self.assertEqual(bracket(*args), [31 * MS] * 2)
        args[3]["time_ns"] += 1
        with self.assertRaises(ValueError):
            bracket(*args)
        args[0], args[1] = command(-15001 * MS, -15000 * MS), command(14999 * MS, 15000 * MS)
        args[3] = event(100 * MS)
        self.assertEqual(bracket(*args), [0, 0])
        args[0]["end"][1] -= 2
        with self.assertRaises(ValueError):
            bracket(*args)

    def test_invalid_evidence(self):
        for index, value in ((4, -1), (4, True), (4, 30_000_001), (5, 0), (5, 30_000_001),
                             (5, 30_000_000.0), (2, {}), (3, event(-1)), (0, None)):
            args = trace()
            args[index] = value
            with self.subTest(index=index, value=value), self.assertRaises(ValueError):
                bracket(*args)
        args = trace()
        args[0]["start"][0] += 2 * MS
        with self.assertRaises(ValueError):
            bracket(*args)
        args = trace()
        args[3]["time_ns"] = float(args[3]["time_ns"])
        with self.assertRaises(ValueError):
            bracket(*args)


if __name__ == "__main__":
    unittest.main()
