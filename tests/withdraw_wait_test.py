"""Check matched histories and the route-wait deadline comparison."""
import re
import unittest
from unittest.mock import Mock

from withdraw_payload_test import mixed, replay
from withdraw_wait import Arm, compare
from withdraw_refresh import interventions


def arm(mode, polls=(), refresh=((3072, 3072), (3072, 3072)), prior=3072):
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

    text = mixed(order, mode, polls=polls, refresh=refresh)
    if mode in ("stop-adaptive", "stop-early"):
        text = text.replace("ingress=A a=3072 b=3072", f"ingress=A a={prior} b=3072", 1)
    replay(text, control=baseline, mode=mode, size=order, change=capture)
    return Arm(log, order, mode, baseline)


class WaitComparison(unittest.TestCase):
    def test_local_refresh_requires_matched_locator(self):
        for base, mode in (("stop-adaptive", "stop-refresh"), ("stop-early", "stop-refresh-early")):
            with self.subTest(mode=mode):
                unchanged = arm(base)
                self.assertEqual(interventions(unchanged, arm(mode)), {})
                candidate = arm(mode, refresh=((1025, -1), (3072, 3072)))
                with self.assertRaises(RuntimeError):
                    interventions(unchanged, candidate)
                self.assertEqual(interventions(arm(base, prior=1025), candidate), {151: 1025})

    def test_growth_requires_matching_cache_and_passive_observations(self):
        base = arm("stop-adaptive")
        for mode in ("stop-growth", "stop-snapshot", "stop-witness", "stop-rolling"):
            candidate = arm(mode, [(1025, 2, 3072, 10)])
            self.assertEqual(compare(base, candidate)[0]["equal"], 1)
            candidate.lines.append("unexpected")
            with self.assertRaises(RuntimeError):
                compare(base, candidate)
            with self.assertRaises(RuntimeError):
                compare(base, arm(mode, [(1025, 2, -1, 2), (1025, 2, -1, 10)]))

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
