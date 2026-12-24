"""Replay wired echoes after B loses power in the Nexus return trial."""
from ipaddress import IPv6Address
import re

from renumber_cut_nexus import MS, ROUTERS, SECOND
from renumber_wired import A, B, LAN
from echo_endpoints import require_routed_pair
from leader_wire import decode_echo


def _echoes(frames, start):
    """Bind both observation windows to the last pre-cut LAN request."""
    host = peer = None
    previous = -1
    for stamp, frame in frames:
        assert previous <= stamp and len(frame) >= 14
        previous = stamp
        dst_mac, src_mac = frame[:6], frame[6:12]
        if stamp >= start:
            assert src_mac != B
        if frame[12:14] != b"\x86\xdd":
            continue
        ip = frame[14:]
        assert len(ip) >= 40 and ip[0] >> 4 == 6
        src, dst = IPv6Address(ip[8:24]), IPv6Address(ip[24:40])
        if stamp >= start:
            assert src != ROUTERS[1]
        if ip[6] != 58 or ip[40:41] not in (b"\x80", b"\x81"):
            continue
        request = ip[40] == 128
        if stamp < start:
            # Anchor to the last preferred peer from the preceding trial.
            if src_mac == LAN and request:
                ident, seq, data = decode_echo(ip, True)
                assert 1 <= ident <= 4 and host is None
                if ident == 4:
                    assert dst_mac == b"\xff" * 6 and ip[7] == 64 and seq == 0 and len(data) == 8
                    require_routed_pair(src, dst)
                    host, peer = src, dst
            continue
        assert host is not None
        if LAN not in (src_mac, dst_mac) and host not in (src, dst):
            continue  # Independent Thread leader echoes can also appear on the tap.
        ident, seq, data = decode_echo(ip, request)
        assert seq == 0 and len(data) == 8
        if request:
            # Nexus records broadcast before the hook selects ingress A.
            assert src_mac == LAN and dst_mac == b"\xff" * 6 and ip[7] == 64 and src == host
        else:
            assert src_mac == A and dst_mac == LAN and dst == host
        yield stamp, host, peer, ident, request, dst if request else src, data


def verify(frames, start, output):
    """Return observed replies in probe order. The first cut is checked separately."""
    rows = [line for line in output.splitlines() if line.startswith("second id=")]
    assert len(rows) == 6
    delays = []
    for stamp, _, peer, ident, request, target, data in _echoes(frames, start):
        assert 5 <= ident <= 10 and target == peer
        sent = start + (ident - 5) * 10 * SECOND
        if request:
            assert ident == 5 + len(delays) and stamp == sent
            payload = data
            delays.append(-1)
        else:
            assert ident == 4 + len(delays) and delays[-1] == -1 and data == payload
            assert sent <= stamp < sent + 10 * SECOND
            delays[-1] = (stamp - sent) // MS

    assert len(delays) == len(rows)
    for ident, (row, delay) in enumerate(zip(rows, delays), 5):
        match = re.fullmatch(rf"second id={ident} via=A selected=[AB] child_ms=([0-9]+) "
                             rf"retries=([0-9]+) reply_ms={delay}", row)
        assert match
        child, retries = map(int, match.groups())
        assert child < 10000 and retries < 2**32 and (delay == -1 or child <= delay)
    return tuple(delay >= 0 for delay in delays)


def verify_final(frames, start, old_peer, new_peer):
    """Check LAN silence after the six-probe window and return the last RTT in ms."""
    assert old_peer.packed[:8] != new_peer.packed[:8]
    expected = [(11, True, new_peer), (12, True, old_peer), (12, False, old_peer)]
    count = 0
    for stamp, host, peer, ident, request, target, data in _echoes(frames, start):
        if stamp < start + 60 * SECOND:
            continue  # The preceding six probes are verified independently.
        assert peer in (old_peer, new_peer)
        assert count < len(expected) and (ident, request, target) == expected[count]
        count += 1
        if request:
            require_routed_pair(host, target)
            assert stamp == start + (2100 if ident == 11 else 2110) * SECOND
            sent, payload = stamp, data
        else:
            assert sent <= stamp < start + 2120 * SECOND and data == payload
            delay = (stamp - sent) // MS
    assert count == len(expected)
    return delay


def verify_gap(frames, control, start, deprecated, new_peer, output):
    """Check the separate trial triggered by a gap in the unprobed control."""
    (request,) = [row for row in _echoes(frames, start) if row[0] >= start + 60 * SECOND]
    return _gap(frames, control, start, deprecated, new_peer, output, request)


def _gap(frames, control, start, deprecated, new_peer, output, request):
    sent = start + deprecated * MS
    assert [(t, f) for t, f in frames if t < sent] == [(t, f) for t, f in control if t < sent]
    stamp, _, peer, ident, outbound, target, _ = request
    assert stamp == sent and target == peer == new_peer and outbound and ident == 11
    (state,) = re.findall(rf"^gap start_ms={deprecated} installed=([01]) old=([01]) new=0$", output, re.M)
    assert state[0] == state[1]
    assert [line for line in output.splitlines() if line.startswith("wired id=11 ")] == [
        "wired id=11 via=A attempted=1 accepted=0 return=- emitted=0 delay=0"]
    (result,) = re.findall(r"^gap preferred_ms=(\d+) thread_ms=(\d+)$", output, re.M)
    preferred, delay = map(int, result)
    assert deprecated + delay < preferred <= deprecated + 10000
    return preferred, delay, int(state[0])


def verify_retry(frames, control, start, deprecated, new_peer, old_peer, output, delayed):
    """Match the rejected NEW probe and the subsequent OLD retry to gateway readiness."""
    assert old_peer.packed[:8] != new_peer.packed[:8]
    (row,) = [line for line in output.splitlines() if line.startswith("retry installed_ms=")]
    match = re.fullmatch(r"retry installed_ms=(\d+) registered_ms=(\d+) sent_ms=(\d+) "
                         rf"child_ms=(\d+) delayed={int(delayed)}", row)
    assert match
    installed, registered, sent, child = map(int, match.groups())
    stamp = start + sent * MS
    preferred, thread, installed_old = verify_gap(
        [(t, f) for t, f in frames if t < stamp], control, start, deprecated, new_peer, output)
    assert installed >= deprecated and (installed == deprecated) == bool(installed_old)
    assert registered >= deprecated
    assert sent == max(installed, registered, preferred, deprecated + 10000 if delayed else 0)
    assert sent <= deprecated + 20000

    request, reply = [row for row in _echoes(frames, start) if row[0] >= stamp]
    rtt = _retry_rtt(request, reply, stamp, old_peer, output)
    assert sent <= child <= sent + rtt
    return dict(preferred_ms=preferred, thread_ms=thread, installed_old=installed_old,
                installed_ms=installed, registered_ms=registered, sent_ms=sent,
                child_ms=child, reply_ms=sent + rtt)


def _retry_rtt(request, reply, stamp, old_peer, output, ident=12):
    require_routed_pair(request[1], old_peer)
    assert request[0] == stamp and request[3:6] == (ident, True, old_peer)
    lines = [line for line in output.splitlines() if line.startswith(f"wired id={ident} ")]
    if reply is None:
        assert not lines
        return None
    assert reply[3:6] == (ident, False, old_peer) and reply[6] == request[6]
    assert stamp <= reply[0] < stamp + 10 * SECOND
    rtt = (reply[0] - stamp) // MS
    assert lines == [f"wired id={ident} via=A attempted=1 accepted=1 return=A emitted=1 delay={rtt}"]
    return rtt


def verify_trigger(frames, control, start, deprecated, new_peer, old_peer, output, rio, hold=0):
    """Check one OLD retry triggered by the first positive OLD advertisement from A."""
    assert hold in (0, 5000)
    assert old_peer.packed[:8] != new_peer.packed[:8]
    # Both requests may be sent on the same tick. Preserve capture order.
    gap, request, *replies = [row for row in _echoes(frames, start) if row[0] >= start + 60 * SECOND]
    preferred_ms, _, installed = _gap(frames, control, start, deprecated, new_peer, output, gap)
    result = _trigger(request, replies, start, old_peer, output, rio, hold, 12)
    sent = result["sent_ms"]
    assert deprecated <= sent <= deprecated + 20000
    assert result["preferred"] == int(preferred_ms <= sent)
    assert sent > deprecated or installed
    return result


def verify_poll(frames, start, old_peer, output, rio, hold):
    """Check the independent OLD probe without a preceding gap request."""
    assert hold in (0, 1000, 5000, 8000, 10000)
    request, *replies = [row for row in _echoes(frames, start) if row[0] >= start + 60 * SECOND]
    assert request[2].packed[:8] != old_peer.packed[:8]
    assert not any(line.startswith(("gap ", "wired id=12 ")) for line in output.splitlines())
    return _trigger(request, replies, start, old_peer, output, rio, hold, 11)


def verify_bounded(frames, start, old_peer, output, rio, third=False):
    """Retry OLD every ten seconds until a reply or the two- or three-probe limit."""
    packets = [row for row in _echoes(frames, start) if row[0] >= start + 60 * SECOND]
    assert packets and packets[0][2].packed[:8] != old_peer.packed[:8]
    lines = [line for line in output.splitlines() if line.startswith(("gap ", "trigger ", "wired id="))]
    while lines and re.match(r"wired id=[1-4] ", lines[0]):
        lines.pop(0)  # The initial return probes are checked separately.
    results = []
    for attempt in range(3 if third else 2):
        ident, hold = 11 + attempt, 10000 * attempt
        assert packets and len(lines) >= 2
        request = packets.pop(0)
        replies = [packets.pop(0)] if packets and not packets[0][4] else []
        count = 2 + len(replies)
        block, lines = lines[:count], lines[count:]
        assert block[0].startswith("trigger advertised_ms=") and block[-1].startswith("trigger accepted=")
        row = _trigger(request, replies, start, old_peer, "\n".join(block), rio, hold, ident)
        if results:
            assert row["sent_ms"] == results[-1]["sent_ms"] + 10000
        results.append(row)
        if row["reply_ms"] >= 0:
            break
    assert not packets and not lines
    return results


def _trigger(request, replies, start, old_peer, output, rio, hold, ident):
    trigger, result = [line for line in output.splitlines() if line.startswith("trigger ")]
    match = re.fullmatch(rf"trigger advertised_ms={rio} sent_ms=(\d+) preferred=([01]) "
                         r"registered=([01]) installed=1", trigger)
    assert match
    sent, preferred, registered = map(int, match.groups())
    assert sent % 100 == 0 and 0 <= sent - rio - hold <= 100
    match = re.fullmatch(r"trigger accepted=1 child_ms=(-1|\d+) reply_ms=(-1|\d+)", result)
    assert match
    child, received = map(int, match.groups())

    assert len(replies) <= 1
    rtt = _retry_rtt(request, replies[0] if replies else None, start + sent * MS, old_peer, output, ident)
    assert received == (-1 if rtt is None else sent + rtt)
    if child == -1:
        assert received == -1
    else:
        assert sent <= child < sent + 10000 and (received == -1 or child <= received)
    return dict(sent_ms=sent, preferred=preferred, registered=registered, child_ms=child, reply_ms=received)
