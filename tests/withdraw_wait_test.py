"""Check matched histories and the route-wait deadline comparison."""
import re
import unittest
from unittest.mock import Mock

from withdraw_payload_test import mixed, replay
from withdraw_wait import Arm, compare


def arm(mode, polls=()):
    # The small request is retried before the first possible intervention.
    order = "small-first"
    baseline = replay(mixed(order, "stop-now"), size=order)[0]
    log = Mock()

    def capture(text):
        lines = []
        sent = {}
        for line in text.splitlines():
            lines.append(line)
            resend = re.match(r"resend id=(\d+) ms=(\d+)", line)
            if resend:
                sent[int(resend[1])] = int(resend[2])
            frame = re.match(r"withdraw_frame id=(\d+)", line)
            if frame:
                rid = int(frame[1])
                us = sent.get(rid, (rid-1)*1000)*1000 + 1000
                lines.append(f"withdraw_tx id={rid} us={us} error=OK dest=3072 tag=0")
        log.read_text.return_value = "\n".join(lines)
        return log.read_text.return_value

    replay(mixed(order, mode, polls=polls), control=baseline, mode=mode, size=order, change=capture)
    return Arm(log, order, mode, baseline)


class WaitComparison(unittest.TestCase):
    def test_matching_and_tampering(self):
        base = arm("stop-adaptive")
        for mode, polls, group in (("stop-wait", [65534, 3072], "became_ready"),
                                   ("stop-wait", [65534]*11, "no_hop_at_cap"),
                                   ("stop-wait-fixed", [], None)):
            with self.subTest(mode=mode, group=group):
                candidate = arm(mode, polls)
                changes, misses = compare(base, candidate)
                self.assertEqual(changes["equal"], 1)
                self.assertFalse(misses)
                if group:
                    self.assertEqual(candidate.totals[group + "_timely"], 1)
                rid = candidate.retries[151]
                us, *rest = candidate.tx[rid]
                candidate.tx[rid] = (us+1, *rest)
                with self.assertRaises(RuntimeError):
                    compare(base, candidate)


if __name__ == "__main__":
    unittest.main()
