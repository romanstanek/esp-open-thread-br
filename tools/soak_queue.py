"""Validate optional ESP netif queue histories accompanying health snapshots."""

from echo_queue import DEPTH, UINT32_MAX, decode


def queue_capable(image):
    return b"\0echoqueue\0" in image and b"\0echo_queue total=%lu entries=%s\n\0" in image


def _snapshot(line):
    # The standalone decoder checks the full line, ring size and stage alphabet.
    # Its grouped summary cannot preserve interleaving or repeated sequences.
    total = decode(line)["total"]
    raw = line.partition(" entries=")[2].rstrip("\r\n")
    entries = [(int(raw[i:i+4], 16), int(raw[i+4:i+12], 16), raw[i+12])
               for i in range(0, min(total, DEPTH) * 13, 13)]
    return total, entries


def _last_tick(events, floor, uptime):
    # Find the earliest nondecreasing boot-relative times consistent with the
    # uint32 ticks. Allow uptime truncation and collection after lab health.
    for _, tick, _ in events:
        floor += (tick - floor) & UINT32_MAX
        if floor >= (uptime + 2) * 1000:
            raise ValueError("echo_queue timestamp outside poll window")
    return floor


def queue_intervals(lines, rows, image, max_gap, *, history=None):
    """Return new (sequence, tick, stage) entries in FIFO observation order.

    No reports gives None. Within a recorded run, None marks an interval
    whose new entries cannot be fully recovered. An empty list means that
    the queue observer recorded no new events during that interval.
    """
    counters, reports = [], []
    for i, line in enumerate(lines):
        if line.split(maxsplit=1)[:1] == ["ot_counters"]:
            counters.append(i)
        if "echo_queue" in line:
            reports.append((i, line))
    if not reports:
        return None
    if not queue_capable(image):
        raise ValueError("echo_queue reports disagree with image")
    if (len(rows) != len(counters) or any("unavailable" in row for row in rows)
            or [i for i, _ in reports] != [i + 1 for i in counters]):
        raise ValueError("expected exactly one echo_queue report immediately after each ot_counters")

    samples = [(row["t"], row["code"], _snapshot(line)) for row, (_, line) in zip(rows, reports)]
    if history is not None:
        history.extend(samples)
    return _intervals(samples, max_gap)


def queue_handoff_count(left, right, max_gap):
    """Count events between stages without forgetting prior timer wraps."""
    if not left or not right:
        return None
    events = _intervals(left + right, max_gap)[len(left) - 1]
    return None if events is None else len(events)


def _intervals(samples, max_gap):
    intervals = []
    uptime, _, (_, baseline) = samples[0]
    last = _last_tick(baseline, 0, uptime)
    for before, after in zip(samples, samples[1:]):
        start, code, (total, previous) = before
        end, next_code, (current, entries) = after
        delta = current - total
        if delta < 0:
            raise ValueError("echo_queue total decreased")
        # At saturation the ring still rotates. Even identical totals can
        # conceal a full overwrite, so no exact overlap can be required.
        if current != UINT32_MAX:
            retained = max(0, len(entries) - delta)
            if retained and previous[-retained:] != entries[:retained]:
                raise ValueError("echo_queue retained history changed")
        if (current == UINT32_MAX or code != next_code
                or not 0 < end - start <= max_gap):
            last = _last_tick(entries, 0, end)
            intervals.append(None)
        else:
            new = entries[retained:]
            last = _last_tick(new, max(last, start * 1000), end)
            intervals.append(new if delta <= DEPTH else None)
    return intervals
