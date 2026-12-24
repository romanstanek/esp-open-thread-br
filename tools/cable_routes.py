"""Check shared OMR advertisements across an Ethernet cable pull and reconnect.

MACs are host, pulled A, survivor B. Link-local addresses are A, B.
The caller separately timestamps carrier edges. Both returned
timestamps are private. The report uses relative times only.
"""
from power_routes import _coverage, route_observations


def verify_routes(stream, host, peer, macs, routers, down_ns, up_ns, uncertainty_ns=0):
    """Require the survivor throughout, and A before loss and again after a fresh RIO."""
    first, last, pulled, survivor, a_na, b_na = route_observations(
        stream, host, peer, macs, routers, down_ns, returning=False,
        reconnect_ns=up_ns, uncertainty_ns=uncertainty_ns)
    restored = [(stamp, deadline) for stamp, deadline in pulled if stamp > up_ns]
    if not restored or restored[0][0] >= last:
        raise ValueError("missing returning gateway advertisement before final reply")
    fresh = restored[0][0]
    before = _coverage(pulled, first, down_ns, down_ns + uncertainty_ns)
    through = _coverage(survivor, first, down_ns, last)
    after = _coverage(restored, fresh + 1, last, last)
    return first, fresh, dict(
        pulled=dict(advertisements=before["advertisements"],
                    remaining_at_down_ns=before["remaining_at_cut_ns"]),
        survivor=dict(advertisements=through["advertisements"],
                      remaining_at_down_ns=through["remaining_at_cut_ns"],
                      remaining_at_last_reply_ns=survivor[through["advertisements"]-1][1]-last),
        restored=dict(advertisements=after["advertisements"],
                      remaining_at_last_reply_ns=restored[after["advertisements"]-1][1]-last),
        neighbor_advertisements=dict(pulled=a_na, survivor=b_na))
