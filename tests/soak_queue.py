"""Synthetic echo queue snapshots interleaved with saved console health polls."""
from pathlib import Path
import sys
import unittest

from soak_fixtures import record

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from endurance import snapshots
from soak_queue import queue_handoff_count, queue_intervals


COMMAND = b"\0echoqueue\0"
FORMAT = b"\0echo_queue total=%lu entries=%s\n\0"
IMAGE = COMMAND + FORMAT


def poll(t, events=(), total=None):
    text = record("mp10", 1, uptime_s=t)
    if events is None:
        return text
    entries = "".join(f"{seq:04x}{tick:08x}{stage}" for seq, tick, stage in events[-32:])
    count = len(events) if total is None else total
    return text + f"echo_queue total={count} entries={entries or '-'}\n"


def parse(text, image=IMAGE):
    lines = text.splitlines()
    return queue_intervals(lines, list(snapshots(lines)), image, 300)


class QueueIntervals(unittest.TestCase):
    def test_wrap_and_retained_baseline(self):
        start = (1 << 32) // 1000
        baseline = [(65535, 0xfffff000, "w")]
        new = [(65535, 0xffffffff, "q"), (0, 0, "e"), (0, 0, "q")]
        text = ("open-br> lab health\n" + poll(start, baseline) +
                "open-br> lab health\n" + poll(start+300, baseline+new) +
                poll(start+600, baseline+new))
        self.assertEqual(parse(text), [new, []])

    def test_gap_coverage(self):
        def stage(text):
            history = []
            lines = text.splitlines()
            queue_intervals(lines, list(snapshots(lines)), IMAGE, 330, history=history)
            return history

        old = [(7, 10000, "w")]
        left = stage(poll(100, old))
        self.assertEqual(queue_handoff_count(left, stage(poll(430, old)), 330), 0)
        for right in (None, stage(poll(431, old)), stage(poll(400, [(8, 110000, "q")]*32, 34)),
                      stage(poll(400, [(8, 110000, "q")]*32, 2**32-1))):
            self.assertIsNone(queue_handoff_count(left, right, 330))
        for events in ([], [(7, 10000, "q")], old+[(8, 99999, "q")]):
            with self.assertRaises(ValueError):
                queue_handoff_count(left, stage(poll(400, events)), 330)

    def test_rotation_and_overwrite(self):
        events = [(i, 100000+i, "f") for i in range(32)] + [(32, 400000, "f")]
        later = [(33, 401000, "w")]
        self.assertEqual(parse(poll(100) + poll(400, events[:32]) + poll(700, events+later)),
                         [events[:32], events[32:]+later])
        self.assertEqual(parse(poll(100) + poll(400, events) + poll(700, events+later)),
                         [None, later])

    def test_saturation_and_discontinuity(self):
        full = [(i, 1000+i, "f") for i in range(32)]
        saturated = 2**32 - 1
        self.assertEqual(parse(poll(100, full, saturated-1) +
                               poll(400, full+[(32, 200000, "e")], saturated) +
                               poll(700, full+[(32, 200000, "e"), (32, 450000, "q")], saturated)),
                         [None, None])
        self.assertEqual(parse(poll(100) + poll(1) + poll(302) + poll(602)), [None, None, []])
        rebooted = poll(400).replace("reset=poweron reset_code=1", "reset=sw reset_code=3")
        self.assertEqual(parse(poll(100) + rebooted), [None])
        for reset in (poll(1), rebooted):
            with self.assertRaisesRegex(ValueError, "total decreased"):
                parse(poll(100, full) + reset)

    def test_retained_continuity(self):
        events = [(i, 1000+i, "f") for i in range(32)]
        rotated = events[1:] + [(32, 150000, "w")]
        first = poll(100, events)
        self.assertEqual(parse(first + poll(400, rotated, 33)), [[rotated[-1]]])
        for last in (poll(400, events[:-1]), poll(400, events[:-1]+[(31, 1031, "a")]),
                     poll(400, events, 33), poll(401, events, 33),
                     poll(400, [(1, 1002, "f")] + rotated[1:], 33)):
            with self.subTest(last=last[-50:]), self.assertRaises(ValueError):
                parse(first + last)

    def test_tick_bounds(self):
        def interval(*ticks):
            return parse(poll(100) + poll(400, [(i, tick, "f") for i, tick in enumerate(ticks)]))
        self.assertEqual(interval(100000, 401999), [[(0, 100000, "f"), (1, 401999, "f")]])
        for ticks in ((99999,), (402000,), (100001, 100000)):
            with self.subTest(ticks=ticks), self.assertRaises(ValueError):
                interval(*ticks)
        with self.assertRaises(ValueError):
            parse(poll(100, [(1, 102000, "e")]) + poll(400, [(1, 102000, "e")]))
        baseline = [(1, 101000, "e")]
        with self.assertRaises(ValueError):
            parse(poll(100, baseline) + poll(400, baseline + [(1, 100999, "q")]))

    def test_absent_and_unsupported(self):
        plain = poll(100, None) + poll(400, None)
        for image in (b"", IMAGE):
            self.assertIsNone(parse(plain, image))
        for image in (b"", COMMAND, FORMAT):
            with self.subTest(image=image), self.assertRaises(ValueError):
                parse(poll(100) + poll(400), image)
        self.assertEqual(parse(poll(100) + poll(400)), [[]])

    def test_incomplete_or_misplaced(self):
        empty = "echo_queue total=0 entries=-\n"
        unavailable = (poll(400, None).partition("ot_buffers")[0] +
                       "ot_status state=unavailable reason=lock_timeout sample_s=400\n")
        for text in (poll(100, None) + poll(400), poll(100) + poll(400, None),
                     poll(100) + unavailable, poll(100) + unavailable + empty,
                     empty + poll(100) + poll(400), poll(100) + empty + poll(400),
                     poll(100, None) + "other\n" + empty + poll(400)):
            with self.subTest(text=text[-80:]), self.assertRaises(ValueError):
                parse(text)

    def test_malformed(self):
        text = poll(100) + poll(400, [(15, 100000, "e")])
        for bad in ("000F000186a0e", "000f000186a0z", "-", "000f000186a0", "000f000186a0e extra"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse(text.replace("000f000186a0e", bad))


if __name__ == "__main__":
    unittest.main()
