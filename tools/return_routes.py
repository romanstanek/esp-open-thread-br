"""Check both shared OMR advertisements on an isolated power-return tap.

MACs are host, returning A, survivor B. Link-local addresses are A, B.
The caller separately validates the complete echo train and power marker.
The first returned timestamp is private. The report uses relative times only.
"""
from power_routes import _coverage, route_observations


def verify_routes(stream, host, peer, macs, routers, return_ns):
    """Return (first A positive RIO in Unix ns, anonymous coverage report)."""
    first, last, a, b, a_na, b_na = route_observations(
        stream, host, peer, macs, routers, return_ns, returning=True)
    if not a or a[0][0] >= last:
        raise ValueError("missing returning gateway advertisement before final reply")
    positive = a[0][0]

    def coverage(gateway, start, marker):
        result = _coverage(gateway, start, marker, last)
        count = result["advertisements"]
        summary = dict(advertisements=count, remaining_at_last_reply_ns=gateway[count-1][1] - last)
        if gateway is b:
            summary["remaining_at_return_ns"] = result["remaining_at_cut_ns"]
        return summary

    # _coverage needs a live advertisement strictly before its start.
    # A's first positive defines the start, so check from the next nanosecond.
    return positive, dict(returning=coverage(a, positive + 1, last),
                          survivor=coverage(b, first, return_ns),
                          first_positive_after_return_ns=positive - return_ns,
                          neighbor_advertisements=dict(returning=a_na, survivor=b_na))
