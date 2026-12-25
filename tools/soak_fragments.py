"""Validate optional 1280-byte echo reassembly timeout histories in health logs."""

from frag_timeouts import DEPTH, UINT32_MAX, capable, decode, delta
from soak_queue import queue_intervals


def _last_tick(events, floor, uptime):
    # Reconstruct the earliest nondecreasing timeline compatible with the
    # wrapping timer, truncated uptime and reports read just after health.
    for event in events:
        floor += (event.boot_ms - floor) & UINT32_MAX
        if floor >= (uptime + 2) * 1000:
            raise ValueError("fragment timeout timestamp outside poll window")
    return floor


def fragment_intervals(lines, rows, image, max_gap, *, history=None, queue_history=None):
    """Return FIFO tuples of new Events, or None for an unknown interval.

    No reports at all returns None. An empty tuple is a covered interval
    with no qualifying timeout, not proof of successful packet delivery.
    """
    queues = queue_intervals(lines, rows, image, max_gap, history=queue_history)
    reports = [(i, line) for i, line in enumerate(lines) if "frag_timeout" in line]
    if not reports:
        return None
    if not capable(image):
        raise ValueError("fragment timeout reports disagree with image")
    # When present, the queue report must itself be valid, complete and
    # immediately adjacent to every health snapshot.
    step = 1 if queues is None else 2
    expected = [i + step for i, line in enumerate(lines) if line.split(maxsplit=1)[:1] == ["ot_counters"]]
    if (len(rows) != len(expected) or any("unavailable" in row for row in rows)
            or [i for i, _ in reports] != expected):
        raise ValueError("expected one fragment timeout report after each health snapshot")

    samples = [(row["t"], row["code"], decode(line))
               for row, (_, line) in zip(rows, reports)]
    if history is not None:
        history.extend(samples)
    return _intervals(samples, max_gap)


def handoff_count(left, right, max_gap):
    """Replay both stages so a wrapping clock retains its lower bound."""
    if not left or not right:
        return None
    events = _intervals(left + right, max_gap)[len(left) - 1]
    return None if events is None else len(events)


def _intervals(samples, max_gap):
    uptime, _, previous = samples[0]
    last = _last_tick(previous.entries, 0, uptime)
    intervals = []
    for (start, code, previous), (end, next_code, current) in zip(samples, samples[1:]):
        count = current.total - previous.total
        if count < 0:
            raise ValueError("fragment timeout total decreased")
        # Check every knowable overlap, even across a gap. At saturation
        # the ring can keep rotating without any visible count increase.
        complete = current.total != UINT32_MAX and count <= DEPTH
        new = delta(previous, current) if complete else None
        if (current.total == UINT32_MAX or code != next_code
                or not 0 < end - start <= max_gap):
            last = _last_tick(current.entries, 0, end)
            intervals.append(None)
        else:
            # An overwritten ring still consists entirely of new events.
            visible = current.entries if new is None else new
            last = _last_tick(visible, max(last, start * 1000), end)
            intervals.append(new)
    return intervals
