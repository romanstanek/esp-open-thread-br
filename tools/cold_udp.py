"""Offline replay of two cold UDP timeouts followed by one matching echo.

Use a dedicated wired tap and a complete discovered_udp JSONL log. The tap
clock may have an arbitrary fixed offset. Neither silence on the tap nor an
echo establishes why a reply was missing or which device generated it.
"""
from ipaddress import IPv6Address
import json
import re
import struct

from matter_ports import _mac, _udp
from mdns_pcap import _frames, ipv6_vlan
from soak_report import unique_fields

SECOND = 10**9
WINDOW = 10 * SECOND
PORT = 49153


def _require(ok):
    if not ok:
        raise ValueError("inconsistent cold UDP evidence")


def _host(log):
    rows = []
    offsets = []
    for line in log:
        _require(len(rows) < 11 and len(line) <= 4096)
        row = json.loads(line, object_pairs_hook=unique_fields)
        _require(type(row) is dict)
        wall, mono = row.pop("time_ns"), row.pop("monotonic_ns")
        _require(type(wall) is int and 0 < wall < 2**63 and type(mono) is int and 0 <= mono < 2**63)
        _require(not rows or (mono > rows[-1][0] and wall > rows[-1][0] + offsets[-1]))
        offsets.append(wall - mono)
        rows.append((mono, row))
    _require(len(rows) == 11 and max(offsets) - min(offsets) <= SECOND // 4)

    def event(index, name, **fields):
        stamp, data = rows[index]
        _require(data == dict(event=name, **fields))
        _require(all(type(data[k]) is int for k, v in fields.items() if type(v) is int))
        return stamp

    host, peer = (IPv6Address(rows[0][1][key]) for key in ("host", "peer"))
    for ip in (host, peer):
        _require(ip.scope_id is None and any(ip.packed[8:]) and
                 (ip.packed[0] & 0xfe == 0xfc or ip.packed[0] & 0xe0 == 0x20))
    _require(host.packed[:8] != peer.packed[:8])
    previous = event(0, "start", interface="en0", host=str(host), peer=str(peer),
                     port=PORT, service=5540, count=3, timeout=10)
    stamps, payloads = [], []
    for seq, index in enumerate((1, 4, 7), 1):
        nonce = rows[index][1]["nonce"]
        _require(re.fullmatch(rf"OBR1-[0-9a-f]{{32}}-{seq}", nonce))
        payloads.append(nonce.encode("ascii"))
        sent = event(index, "sent", seq=seq, nonce=nonce, reply=f"ot udp send {host} {PORT} {nonce}")
        _require(sent - previous <= SECOND)
        stamps.append(sent)
        if seq < 3:
            _require(event(index + 1, "timeout", seq=seq) >= sent + WINDOW)
        else:
            echo = rows[index + 1][0]
            _require(echo < sent + WINDOW and type(rows[index + 1][1]["elapsed_ms"]) in (int, float))
            event(index + 1, "echo", seq=seq, elapsed_ms=round((echo - sent) / 10**6, 3))
            stamps.append(echo)
        previous = event(index + 2, "window_end", seq=seq)
        _require(WINDOW <= previous - sent <= WINDOW + SECOND)
    _require(len({payload[:-2] for payload in payloads}) == 3)
    complete = event(10, "complete", sent=3, timeout=2, echo=1,
                     wrong_source=0, wrong_payload=0, stale=0, duplicate=0)
    _require(complete - previous <= SECOND)
    return host.packed, peer.packed, stamps, payloads


def _tap(stream, host, peer, stamps, payloads, macs):
    offsets = []
    vlan = None
    previous = None
    path = tuple(map(_mac, macs)) if macs is not None else None
    for stamp, frame in _frames(stream):
        tags = ipv6_vlan(frame)
        if tags is None:
            continue
        _require(vlan is None or tags == vlan)
        vlan = tags
        observed = _udp(frame, host, {peer: True})
        if observed is None:
            # _udp filters on the peer and service port. Do not silently skip
            # an unexpected source on the bound socket or a second peer flow.
            ip = frame[14 + len(tags) * 4:]
            # Even unrelated traffic from NEW could prime the resolver.
            _require(peer not in (ip[8:24], ip[24:40]))
            if ip[6] == 17:
                src, dst = ip[8:24], ip[24:40]
                sport, dport = struct.unpack_from("!HH", ip, 40)
                _require(not ((src == host and sport == PORT) or (dst == host and dport == PORT)))
            continue
        i = len(offsets)
        _require(i < 4 and (previous is None or stamp > previous))
        direction = "outbound" if i < 3 else "inbound"
        pair = (frame[6:12], frame[:6]) if i < 3 else (frame[:6], frame[6:12])
        if path is None:
            path = pair
        _require(pair == path and pair[0] != pair[1] and all(any(m) and not m[0] & 1 for m in pair))
        _require(observed == (True, direction, PORT, payloads[min(i, 2)]))
        if i == 3:
            _require(stamp - previous < WINDOW)
        previous = stamp
        offsets.append(stamp - stamps[i])
    # Equivalent to checking every pair of inter-packet intervals, including
    # the echo delay and the full span, without synchronizing the tap clock.
    _require(len(offsets) == 4 and max(offsets) - min(offsets) <= SECOND // 10)


def verify(stream, log, *, macs=None):
    """Read binary Ethernet pcap stream and JSON lines. Return only anonymous timings."""
    try:
        host, peer, stamps, payloads = _host(log)
        _tap(stream, host, peer, stamps, payloads, macs)
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError, struct.error):
        raise ValueError("invalid cold UDP log or tap") from None
    intervals = [round((b - a) / 10**6, 3) for a, b in zip(stamps, stamps[1:])]
    return dict(diagnostic_only=True, attempts=3, timeouts=2, echo_ms=intervals[-1],
                send_intervals_ms=intervals[:2])
