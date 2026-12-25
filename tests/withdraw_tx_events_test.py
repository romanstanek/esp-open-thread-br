"""Replay synthetic per-message transmit callbacks against a parsed mixed trial."""
import re
import unittest

from withdraw_payload_test import END, mixed, replay
from withdraw_tx_events import validate
from withdraw_tx import classify


def fixture():
    order, mode = "large-first", "stop-adaptive"
    def trial(selected):
        return mixed(order, selected).replace("peer_ms=150010", "peer_ms=-1").replace(
            "peer_ms=151010", "peer_ms=-1")

    control = replay(trial("stop-now"), size=order)[0]
    lines, expected = [], {}

    def callbacks(text):
        for line in text.splitlines():
            lines.append(line)
            frame = re.fullmatch(r"withdraw_frame id=(\d+) bytes=(\d+)", line)
            if not frame:
                continue
            rid, size = map(int, frame.groups())
            # The two repeats use their own send times and their parents' sizes.
            sent = {END+1: 150500, END+2: 151900}.get(rid, (rid-1)*1000)
            us = sent*1000 + 5001
            tag = rid if size else 0
            expected[rid] = (us, "OK", 3072, tag)
            lines.append(f"withdraw_tx id={rid} us={us} error=OK dest=3072 tag={tag}")
        return "\n".join(lines)

    trace = replay(trial(mode), size=order, mode=mode, control=control, change=callbacks)[0]
    return lines, trace, expected


class TxEvents(unittest.TestCase):
    def setUp(self):
        self.lines, self.trace, self.expected = fixture()

    def test_primary_and_retry(self):
        events = validate(self.lines, self.trace)
        self.assertEqual(events, self.expected)
        self.assertEqual(len(events), END+2)
        self.assertEqual(events[END+1], (150505001, "OK", 3072, END+1))
        self.assertEqual(events[END+2], (151905001, "OK", 3072, 0))
        # First-hop success is possible even when the reply never arrives.
        self.assertEqual(self.trace[2][3][150].arrival, 0)

    def reject(self, rid, *changes):
        index, = [i for i, line in enumerate(self.lines) if line.startswith(f"withdraw_tx id={rid} ")]
        original = self.lines[index]
        for change in changes:
            with self.subTest(rid=rid, change=change):
                lines = self.lines.copy()
                if change == "missing":
                    del lines[index]
                elif change == "duplicate":
                    lines.insert(index, original)
                else:
                    lines[index] = original.replace(*change)
                    self.assertNotEqual(lines[index], original)
                with self.assertRaises(RuntimeError):
                    validate(lines, self.trace)

    def test_exactly_one_event_per_frame(self):
        for rid in (1, 151, END, END+1, END+2):
            self.reject(rid, "duplicate", "missing", (f"id={rid} ", "id=0 "),
                        (f"id={rid} ", f"id={END+3} "))

    def test_time_bounds(self):
        self.reject(1, ("us=5001", "us=1005002"))
        self.reject(2, ("us=1005001", "us=999999"))
        self.reject(END+1, ("us=150505001", "us=150499999"))
        self.reject(END+2, ("us=151905001", "us=151899999"))
        self.reject(END, ("us=284005001", f"us={END*1000000+1}"))

    def test_tx_requires_prior_frame(self):
        for rid in (1, END+1):
            with self.subTest(rid=rid):
                lines = self.lines.copy()
                i, = [j for j, line in enumerate(lines) if line.startswith(f"withdraw_frame id={rid} ")]
                lines[i:i+2] = reversed(lines[i:i+2])
                with self.assertRaises(RuntimeError):
                    validate(lines, self.trace)

    def test_error_and_late_ack(self):
        lines = self.lines.copy()
        for rid, error in ((151, "AddressQuery"), (152, "Drop")):
            i, = [j for j, line in enumerate(lines) if line.startswith(f"withdraw_tx id={rid} ")]
            lines[i] = lines[i].replace("error=OK", f"error={error}")
            us, _, dest, tag = self.expected[rid]
            self.expected[rid] = (us, error, dest, tag)
        # A callback may trail a successful reply, and tags are uint32.
        i = lines.index("withdraw_tx id=1 us=5001 error=OK dest=3072 tag=1")
        lines[i] = "withdraw_tx id=1 us=20001 error=OK dest=3072 tag=4294967295"
        self.expected[1] = (20001, "OK", 3072, 4294967295)
        self.assertEqual(validate(lines, self.trace), self.expected)

    def test_malformed_fields(self):
        self.reject(1, ("dest=3072", "dest=65536"), ("tag=1", "tag=4294967296"),
                    ("us=5001", "us=-1"), ("error=OK", "error="),
                    ("tag=1", "tag=1 extra=1"))

    def test_hop_and_cache_are_independent(self):
        # The immediate sender can receive an ACK even when there is
        # no corresponding end-to-end receipt for that original ID.
        lines = [s.replace("link=1 hop=3072", "link=-1 hop=65534")
                 .replace("ingress=A a=3072 b=3072", "ingress=A a=-1 b=3072") for s in self.lines]
        totals = dict(retries=2, rescued=2, retry_unneeded=0, first_late=0, first_missing=0)
        groups = classify(lines, self.trace, totals, validate(lines, self.trace))
        for size in (0, 1232):
            self.assertEqual(groups[size, "rescued", "retry", "after", "none", "absent",
                                    "OK", "peer", "OK", "peer"], 1)
        with self.assertRaises(RuntimeError):
            classify(lines, self.trace, dict(totals, rescued=1), self.expected)


if __name__ == "__main__":
    unittest.main()
