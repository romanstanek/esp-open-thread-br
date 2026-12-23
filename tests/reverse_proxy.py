"""Synthetic mDNS socket observations for the empty reverse browse."""
from io import StringIO
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from reverse_proxy import verify_proxy

SECOND = 10**9
EMPTY = 1700000000 * SECOND
DONE = EMPTY + 6 * SECOND


def row(stamp, **changes):
    fields = dict(bound=1, open=1, socket=1, opened=2, open_failed=1, tx=11, tx_dropped=1,
                  rx=7, rx_dropped=1, stale=1, stops=1, released=0)
    fields.update(changes)
    return f"{stamp} mdns_lwip " + " ".join(f"{k}={v}" for k, v in fields.items()) + "\r\n"


FIRST = row(EMPTY - 10 * SECOND)
LAST = row(DONE + 10 * SECOND, tx=12)


class Proxy(unittest.TestCase):
    def test_activity(self):
        self.assertEqual(verify_proxy(StringIO(FIRST + LAST), EMPTY, DONE), dict(tx_delta=1, rx_delta=0))
        self.assertEqual(verify_proxy([row(EMPTY - 1), row(DONE + 1, tx=20, rx=9).strip()], EMPTY, DONE),
                         dict(tx_delta=9, rx_delta=2))

    def test_bracket(self):
        for lines in ([], [FIRST], [FIRST, LAST, LAST], [LAST, FIRST], [row(EMPTY), LAST],
                      [FIRST, row(DONE, tx=12)], [row(EMPTY - 10 * SECOND - 1), LAST],
                      [FIRST, row(DONE + 10 * SECOND + 1, tx=12)]):
            with self.assertRaises(ValueError):
                verify_proxy(lines, EMPTY, DONE)
        for end in (EMPTY, EMPTY - 1, float(DONE)):
            with self.assertRaises(ValueError):
                verify_proxy([FIRST, LAST], EMPTY, end)

    def test_socket(self):
        for field, value in (("bound", 0), ("open", 0), ("socket", 0), ("released", 1), ("opened", 0)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                verify_proxy([row(EMPTY - 1, **{field: value}), row(DONE + 1, tx=12, **{field: value})],
                             EMPTY, DONE)

    def test_counters(self):
        for field in ("opened", "open_failed", "tx_dropped", "rx_dropped", "stale", "stops"):
            for delta in (-1, 1):
                with self.subTest(field=field, delta=delta), self.assertRaises(ValueError):
                    verify_proxy([FIRST, row(DONE + 1, tx=12, **{field: (2 if field == "opened" else 1) + delta})],
                                 EMPTY, DONE)
        for bad in (row(DONE + 1), row(DONE + 1, tx=10), row(DONE + 1, tx=12, rx=6),
                    row(DONE + 1, tx=2**32), LAST.replace(" released=0", ""), LAST.replace("tx=12", "tx=012"),
                    LAST.replace(" socket=1", " socket=1 socket=1"), LAST.replace(" mdns_lwip", " status")):
            with self.assertRaises(ValueError):
                verify_proxy([FIRST, bad], EMPTY, DONE)


if __name__ == "__main__":
    unittest.main()
