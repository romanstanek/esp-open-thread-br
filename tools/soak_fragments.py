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


def fragment_intervals(lines, rows, image, max_gap):
    """Return FIFO tuples of new Events, or None for an unknown interval.

    No reports at all returns None. An empty tuple is a covered interval
    with no qualifying timeout, not proof of successful packet delivery.
    """
    reports = [(i, line) for i, line in enumerate(lines) if "frag_timeout" in line]
    if not reports:
        return None
    if not capable(image):
        raise ValueError("fragment timeout reports disagree with image")
    # When present, the queue report must itself be valid, complete and
    # immediately adjacent to every health snapshot.
    step = 1 if queue_intervals(lines, rows, image, max_gap) is None else 2
    expected = [i + step for i, line in enumerate(lines) if line.split(maxsplit=1)[:1] == ["ot_counters"]]
    if (len(rows) != len(expected) or any("unavailable" in row for row in rows)
            or [i for i, _ in reports] != expected):
        raise ValueError("expected one fragment timeout report after each health snapshot")

    previous = decode(reports[0][1])
    last = _last_tick(previous.entries, 0, rows[0]["t"])
    intervals = []
    for i, (_, line) in enumerate(reports[1:]):
        before, after = rows[i], rows[i+1]
        current = decode(line)
        count = current.total - previous.total
        if count < 0:
            raise ValueError("fragment timeout total decreased")
        # Check every knowable overlap, even across a gap. At saturation
        # the ring can keep rotating without any visible count increase.
        complete = current.total != UINT32_MAX and count <= DEPTH
        new = delta(previous, current) if complete else None
        if (current.total == UINT32_MAX or before["code"] != after["code"]
                or not 0 < after["t"] - before["t"] <= max_gap):
            last = _last_tick(current.entries, 0, after["t"])
            intervals.append(None)
        else:
            # An overwritten ring still consists entirely of new events.
            visible = current.entries if new is None else new
            last = _last_tick(visible, max(last, before["t"] * 1000), after["t"])
            intervals.append(new)
        previous = current
    return intervals
