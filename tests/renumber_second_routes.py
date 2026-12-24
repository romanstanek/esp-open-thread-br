"""Verify Ethernet route lifetimes after the restored A loses its partner B."""
from ipaddress import IPv6Address

from renumber_cut_nexus import ROUTERS, SECOND
from renumber_cut import sampler
from renumber_overlap import A, B
from withdrawal_wire import ALL_NODES, ALL_NODES_MAC, direct_ra


def verify_routes(frames, start, old, new, automatic):
    """Return absolute Nexus times in ns, without inferring a host route."""
    assert old != new and old.prefixlen == new.prefixlen == 64
    winner = new if automatic else old
    baseline = {}
    first = last = low = zero = None
    old_expiry = None
    reply_end = start + 2120 * SECOND
    previous = -1
    for stamp, frame in frames:
        assert previous <= stamp and len(frame) >= 14
        previous = stamp
        source = frame[6:12]
        if stamp >= start:
            assert source != B and frame[22:38] != ROUTERS[1].packed
        if frame[12:14] != b"\x86\xdd" or not direct_ra(frame[14:]):
            continue
        assert source in (A, B) and IPv6Address(frame[22:38]) == ROUTERS[int(source == B)]
        assert frame[:6] == ALL_NODES_MAC and frame[38:54] == ALL_NODES
        for prefix in (old, new):
            matches = list(sampler["routes"](frame, prefix, check_source=True, with_preference=True))
            if not matches:
                continue
            assert len(matches) == 1
            _, life, preference = matches[0]
            assert life < 0xffffffff
            if stamp < start:
                # The earlier cut can change the winner. Retain each
                # sender's latest advertisement for the restored prefix.
                if prefix == winner:
                    baseline[source] = stamp, life
                    if source == A and prefix == old:
                        old_expiry = stamp + life * SECOND
                continue
            if prefix == old:
                assert life > 300
                # High preference keeps A's pre-cut OLD route. Automatic
                # starts this continuity check at the first recovered OLD.
                # Each new lifetime replaces the previous one, even if shorter.
                if stamp < reply_end:
                    assert old_expiry is None or stamp < old_expiry
                    old_expiry = stamp + life * SECOND
                # Keep checking the capture tail for contradictions, but
                # only credit advertisements inside the observation window.
                if stamp < start + 2100 * SECOND:
                    if first is None:
                        first = stamp
                    last = stamp
                continue

            # Only automatic mode initially depends on B's NEW prefix.
            assert automatic
            if life > 300:
                assert first is None and low is None
                continue
            assert preference == -1
            if life:
                assert zero is None
                if low is None:
                    low = stamp
                assert 299 * SECOND < stamp - low + life * SECOND <= 300 * SECOND
            else:
                # The last subsecond can be rounded down to zero.
                assert low is not None and stamp >= low + 299 * SECOND
                if zero is None:
                    zero = stamp

    assert set(baseline) == {A, B}
    assert all(life > 300 and stamp + life * SECOND > start for stamp, life in baseline.values())
    deadline = baseline[B][0] + baseline[B][1] * SECOND
    assert first is not None and deadline < last
    assert old_expiry >= reply_end  # The final reply window is half-open.
    if automatic:
        assert zero is not None and zero - low <= 310 * SECOND
        assert first <= zero
    return dict(deadline=deadline, old=first, low=low, zero=zero, last=last)
