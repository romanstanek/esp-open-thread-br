"""Synthetic CLI replies from the pinned OpenThread SRP client."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from split_removal import await_removal

PENDING = 'name:"right", state:ToRemove, addrs:[fd10::2]\nDone'
REMOVING = PENDING.replace("ToRemove", "Removing")
REMOVED = "name:(null), state:Removed, addrs:[]\r\nDone\r\n"


class Removal(unittest.TestCase):
    def setUp(self):
        self.ticks = 0

    def time_ns(self):
        return self.ticks

    def sleep(self, seconds):
        self.ticks += round(seconds * 10**9)

    def run_trial(self, hosts, service="Done", state="Enabled\nDone", delay=0):
        responses = [("host", host) for host in hosts] + [("service", service), ("state", state)]

        def exchange(board, command):
            self.assertEqual(board, "waveshare")
            key, reply = responses.pop(0)
            self.assertEqual(command, "ot srp client " + key)
            self.sleep(delay)
            return reply

        await_removal(exchange, self)
        self.assertFalse(responses)

    def test_completion(self):
        self.run_trial([REMOVED])
        self.run_trial([PENDING, REMOVING, PENDING, REMOVED])
        self.assertEqual(self.ticks, 3 * 10**9)

    def test_timeout(self):
        with self.assertRaises(ValueError):
            self.run_trial([REMOVING] * 31)
        self.assertEqual(self.ticks, 30 * 10**9)
        with self.assertRaises(ValueError):
            self.run_trial([REMOVED], delay=11)

    def test_inconsistent_host(self):
        for host in (None, "Done", REMOVED.replace("Done", ""), REMOVED.replace("[]", "[fd10::2]"),
                     PENDING.replace("right", "left"), PENDING.replace("ToRemove", "Registered"),
                     REMOVING.replace("fd10::2", "fd10::3"), REMOVING + "\nDone"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                self.run_trial([PENDING, host])

    def test_incomplete_cleanup(self):
        for options in (dict(service="lamp\nDone"), dict(service="Error"),
                        dict(state="Disabled\nDone"), dict(state="Enabled")):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.run_trial([REMOVED], **options)


if __name__ == "__main__":
    unittest.main()
