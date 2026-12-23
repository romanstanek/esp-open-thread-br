"""Two simulated console owners, including partial commands and slow sockets."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from split_session import mdns

PORTS = {"mp10": 53531, "p4": 53532}
ON, OFF = "lab srp mdns on", "lab srp mdns off"


class Session(unittest.TestCase):
    def setUp(self):
        self.live = dict.fromkeys(PORTS, 1)
        self.active = set()
        self.opened = {"mp10": 2, "p4": 7}
        self.pending = set()
        self.closing = set()
        self.commands = []
        self.sleeps = 0
        self.success = 4
        self.fault = None

    def sleep(self, delay):
        self.assertGreater(delay, 0)
        self.sleeps += 1
        self.assertLess(self.sleeps, 100)

    def exchange(self, board, command):
        if command != "lab srp status":
            self.assertIn(command, (ON, OFF))
            self.commands.append((board, command))
            if command == ON:
                self.active.add(board)
                self.opened[board] += 1
                self.pending.add(board)
            else:
                self.active.discard(board)
                self.pending.discard(board)
                self.closing.add(board)
            if self.fault == (board, command):
                raise TimeoutError()
        on = int(board in self.active)
        socket = int(on and board not in self.pending)
        released = int(not on and board not in self.closing)
        if command == "lab srp status" and self.fault != "stuck":
            self.pending.discard(board)
        if command == "lab srp status" and self.fault != (board, "release"):
            self.closing.discard(board)
        live = self.live[board]
        text = f"""srp state=running owned=1 port={PORTS[board]} mode=unicast hosts={live} services={live}
dnssd_success={self.success} dnssd_srp=2 dnssd_name_error=0 dnssd_failure=0
mdns enabled={on} owned={on} bound=1 listening={on} tx_multicast=0 tx_unicast=0 tx_dropped=0 rx=0 rx_dropped=0 open_failed=0
mdns_lwip bound=1 open={on} socket={socket} opened={self.opened[board]} open_failed=0 tx=0 tx_dropped=0 rx=0 rx_dropped=0 stale=0 stops=0 released={released}
mdns_required=0"""
        if command != "lab srp status":
            return "\n".join(text.splitlines()[2:])
        return text

    def session(self):
        return mdns(self.exchange, PORTS, clock=self)

    def test_complete_and_remove_lamp(self):
        with self.session() as enable:
            for state in (True, False, True):
                self.success += 8
                enable(state)
                self.assertEqual(self.active, set(PORTS) if state else set())
            self.live["p4"] = 0
        self.assertEqual(self.opened, {"mp10": 4, "p4": 9})
        self.assertEqual(self.sleeps, 8)  # Two boards, each opening and closing twice.
        self.assertFalse(self.active)
        for board in PORTS:
            self.assertEqual([cmd for k, cmd in self.commands if k == board], [ON, OFF, ON, OFF])
        with self.assertRaises(ValueError):
            enable(True)

    def test_cleanup_waits_for_release_on_both_boards(self):
        self.fault = ("p4", "release")
        with self.assertRaisesRegex(ValueError, "release state"), self.session() as enable:
            enable(True)
            self.live["p4"] = 0
        self.assertCountEqual([k for k, cmd in self.commands if cmd == OFF], PORTS)
        self.assertEqual(self.closing, {"p4"})
        self.assertEqual(self.sleeps, 23)  # Two opens, one release, 20 stalled retries.

    def test_preexisting_ownership_or_wrong_registration(self):
        for board in PORTS:
            self.active.add(board)
            with self.assertRaises(ValueError), self.session():
                self.fail()
            self.active.clear()
            self.live[board] = 0
            with self.assertRaises(ValueError), self.session():
                self.fail()
            self.live[board] = 1
        with self.assertRaises(ValueError), mdns(self.exchange, dict(PORTS, p4=1234), clock=self):
            self.fail()
        self.assertFalse(self.commands)

    def test_partial_command_and_cleanup_timeout(self):
        for board in PORTS:
            for command in (ON, OFF):
                self.commands.clear()
                self.fault = (board, command)
                with self.assertRaises(TimeoutError), self.session() as enable:
                    enable(True)
                self.assertFalse(self.active)
                self.assertCountEqual([k for k, cmd in self.commands if cmd == OFF], PORTS)

    def test_failed_phase_and_stalled_open(self):
        with self.assertRaises(RuntimeError), self.session() as enable:
            enable(True)
            raise RuntimeError("capture failed")
        self.assertFalse(self.active)
        self.fault = "stuck"
        with self.assertRaises(ValueError), self.session() as enable:
            enable(True)
        self.assertFalse(self.active)

    def test_session_discontinuity(self):
        for extra in (-1, 1):
            with self.assertRaises(ValueError), self.session() as enable:
                enable(True)
                self.opened["mp10"] += extra
                enable(False)
            self.assertFalse(self.active)
        with self.assertRaises(ValueError), self.session() as enable:
            enable(True)
            self.live["mp10"] = 0
        self.assertFalse(self.active)

    def test_transition_open_count_and_errors(self):
        for old, new in (("opened=3 ", "opened=4 "), ("open_failed=0", "open_failed=1"), ("stops=0", "stops=1")):
            def exchange(board, command):
                reply = self.exchange(board, command)
                return reply.replace(old, new) if board == "mp10" and board in self.active else reply
            self.opened["mp10"] = 2
            with self.subTest(field=old), self.assertRaises(ValueError), mdns(exchange, PORTS, clock=self) as enable:
                enable(True)
            self.assertFalse(self.active)


if __name__ == "__main__":
    unittest.main()
