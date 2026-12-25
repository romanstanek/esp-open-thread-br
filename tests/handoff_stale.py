"""Separate successful post-ACK forwarding from replies already in flight."""
import json
from pathlib import Path
from runpy import run_path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
from handoff_taps import inspect_edge
from handoff_preflight import scan
from handoff_tap_fixture import INVENTORY, _midnight, make_tap

fixture = run_path(str(HERE / "handoff_trial.py"))


class StaleForwarding(unittest.TestCase):
    def test_old_path_after_ack(self):
        fixture["Collector"].collect(self, mode="staged", alternate=False)
        stem = self.root.resolve() / "session-mp"
        stop = json.loads(stem.with_suffix(".stop").read_text())
        launch = stop["launch_ns"]
        self.assertLess(launch + 22_000_000_000, stop["command_ns"])
        self.assertLess(stop["ack_ns"] + 100_000_000, launch + 23_000_000_000)

        # Sequence 22 departs before the command and returns after the zero
        # RIO at 22.2 s. Sequence 23 starts well after the acknowledged stop.
        delays = [40] * 36
        delays[22] = 300
        start = (launch - _midnight * 10**9) / 10**9 - 12 * 3600
        path = stem.with_suffix(".ping")
        host, peer = map(str, scan(path.read_text(), 8).pair)
        ping = fixture["capture"](8, start, delays).replace("fd01::1", host).replace("fd02::2", peer)
        path.write_text(ping)
        tap = stem.with_suffix(".pcap")
        for switch, expected in ((23, []), (24, [23])):
            with self.subTest(switch=switch):
                tap.write_bytes(make_tap(ping, "m", "p", staged=True, switch_seq=switch,
                                         large=stem.with_suffix(".large").read_text()))
                row, _, _ = inspect_edge(stem, tap, INVENTORY, "staged", "m", "p", "UTC")
                self.assertEqual(row["withdrawal_ra"]["replies_crossing"], [22])
                self.assertEqual(row["withdrawal_ra"]["old_replies_after"], [22] + expected)
                self.assertEqual(row["stale_forwarding"], expected)


if __name__ == "__main__":
    unittest.main()
