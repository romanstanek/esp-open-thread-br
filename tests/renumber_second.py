"""Replay six wired echoes after B loses power in the Nexus return trial."""
from ipaddress import IPv6Address
import re

from renumber_cut_nexus import MS, ROUTERS, SECOND
from renumber_wired import A, B, LAN
from echo_endpoints import require_routed_pair
from leader_wire import decode_echo


def verify(frames, start, output):
    """Return observed replies in probe order. The first cut is checked separately."""
    rows = [line for line in output.splitlines() if line.startswith("second id=")]
    assert len(rows) == 6
    host = peer = None
    delays = []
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
        assert seq == 0 and len(data) == 8 and 5 <= ident <= 10
        sent = start + (ident - 5) * 10 * SECOND
        if request:
            # Nexus records broadcast before the hook selects ingress A.
            assert src_mac == LAN and dst_mac == b"\xff" * 6 and ip[7] == 64
            assert (src, dst) == (host, peer) and ident == 5 + len(delays) and stamp == sent
            payload = data
            delays.append(-1)
        else:
            assert src_mac == A and dst_mac == LAN and (src, dst) == (peer, host)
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
