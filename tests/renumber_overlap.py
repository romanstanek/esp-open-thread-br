"""Check Nexus Ethernet RIOs when A powers up during B's OLD countdown."""
from ipaddress import IPv6Address

from renumber_cut_nexus import MACS, ROUTERS, SECOND
from renumber_cut import sampler
from withdrawal_wire import ALL_NODES, ALL_NODES_MAC, direct_ra

A, B = (bytes.fromhex(mac.replace(":", "")) for mac in MACS)


def overlap(frames, old, new, cut, power, enable, high, *, observed_low=None):
    """Return winning RIOs, loser low/zero times and last positive deadline in ns."""
    assert old != new and cut < power < enable
    winner, losing = (old, new) if high else (new, old)
    baseline, first, low, zero = {}, {}, {}, {}
    last_positive = {}
    new_seen = False
    previous = -1
    for stamp, frame in frames:
        assert previous <= stamp
        previous = stamp
        source = frame[6:12]
        if cut <= stamp < power:
            assert source != A and frame[22:38] != ROUTERS[0].packed
        if frame[12:14] != b"\x86\xdd" or not direct_ra(frame[14:]):
            continue
        assert source in (A, B) and (source != A or stamp < cut or stamp >= enable)
        assert frame[:6] == ALL_NODES_MAC and frame[38:54] == ALL_NODES
        assert IPv6Address(frame[22:38]) == ROUTERS[int(source == B)]
        for prefix in (old, new):
            matches = list(sampler["routes"](frame, prefix, check_source=True, with_preference=True))
            if not matches:
                continue
            assert len(matches) == 1
            _, life, preference = matches[0]
            assert life < 0xffffffff
            if stamp < cut:
                assert prefix == old and life > 300
                baseline[source] = stamp + life * SECOND
                continue

            if life > 300:
                if prefix == new and stamp < power:
                    new_seen = True
                if prefix == winner and stamp >= enable:
                    first.setdefault(source, stamp)
                else:
                    # B can still refresh OLD before deprecation, or NEW
                    # before the high-preference router reclaims OLD.
                    assert source == B and prefix not in low
                continue

            assert source == B and preference == -1
            if prefix == old:
                assert not (high and B in first)
            else:
                assert high and stamp >= enable
            if life:
                assert prefix not in zero
                start = low.setdefault(prefix, stamp)
                assert 299 * SECOND < stamp - start + life * SECOND <= 300 * SECOND
                last_positive[prefix] = stamp + life * SECOND
            else:
                # A periodic RA can round down to zero just before expiry.
                assert prefix in low and stamp >= low[prefix] + 299 * SECOND
                zero.setdefault(prefix, stamp)

    assert set(baseline) == {A, B} and min(baseline.values()) > cut
    assert new_seen and old in low and low[old] < power < enable < low[old] + 300 * SECOND
    if observed_low is not None:
        assert low[old] == observed_low
    assert set(first) == {A, B} and set(zero) == {losing}
    if high:
        assert max(first.values()) < low[old] + 300 * SECOND
    else:
        assert enable < zero[old]
    assert zero[losing] - low[losing] <= 310 * SECOND
    return first, low[losing], zero[losing], last_positive[losing]
