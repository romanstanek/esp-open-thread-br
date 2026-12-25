"""Decision-window controls for the simulated foreign partition observer."""
import unittest

from manager_contact import END, classify, loss_stages


class ContactWindow(unittest.TestCase):
    def test_direct_in_either_order(self):
        for other in [(0, 0), (0, 1)]:
            with self.subTest(other=other):
                self.assertEqual(classify([(130, 1, 1), (190, *other)], 200), ("direct", 130))
                self.assertEqual(classify([(130, *other), (190, 1, 1)], 200), ("direct", 190))

    def test_sender_and_leader_must_match_in_one_advertisement(self):
        self.assertEqual(classify([(170, 0, 1), (190, 1, 0)], 200), ("other_leader", 170))

    def test_closed_poll_boundary(self):
        self.assertEqual(classify([(100, 1, 1), (101, 0, 0)], 200), ("relay", 101))
        self.assertEqual(classify([(200, 1, 1)], 200), ("direct", 200))
        with self.assertRaises(RuntimeError):
            classify([(100, 1, 1), (201, 1, 1)], 200)


class LossStages(unittest.TestCase):
    def test_qualification_prefix_and_packet_losses(self):
        gates = [f"gate ms={END*1000} running=0 role=2",
                 f"gate ms={END*1000+1000} running=1 role=3"]
        denied = ("343000", -1, -1)
        rows = [denied, denied, ("343010", -1, -1), ("343101", 3010, -1), ("343101", 4010, 4020)]
        self.assertEqual(loss_stages(gates, rows, 0), dict(stopped=1, prefixes=1, unseen=1, unanswered=1))
        self.assertEqual(loss_stages(gates, rows, 1)["stopped"], 0)
        with self.assertRaises(RuntimeError):
            loss_stages(gates, [rows[-1]], 0)


if __name__ == "__main__":
    unittest.main()
