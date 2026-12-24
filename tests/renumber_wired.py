"""Match CableEcho observations to unmodified Nexus PCAPNG Ethernet frames."""
from ipaddress import IPv6Address, IPv6Network
import re

from renumber_cut_nexus import MACS, MS, SECOND
from renumber_cut import sampler
from withdrawal_wire import direct_ra
from echo_endpoints import require_routed_pair
from leader_wire import decode_echo

A, B = (bytes.fromhex(mac.replace(":", "")) for mac in MACS)
LAN = bytes.fromhex("020000000004")  # leader, A, B, sleepy child, LAN


def request_signature(frames, count=2):
    """Keep the actual LAN request times and bytes for matched trials."""
    pair = []
    for stamp, frame in frames:
        if (frame[6:12] != LAN or frame[12:14] != b"\x86\xdd" or
                frame[20] != 58 or frame[54] != 128):
            continue
        ident, seq, data = decode_echo(frame[14:], True)
        assert ident == len(pair) + 1 and seq == 0 and len(data) == 8
        pair.append((stamp, bytes(frame)))
        if len(pair) == count:
            break
    assert len(pair) == count
    return tuple(pair)


def wired(frames, winner, loser, removed, output, *, ingress="B"):
    """Check both prefixes before and after child address removal. Return reply MACs."""
    assert ingress in ("A", "B")
    assert winner != loser and winner.prefixlen == loser.prefixlen == 64
    (prefixes,) = re.findall(r"^prefix old=(\S+) new=(\S+)$", output, re.M)
    (peers,) = re.findall(r"^wired old=(\S+) new=(\S+)$", output, re.M)
    targets = dict(zip(map(IPv6Network, prefixes), map(IPv6Address, peers)))
    assert set(targets) == {winner, loser} and all(ip in net for net, ip in targets.items())
    expected = [(1, True), (2, True), (2, False), (3, True), (4, True), (4, False)]
    replies, rows = [], []
    host = None
    index = 0
    previous = -1
    for stamp, frame in frames:
        if frame[12:14] != b"\x86\xdd":
            continue
        ip = frame[14:]
        if ip[6] != 58 or ip[40] not in (128, 129):
            continue
        src, dst = IPv6Address(ip[8:24]), IPv6Address(ip[24:40])
        # The Thread leader runs separate probes on the same simulated tap.
        if LAN not in (frame[:6], frame[6:12]) and host not in (src, dst):
            continue
        assert index < len(expected) and stamp >= previous
        previous = stamp
        ident, request = expected[index]
        index += 1
        echo_id, seq, data = decode_echo(ip, request)
        assert echo_id == ident and seq == 0 and len(data) == 8
        if request:
            # Nexus records the packet before the hook selects the gateway.
            # No LAN node owns the Thread address, so the recorded destination
            # is broadcast. Only the fixture can attest ingress.
            assert frame[:6] == b"\xff" * 6 and frame[6:12] == LAN and ip[7] == 64
            require_routed_pair(src, dst)
            if host is None:
                host = src
                assert host not in winner and host not in loser
            assert src == host
            if ident in (1, 3):
                assert dst == targets[loser] and stamp % MS == 0
                if ident == 1:
                    assert abs(removed - stamp - 12000 * MS) <= 100 * MS
                else:
                    assert stamp == removed
                checkpoint = stamp
                rows.append(f"wired checkpoint_ms={stamp // MS} absent={int(ident == 3)}")
                rows.append(f"wired id={ident} via={ingress} attempted=1 accepted=0 return=- emitted=0 delay=0")
            else:
                assert dst == targets[winner] and stamp == checkpoint + 100 * MS
                sent, payload = stamp, data
        else:
            mac = frame[6:12]
            assert mac in (A, B) and frame[:6] == LAN
            assert src == targets[winner] and dst == host and data == payload
            gateway = "A" if mac == A else "B"
            delay = (stamp - sent) // MS
            assert delay < 10000
            rows.append(f"wired id={ident} via={ingress} attempted=1 accepted=1 return={gateway} emitted=1 delay={delay}")
            replies.append(mac)
    assert index == len(expected)
    assert [line for line in output.splitlines() if line.startswith(("wired id=", "wired checkpoint_ms="))] == rows
    return tuple(replies)


def remaining_at_requests(frames, loser, before, removed):
    """Read B's low-preference lifetime at each verified losing request in tap order."""
    remaining = []
    expiry = None
    for stamp, frame in frames:
        if frame[12:14] != b"\x86\xdd":
            continue
        ip = frame[14:]
        if frame[6:12] == B and direct_ra(ip):
            for _, life, pref in sampler["routes"](frame, loser, check_source=True, with_preference=True):
                if pref == -1 and life <= 300:
                    expiry = stamp + life * SECOND
        if frame[6:12] == LAN and ip[6] == 58 and ip[40] == 128 and IPv6Address(ip[24:40]) in loser:
            assert expiry is not None and stamp == (before if not remaining else removed)
            remaining.append(max(0, expiry - stamp) // MS)
    assert len(remaining) == 2 and remaining[0] > 0
    return remaining
