"""Echo sequence and timing helpers shared by the host simulations."""


def bracket(trace, seq, max_gap):
    """Elapsed local ticks only. Reject duplicates and out-of-order anchors."""
    indices = []
    for wanted in ((seq - 1) % 65536, seq, (seq + 1) % 65536):
        matches = [i for i, (number, _) in enumerate(trace) if number == wanted]
        if len(matches) != 1:
            return None
        indices.append(matches[0])
    a, b, c = indices
    if not a < b < c:
        return None
    start, middle, end = (trace[i][1] for i in indices)
    elapsed = (middle - start) % (1 << 32)
    span = (end - start) % (1 << 32)
    if 0 < elapsed < span <= max_gap * 1000:
        return elapsed, span
    return None


def relative_delay(request, reply, seq, max_gap):
    """Interpolate reply time between adjacent successes on independent clocks."""
    remote = bracket(request, seq, max_gap)
    local = bracket(reply, seq, max_gap)
    if remote is None or local is None:
        return None
    elapsed, span = remote
    received, duration = local
    # The successful rounds on either side occupy 30 s slots starting
    # 60 s apart. Their two measured spans can differ by at most one
    # successful CLI RTT (1.3 s), apart from clock error. Allow two
    # seconds of slack as in poll_ticks. Never scale arbitrary spans.
    if not (28000 <= span <= 92000 and 28000 <= duration <= 92000
            and abs(span - duration) <= 3300):
        return None
    return dict(request_offset_ms=elapsed, request_span_ms=span,
                reply_offset_ms=received, reply_span_ms=duration,
                return_excess_ms=round(received - elapsed * duration / span, 1))


def matching_sequences(requests, replies, seq, position, count, pattern):
    """Verify the entire affected stream, even when unrelated traffic preserves totals."""
    expected = [(seq - position + j) % 65536 for j in range(count)]
    successful = expected[:position] + expected[position+1:]
    incoming = expected if pattern == "reply" else successful
    # A single-probe interval may have no new callbacks. Its retained
    # history still contains previous polls, so avoid a [-0:] slice.
    return ((not incoming or list(requests[-len(incoming):]) == incoming)
            and (not successful or list(replies[-len(successful):]) == successful))
