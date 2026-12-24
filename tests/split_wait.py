"""Transient console changes while the withdrawn lamp's cached records expire."""
from pathlib import Path
from runpy import run_path
import unittest

fixture = run_path(str(Path(__file__).with_name("split_run.py")))
Bench, pub = fixture["Bench"], fixture["pub"]
GATEWAYS = ("mp10", "p4")
BOARDS = (*GATEWAYS, "s3", "waveshare")


class WaitBench(Bench):
    def __init__(self, change=None, *, ttl=None):
        super().__init__(ttl)
        self.change = change
        self.injected = False
        self.windows = []

    def waiting(self):
        return self.removed and self.withdrawing and len(self.queries) == 7

    def sleep(self, seconds):
        super().sleep(seconds)
        # Skip the initial goodbye polling. Start a fresh observation window
        # after each long sleep, including the last fractional TTL remainder.
        if self.waiting() and (self.windows or seconds == 30):
            self.windows.append((seconds, []))

    def exchange(self, board, cmd):
        reply = super().exchange(board, cmd)
        if self.waiting() and self.windows:
            self.windows[-1][1].append((board, cmd))
            if (len(self.windows) == 1 and not self.injected and self.change and
                    self.change[:2] == (board, cmd)):
                old, new = self.change[2:]
                assert old in reply
                self.injected = True
                return reply.replace(old, new, 1)
        return reply


class Wait(unittest.TestCase):
    def test_each_sleep_and_final_remainder(self):
        expected = [(board, cmd) for board in BOARDS for cmd in ("lab group status", "lab status")]
        expected += [(board, "lab srp status") for board in GATEWAYS]
        for ttl in (None, "limit"):
            with self.subTest(ttl=ttl):
                lab = WaitBench(ttl=ttl)
                result = lab.execute()
                self.assertEqual(sum(result["queries"].values()), 48)
                self.assertEqual((lab.removals, len(lab.queries)), (1, 9))
                self.assertGreater(lab.queries[7] - lab.queries[5], 180)
                # The 180 s refresh in the limit case comes one second
                # after the second pre-withdrawal query.
                if ttl == "limit":
                    self.assertGreater(lab.queries[7], lab.queries[6] + 1 + 180)
                self.assertFalse(lab.active)
                self.assertEqual([seconds for seconds, _ in lab.windows[:-1]], [30] * 5)
                self.assertTrue(0 < lab.windows[-1][0] < 30)
                for _, calls in lab.windows:
                    self.assertCountEqual(calls, expected)

    def reject(self, board, cmd, old, new):
        with self.subTest(board=board, command=cmd, old=old):
            lab = WaitBench((board, cmd, old, new))
            with self.assertRaises(ValueError):
                lab.execute()
            self.assertTrue(lab.injected)
            self.assertEqual([seconds for seconds, _ in lab.windows], [30])
            self.assertEqual((lab.removals, len(lab.queries)), (1, 7))
            self.assertFalse(lab.active)

    def test_transient_identity_or_role_change(self):
        for board in BOARDS:
            marker = pub.boot_line(board)
            self.reject(board, "lab status", marker, marker.split("=")[0] + "=" + "f" * 16)
            role = "leader" if board == "mp10" else "router"
            self.reject(board, "lab status", "role=" + role, "role=child")

    def test_transient_forwarding_change(self):
        for board in BOARDS:
            self.reject(board, "lab group status", "active=0", "active=1")
            self.reject(board, "lab group status", "queued=9", "queued=10")
            self.reject(board, "lab status", "auto_reverse_echo=0", "auto_reverse_echo=1")
            self.reject(board, "lab status", "manual_service=off", "manual_service=udp/5540")
            self.reject(board, "lab status", "auto_matter=0", "auto_matter=1")
            self.reject(board, "lab status", "matter_grants=3", "matter_grants=4")

    def test_transient_server_change(self):
        for board in GATEWAYS:
            live = int(board == "mp10")
            self.reject(board, "lab srp status", f"hosts={live} services={live}",
                        f"hosts={1-live} services={1-live}")
            self.reject(board, "lab srp status", "owned=1", "owned=0")
            self.reject(board, "lab srp status", "opened=2", "opened=3")


if __name__ == "__main__":
    unittest.main()
