"""Synthetic same-clock controls for the Nexus callback replay."""
import unittest
from unittest.mock import Mock

from echo_timing import replay


def sweep(*, wrap=False, shift_start=0, anchor_delay=0):
    lines = []
    # Cross the uint32 tick boundary during A's delayed request.
    mask = (1 << 32) - 1
    base = mask - 41 * 30000 - 500 if wrap else 45000
    for sender, offset in (("A", 0), ("B", 1500)):
        for index in range(82):
            case = {1: "request", 21: "reply", 41: "late_request", 61: "late_reply"}.get(
                index - (11 if sender == "B" else 0), "ok")
            if index == 80:
                case = "boundary"
            start = base + index * 30000 + offset
            req = start + (1200 if case == "late_request" else 0)
            reply = req + (1200 if case in ("late_reply", "boundary") else 2)
            if sender == "A" and index == 41:
                start += shift_start
            if sender == "A" and index == 42:
                start += anchor_delay
            request_seen = case != "request"
            reply_seen = request_seen and case != "reply"
            lines.append(f"echo case={case} from={sender} start_ms={start & mask} "
                         f"req_seq={index if request_seen else -1} req_ms={req & mask if request_seen else -1} "
                         f"reply_seq={index if reply_seen else -1} reply_ms={reply & mask if reply_seen else -1}")
    log = Mock()
    log.read_text.return_value = "\n".join(lines)
    return log


class EchoTiming(unittest.TestCase):
    def test_wrap(self):
        result = replay(sweep(wrap=True))
        self.assertEqual([len(values) for values in result.values()], [6, 6])

    def test_delayed_sender_is_not_a_delayed_request(self):
        # Identical callback intervals, but the packet arrived at send time.
        with self.assertRaisesRegex(ValueError, "callback timing"):
            replay(sweep(shift_start=1200))

    def test_anchor_before_send(self):
        with self.assertRaisesRegex(ValueError, "callback timing"):
            replay(sweep(anchor_delay=1))


if __name__ == "__main__":
    unittest.main()
