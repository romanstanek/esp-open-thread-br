"""Synthetic LAN evidence for a second power cut after gateway restoration."""
from ipaddress import IPv6Address
import unittest

from renumber_second import verify, verify_final, verify_gap
from renumber_wired_packets import A, B, MS, NEW, NEXT, PRIOR, advertisement, packet, trial

START = 420000 * MS
ALL = (True,) * 6


def second(delivered=ALL, *, high=False, ingress="B"):
    frames, output = trial(high)
    output = output.replace("via=B", f"via={ingress}")
    peer = PRIOR if high else NEXT
    output += f"second cut_ms={START // MS} steer=0\n"
    for ident, received in enumerate(delivered, 5):
        stamp = START + (ident - 5) * 10000 * MS
        frames.append((stamp, packet(ident, peer)))
        if received:
            frames.append((stamp + 250 * MS, packet(ident, peer, A)))
        selected = "A" if received else "B"
        output += (f"second id={ident} via=A selected={selected} child_ms=100 "
                   f"retries={int(not received)} reply_ms={250 if received else -1}\n")
    return frames, output


class SecondCut(unittest.TestCase):
    def test_gap_requires_matched_history_and_only_a_thread_reply(self):
        control, _ = second()
        sent = START + 300000 * MS
        frames = control + [(sent, packet(11, NEXT))]
        log = ("gap start_ms=300000 installed=0 old=0 new=0\n"
               "wired id=11 via=A attempted=1 accepted=0 return=- emitted=0 delay=0\n"
               "gap preferred_ms=305000 thread_ms=20\n")
        for installed in (0, 1):
            output = log.replace("installed=0 old=0", f"installed={installed} old={installed}")
            self.assertEqual(verify_gap(frames, control, START, 300000, NEXT, output), (305000, 20, installed))
        for bad in (frames[1:], frames + [(sent + MS, packet(11, NEXT, A))],
                    control + [(sent + MS, packet(11, NEXT))], control + [(sent, packet(11, PRIOR))]):
            with self.assertRaises((AssertionError, ValueError)):
                verify_gap(bad, control, START, 300000, NEXT, log)
        for bad in ("installed=1", "old=1", "new=1", "accepted=1", "thread_ms=5000", "start_ms=300100"):
            with self.subTest(bad=bad), self.assertRaises((AssertionError, ValueError)):
                key = bad.split("=")[0]
                previous = {"start_ms": 300000, "thread_ms": 20}.get(key, 0)
                verify_gap(frames, control, START, 300000, NEXT, log.replace(f"{key}={previous}", bad))

    def test_final_replacement(self):
        first, last = START + 2100000 * MS, START + 2110000 * MS
        for high in (False, True):
            frames, output = second(high=high)
            self.assertEqual(verify(frames, START, output), ALL)
            for delay in (0, 250, 9999):
                tail = [(first, packet(11, NEXT)), (last, packet(12, PRIOR)),
                        (last + delay * MS, packet(12, PRIOR, A))]
                with self.subTest(high=high, delay=delay):
                    self.assertEqual(verify_final(frames + tail, START, PRIOR, NEXT), delay)

    def test_final_window_boundaries_and_identity(self):
        frames, _ = second()
        first, last = START + 2100000 * MS, START + 2110000 * MS
        tail = [(first, packet(11, NEXT)), (last, packet(12, PRIOR)),
                (last + MS, packet(12, PRIOR, A))]

        def reject(items):
            with self.assertRaises((AssertionError, ValueError)):
                verify_final(items, START, PRIOR, NEXT)

        for index in range(3):
            with self.subTest(missing_or_duplicate=index):
                reject(frames + tail[:index] + tail[index+1:])
                reject(frames + tail[:index+1] + tail[index:])
        for index, bad in (
                (0, (first + MS, packet(11, NEXT))),
                (0, (first, packet(11, PRIOR))),
                (0, (first, packet(11, NEXT, host=IPv6Address("fd33::2")))),
                (0, (first, packet(10, NEXT))),
                (1, (last - MS, packet(12, PRIOR))),
                (1, (last, packet(12, NEXT))),
                (1, (last, packet(12, PRIOR, seq=1))),
                (2, (last + 10000 * MS, packet(12, PRIOR, A))),
                (2, (last + MS, packet(12, PRIOR, B))),
                (2, (last + MS, packet(12, PRIOR, A, data=b"mismatch"))),
                (2, (last + MS, packet(12, NEXT, A))),
                (2, (last + MS, tail[2][1][:-1] + b"\xff"))):
            with self.subTest(replace=index, stamp=bad[0]):
                reject(frames + tail[:index] + [bad] + tail[index+1:])
        reject(frames[:4] + frames[5:] + tail)
        reject(frames + [(START + 60000 * MS, packet(10, NEXT, A))] + tail)
        reject(frames + [(first - MS, packet(11, NEXT))] + tail)
        reject(frames + tail[:1] + [(first + MS, packet(11, NEXT, A))] + tail[1:])
        reject(frames + tail + [(last + 2 * MS, packet(13, PRIOR))])
        reject(frames + [advertisement(500, B, NEW)] + tail)

    def reject(self, frames, output):
        with self.assertRaises((AssertionError, ValueError)):
            verify(frames, START, output)

    def test_ingress_after_cut_independent_of_previous_path(self):
        for high in (False, True):
            for ingress in ("A", "B"):
                for outcomes in (ALL, (False,) * 6, (False, False, True, True, True, True)):
                    with self.subTest(high=high, ingress=ingress, outcomes=outcomes):
                        frames, output = second(outcomes, high=high, ingress=ingress)
                        self.assertEqual(verify(frames, START, output), outcomes)

    def test_silent_b_from_cut_onward(self):
        frames, output = second()
        before = sorted([*frames, advertisement(419, B, NEW), advertisement(425, A, NEW)])
        self.assertEqual(verify(before, START, output), ALL)
        for stamp in (420, 425, 475):
            with self.subTest(stamp=stamp):
                self.reject(sorted([*frames, advertisement(stamp, B, NEW)]), output)
        # B's link-local source still identifies the powered-off router.
        stamp, raw = advertisement(425, B, NEW)
        self.reject(sorted([*frames, (stamp, raw[:6] + A + raw[12:])]), output)

    def test_exact_schedule_and_packet_count(self):
        frames, output = second()
        for i in range(6, len(frames)):
            with self.subTest(index=i):
                self.reject(frames[:i] + frames[i+1:], output)
                self.reject(frames[:i] + frames[i:i+1] + frames[i:], output)
                changed = frames.copy()
                changed[i] = frames[i][0] + MS, frames[i][1]
                self.reject(changed, output)
        self.reject(frames + [(START + 60000 * MS, packet(11, NEXT))], output)
        # Even when the log agrees, a reply at the next send is outside its window.
        frames[7] = frames[8][0], frames[7][1]
        self.reject(frames, output.replace("reply_ms=250", "reply_ms=10000", 1))
        frames[7] = frames[8][0] - MS, frames[7][1]
        last = output.replace("reply_ms=250", "reply_ms=9999", 1).replace("child_ms=100", "child_ms=9999", 1)
        self.assertEqual(verify(frames, START, last), ALL)

    def test_endpoints_and_echo_identity(self):
        frames, output = second()
        self.reject(frames[:4] + frames[5:], output)
        self.reject(frames[:4] + frames[4:5] + frames[4:], output)
        for index, raw in (
                (4, packet(4, PRIOR)), (6, packet(5, PRIOR)),
                (6, packet(5, NEXT, host=IPv6Address("fd33::2"))),
                (6, packet(5, NEXT, seq=1)), (6, packet(5, NEXT, hops=63)),
                (6, A + frames[6][1][6:]), (6, packet(6, NEXT)),
                (7, packet(5, NEXT, B)), (7, packet(5, PRIOR, A)),
                (7, packet(5, NEXT, A, data=b"mismatch")), (7, packet(6, NEXT, A)),
                (7, frames[7][1][:-1] + b"\xff")):
            changed = frames.copy()
            changed[index] = frames[index][0], raw
            with self.subTest(index=index, raw=raw):
                self.reject(changed, output)

    def test_log_agreement(self):
        frames, output = second()
        row = next(line for line in output.splitlines(True) if line.startswith("second id=5 "))
        for change in ("", row + row, row.replace("via=A", "via=B"),
                       row.replace("selected=A", "selected=C"), row.replace("child_ms=100", "child_ms=251"),
                       row.replace("child_ms=100", "child_ms=-1"), row.replace("retries=0", "retries=-1"),
                       row.replace("retries=0", "retries=4294967296"),
                       row.replace("reply_ms=250", "reply_ms=251"), row.replace("id=5", "id=11")):
            with self.subTest(change=change):
                self.reject(frames, output.replace(row, change))
        missing, losses = second((False, True, True, True, True, True))
        self.reject(frames, losses)
        self.reject(missing, output)
        self.reject(missing, losses.replace("child_ms=100", "child_ms=10000", 1))
        self.reject(missing, losses.replace("reply_ms=-1", "reply_ms=-2"))


if __name__ == "__main__":
    unittest.main()
