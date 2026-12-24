"""Synthetic Nexus wired echo frames for overlap at gateway return."""
from ipaddress import IPv6Address
from pathlib import Path
from runpy import run_path
import unittest

echo = run_path(str(Path(__file__).with_name("leader_trial.py")))["echo"]
from renumber_cut_nexus import OLD, NEW, MS
from renumber_wired import remaining_at_requests, request_signature, wired
from renumber_restore_packets import packet as advertisement

A, B, LAN = (bytes.fromhex("0200000000" + suffix) for suffix in ("01", "02", "04"))
HOST = IPv6Address("fd33::1")
PRIOR, NEXT = OLD[17], NEW[18]
REMOVED = 400000 * MS


def packet(ident, peer, reply=None, *, host=HOST, seq=0, data=None, hops=None):
    data = bytes([ident]) * 8 if data is None else data
    raw = echo(0, reply is not None, host=host, peer=peer, ident=ident, seq=seq, data=data, hops=hops)
    # The Nexus LAN records a broadcast before the hook selects ingress.
    return (LAN + reply if reply else b"\xff" * 6 + LAN) + raw[12:]


def trial(high=False, offset=0):
    win, lose = (PRIOR, NEXT) if high else (NEXT, PRIOR)
    before = 388000 + offset
    frames = []
    for stamp, i, gateway in ((before, 1, A), (400000, 3, B)):
        frames.extend([(stamp * MS, packet(i, lose)),
                       ((stamp + 100) * MS, packet(i + 1, win)),
                       ((stamp + 350) * MS, packet(i + 1, win, gateway))])
    output = f"""prefix old={OLD} new={NEW}
wired old={PRIOR} new={NEXT}
wired checkpoint_ms={before} absent=0
wired id=1 via=B attempted=1 accepted=0 return=- emitted=0 delay=0
wired thread_loser_reply_ms=45
wired id=2 via=B attempted=1 accepted=1 return=A emitted=1 delay=250
wired checkpoint_ms=400000 absent=1
wired id=3 via=B attempted=1 accepted=0 return=- emitted=0 delay=0
wired id=4 via=B attempted=1 accepted=1 return=B emitted=1 delay=250
"""
    return frames, output


class WiredReplay(unittest.TestCase):
    def test_ingress_is_independent_of_reply_gateway(self):
        frames, original = trial()
        for ingress, other in (("A", "B"), ("B", "A")):
            text = original.replace("via=B", f"via={ingress}")
            self.assertEqual(wired(frames, NEW, OLD, REMOVED, text, ingress=ingress), (A, B))
            for wrong in (text.replace(f"via={ingress}", f"via={other}"),
                          text.replace(f"id=4 via={ingress}", f"id=4 via={other}"),
                          text.replace("return=A", "return=B"), text.replace("return=B", "return=A")):
                with self.subTest(ingress=ingress, wrong=wrong), self.assertRaises(AssertionError):
                    wired(frames, NEW, OLD, REMOVED, wrong, ingress=ingress)

    def test_paired_requests(self):
        frames, _ = trial()
        expected = request_signature(frames)
        self.assertEqual(expected, tuple(frames[:2]))
        self.assertEqual(request_signature(frames, 4), tuple(frames[:2] + frames[3:5]))
        with self.assertRaises(AssertionError):
            request_signature(frames[:4], 4)
        # Ignore advertisements and differences downstream of the first two requests.
        alternate = [advertisement(380, B, OLD, 22, 3), *frames[:2],
                     (frames[2][0] + MS, packet(2, NEXT, B)), *frames[3:]]
        self.assertEqual(request_signature(alternate), expected)
        for i, target in enumerate((PRIOR, NEXT)):
            stamp, raw = frames[i]
            for replacement in ((stamp + MS, raw), (stamp, packet(i + 1, target, data=b"changed!"))):
                changed = frames.copy()
                changed[i] = replacement
                self.assertNotEqual(request_signature(changed), expected)
        for invalid in (frames[:1], frames[1:], [frames[0], frames[0]],
                        [frames[0], (frames[1][0], packet(2, NEXT, seq=1))]):
            with self.assertRaises(AssertionError):
                request_signature(invalid)

    def test_either_winner_and_sampling_edges(self):
        for high in (False, True):
            winner, loser = (OLD, NEW) if high else (NEW, OLD)
            for offset in (-101, -100, 0, 100, 101):
                frames, text = trial(high, offset)
                with self.subTest(high=high, offset=offset):
                    if abs(offset) <= 100:
                        self.assertEqual(wired(frames, winner, loser, REMOVED, text), (A, B))
                    else:
                        with self.assertRaises(AssertionError):
                            wired(frames, winner, loser, REMOVED, text)

    def test_lifetime_at_request_uses_capture_order(self):
        frames, _ = trial()
        def observe(items):
            return remaining_at_requests(items, OLD, 388000 * MS, REMOVED)
        positive = advertisement(380, B, OLD, 22, 3)
        zero = advertisement(400, B, OLD, 0, 3)
        self.assertEqual(observe([positive, *frames[:3], zero, *frames[3:]]), [14000, 0])
        self.assertEqual(observe([positive, *frames[:4], zero, *frames[4:]]), [14000, 2000])
        self.assertEqual(observe([advertisement(380, B, OLD, 19, 3), *frames]), [11000, 0])
        for wrong in (advertisement(380, A, OLD, 22, 3), advertisement(380, B, NEW, 22, 3)):
            with self.assertRaises(AssertionError):
                observe([wrong, *frames])

    def test_packets(self):
        frames, text = trial()
        for index in range(len(frames)):
            with self.subTest(missing=index), self.assertRaises((AssertionError, ValueError)):
                wired(frames[:index] + frames[index+1:], NEW, OLD, REMOVED, text)
        for index, bad in (
                (0, packet(1, NEXT)), (3, packet(3, NEXT)), (4, packet(4, PRIOR)),
                (1, packet(2, NEXT, hops=63)), (1, packet(2, NEXT, seq=1)),
                (1, packet(2, NEXT, host=IPv6Address("fd33::2"))),
                (1, B + frames[1][1][6:]), (2, packet(2, NEXT, B)),
                (2, packet(2, PRIOR, A)), (2, packet(2, NEXT, A, data=b"mismatch")),
                (5, packet(2, NEXT, B)), (5, packet(4, NEXT, B, data=bytes(7))),
                (5, frames[5][1][:-1] + b"\xff")):
            changed = frames.copy()
            changed[index] = (frames[index][0], bad)
            with self.subTest(index=index, packet=bad), self.assertRaises((AssertionError, ValueError)):
                wired(changed, NEW, OLD, REMOVED, text)
        for index, ident in ((0, 1), (3, 3)):
            stamp, _ = frames[index]
            extra = (stamp + MS, packet(ident, PRIOR, B))
            with self.subTest(loser_reply=index), self.assertRaises((AssertionError, ValueError)):
                wired(frames[:index+1] + [extra] + frames[index+1:], NEW, OLD, REMOVED, text)

    def test_trace_agreement(self):
        frames, text = trial()
        for old, new in (("absent=1", "absent=0"), ("via=B", "via=A"), ("accepted=0", "accepted=1"),
                         ("delay=250", "delay=251"), (str(PRIOR), str(OLD[19]))):
            with self.subTest(field=old), self.assertRaises(AssertionError):
                wired(frames, NEW, OLD, REMOVED, text.replace(old, new, 1))
        for index in (1, 3, 4):
            changed = frames.copy()
            stamp, raw = frames[index]
            changed[index] = stamp + MS, raw
            with self.subTest(late=index), self.assertRaises(AssertionError):
                wired(changed, NEW, OLD, REMOVED, text)
        # The capture and log agree, but the reply missed the observation window.
        frames[2] = frames[1][0] + 10000 * MS, frames[2][1]
        with self.assertRaises(AssertionError):
            wired(frames, NEW, OLD, REMOVED, text.replace("delay=250", "delay=10000", 1))


if __name__ == "__main__":
    unittest.main()
