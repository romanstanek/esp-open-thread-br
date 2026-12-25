"""Offline health replay with synthetic fragment-timeout and echo queue rings."""
from pathlib import Path
import sys
import unittest

from soak_fixtures import record

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from endurance import snapshots
from frag_timeouts import Event, UINT32_MAX
from soak_fragments import fragment_intervals, handoff_count


COMMAND = b"\0fragtimeouts\0"
FORMAT = b"\0frag_timeouts total=%lu entries=%s\n\0"
QUEUE = b"\0echoqueue\0echo_queue total=%lu entries=%s\n\0"
IMAGE = COMMAND + FORMAT + QUEUE
EMPTY = "frag_timeouts total=0 entries=-\n"
Q = "echo_queue total=0 entries=-\n"


def event(ms, seq=0):
    return Event("p" if seq % 2 else "r", ms, 123, seq, seq + 1, 112)


def poll(t, events=(), total=None, queue=False):
    text = record("mp10", 1, uptime_s=t) + (Q if queue else "")
    if events is None:
        return text
    raw = "".join(f"{e.kind}{e.boot_ms:08x}{e.identifier:04x}{e.seq:04x}{e.tag:04x}{e.offset:04x}"
                  for e in events[-8:])
    count = len(events) if total is None else total
    return text + f"frag_timeouts total={count} entries={raw or '-'}\n"


def parse(text, image=IMAGE):
    lines = text.splitlines()
    return fragment_intervals(lines, list(snapshots(lines)), image, 300)


class FragmentIntervals(unittest.TestCase):
    def test_wrap_and_both_layouts(self):
        start = UINT32_MAX // 1000
        baseline = (event(UINT32_MAX - 4000),)
        new = (event(UINT32_MAX, 1), event(0, 2), event(0, 3))
        for queue in (False, True):
            text = ("open-br> lab health\n" + poll(start, baseline, queue=queue)
                    + "open-br> lab status\n" + poll(start+300, baseline+new, queue=queue)
                    + poll(start+600, baseline+new, queue=queue))
            self.assertEqual(parse(text), [new, ()])

    def test_handoff_history(self):
        def stage(t, entries, total=None):
            lines = poll(t, entries, total).splitlines()
            history = []
            fragment_intervals(lines, list(snapshots(lines)), IMAGE, 330, history=history)
            return history

        start = UINT32_MAX // 1000
        baseline = (event(UINT32_MAX),)
        left = stage(start, baseline)
        self.assertEqual(handoff_count(left, stage(start+300, baseline), 330), 0)
        self.assertEqual(handoff_count(left, stage(start+300, baseline+(event(0),)), 330), 1)
        for right in (stage(start+300, (event(0),)), stage(start+300, (event(UINT32_MAX-1),)*8, 9)):
            with self.assertRaises(ValueError):
                handoff_count(left, right, 330)
        for right in (None, stage(start+331, baseline), stage(start+300, (event(0),)*8, 10),
                      stage(start+300, (event(0),)*8, UINT32_MAX)):
            self.assertIsNone(handoff_count(left, right, 330))

    def test_rotation_and_overwrite(self):
        events = tuple(event(100000+i, i) for i in range(9))
        later = (event(400000, 9),)
        for count in (8, 9):
            history = events[:count]
            text = poll(100) + poll(400, history) + poll(700, history+later)
            self.assertEqual(parse(text), [history if count == 8 else None, later])
        with self.assertRaises(ValueError):
            parse(poll(100) + poll(400, (event(99999),)*9))

    def test_discontinuity(self):
        reboot = poll(400).replace("reset=poweron reset_code=1", "reset=sw reset_code=3")
        self.assertEqual(parse(poll(100) + reboot), [None])
        self.assertEqual(parse(poll(100) + poll(1) + poll(302) + poll(602)), [None, None, ()])
        for reset in (reboot, poll(400), poll(1)):
            with self.assertRaisesRegex(ValueError, "decreased"):
                parse(poll(100, [event(1000)]) + reset)
        full = tuple(event(1000+i, i) for i in range(8))
        self.assertEqual(parse(poll(100, full, UINT32_MAX-1)
                               + poll(400, full[1:] + (event(200000),), UINT32_MAX)
                               + poll(700, (event(410000),)*8, UINT32_MAX)), [None, None])

    def test_overlap(self):
        full = tuple(event(1000+i, i) for i in range(8))
        rotated = full[1:] + (event(200000),)
        start = poll(100, full)
        self.assertEqual(parse(start + poll(400, rotated, 9)), [(rotated[-1],)])
        for t in (400, 401):
            for row in (poll(t, rotated, 8), poll(t, full, 9),
                        poll(t, (event(1001, 2),) + rotated[1:], 9)):
                with self.assertRaises(ValueError):
                    parse(start + row)

    def test_clock_bounds(self):
        new = (event(100000), event(401999))
        self.assertEqual(parse(poll(100) + poll(400, new)), [new])
        for ticks in ((99999,), (402000,), (100001, 100000)):
            with self.assertRaises(ValueError):
                parse(poll(100) + poll(400, [event(t) for t in ticks]))
        with self.assertRaises(ValueError):
            parse(poll(100, [event(102000)]))
        with self.assertRaises(ValueError):
            parse(poll(100, [event(101000)]) + poll(400, [event(101000), event(100999)]))

    def test_absent_or_unsupported(self):
        self.assertIsNone(parse(poll(100, None) + poll(400, None), b""))
        self.assertIsNone(parse(poll(100, None, queue=True)))
        self.assertEqual(parse(poll(100) + poll(400), COMMAND + FORMAT), [()])
        for image in (b"", COMMAND, FORMAT, QUEUE):
            with self.assertRaises(ValueError):
                parse(poll(100) + poll(400), image)
        with self.assertRaises(ValueError):
            parse(poll(100, queue=True), COMMAND + FORMAT)

    def test_required_placement(self):
        unavailable = (poll(400, None).partition("ot_buffers")[0]
                       + "ot_status state=unavailable reason=lock_timeout sample_s=400\n")
        for text in (poll(100, None) + poll(400), poll(100) + poll(400, None),
                     poll(100) + unavailable, poll(100) + unavailable + EMPTY,
                     EMPTY + poll(100), poll(100) + EMPTY, poll(100, None) + "other\n" + EMPTY,
                     poll(100) + poll(400, queue=True), poll(100) + Q,
                     poll(100, None) + Q + Q + EMPTY, poll(100, None) + Q + "other\n" + EMPTY,
                     poll(100, None) + Q.replace("total=0", "total=1") + EMPTY):
            with self.subTest(tail=text[-80:]), self.assertRaises(ValueError):
                parse(text)

    def test_corrupt_report(self):
        text = poll(100) + poll(400, [event(150000)])
        for bad in ("frag_timeouts", "frag_timeouts total=1 entries=-",
                    "frag_timeouts total=0 entries=- extra", "prefix " + EMPTY):
            with self.assertRaises(ValueError):
                parse(text.replace(EMPTY, bad.rstrip() + "\n"))
        with self.assertRaises(ValueError):
            parse(text.replace("0070\n", "0071\n"))


if __name__ == "__main__":
    unittest.main()
