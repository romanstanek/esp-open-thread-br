"""Verify a one-byte child report between two LAN probes in the bounded Nexus run."""
import re

from renumber_second import MS, SECOND, _echoes
from renumber_wired import A, LAN
from matter_ports import _udp


def verify_report(frames, start, old_peer, output, allowed):
    """Return simulated milliseconds from the child's send to receipt by router A."""
    # The bounded replay checks the complete echo sequence, including later retries.
    echoes = [row for row in _echoes(frames, start) if row[0] >= start + 60 * SECOND]
    assert len(echoes) >= 2
    first, retry = echoes[:2]
    assert first[3:6] == (11, True, old_peer) and retry[3:6] == (12, True, old_peer)
    assert retry[0] == first[0] + 10 * SECOND
    host = first[1]

    (line,) = [line for line in output.splitlines() if line.startswith("report ")]
    match = re.fullmatch(r"report sent_ms=(\d+) router_ms=(\d+) host_ms=(-1|\d+) "
                         rf"allowed={int(allowed)}", line)
    assert match
    sent, router, received = map(int, match.groups())
    assert start + sent * MS == first[0] + 9 * SECOND
    assert sent <= router < sent + 1000
    assert (router <= received < sent + 1000) if allowed else (received == -1)
    assert [line for line in output.splitlines() if line.startswith("report_trace=")] == [
        f"report_trace=end seen=1 admitted={int(allowed)} first_us={(router - sent) * 1000} "
        "elapsed_us=1000000 conflict=0"]

    reports = []
    for stamp, frame in frames:
        if stamp < start:
            continue
        assert frame[12:14] not in (b"\x81\x00", b"\x88\xa8")  # Untagged Nexus link.
        if frame[12:14] != b"\x86\xdd" or frame[20] == 58:
            continue
        endpoints = (frame[22:38], frame[38:54])
        if LAN not in (frame[:6], frame[6:12]) and host.packed not in endpoints and old_peer.packed not in endpoints:
            continue  # Other nodes may exchange TREL traffic.
        assert frame[:12] == LAN + A and frame[21] == 62
        assert _udp(frame, host.packed, {old_peer.packed: old_peer}) == (old_peer, "inbound", 49153, b"\x5a")
        reports.append((stamp - start) // MS)
    assert reports == ([router] if allowed else [])
    return router - sent
