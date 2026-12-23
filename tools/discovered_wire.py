"""Verify one stable discovery and UDP echo phase on an isolated Ethernet tap.

Use a single IPv6 VLAN stack throughout. Relevant DNS changes tied with a
request are ambiguous at capture precision and fail closed. Logs must include
monotonic window boundaries. Neither clock establishes the forwarding path.
"""
from ipaddress import IPv6Address
import json
import re

from matter_ports import _udp, PrivateParser
from mdns_pcap import _frames, packets
from mdns_wire import AAAA, PTR, SRV, TXT, records, require
from split_wire import GROUP, label


def trial(log):
    lines = []
    for line in log:
        require(len(lines) < 62 and len(line) <= 4096)
        row = json.loads(line)
        require(isinstance(row, dict) and type(row["time_ns"]) is int and row["time_ns"] > 0)
        require(type(row.get("monotonic_ns")) is int and row["monotonic_ns"] >= 0)
        require(not lines or (row["time_ns"] >= lines[-1]["time_ns"] and
                              row["monotonic_ns"] >= lines[-1]["monotonic_ns"]))
        lines.append(row)
    require(len(lines) >= 5)
    start, end = lines[0], lines[-1]
    count, timeout, port = start["count"], start["timeout"], start["port"]
    require(all(type(n) is int for n in (count, timeout, port)))
    require(1 <= count <= 20 and 1 <= timeout <= 240 // count and 1 <= port <= 65535)
    require(start["event"] == "start" and start["service"] == 5540 and len(lines) == 3 * count + 2)
    require(end["event"] == "complete" and end["sent"] == end["echo"] == count)
    require(all(end[k] == 0 for k in ("wrong_source", "wrong_payload", "stale", "timeout", "duplicate")))
    host, peer = IPv6Address(start["host"]), IPv6Address(start["peer"])
    for addr in (host, peer):
        require(addr.scope_id is None and any(addr.packed[8:]) and
                (addr.packed[0] & 0xfe == 0xfc or addr.packed[0] & 0xe0 == 0x20))
    require(host.packed[:8] != peer.packed[:8])
    nonces = []
    for seq in range(1, count + 1):
        send, echo, closed = lines[3*seq-2:3*seq+1]
        require(send["event"] == "sent" and echo["event"] == "echo" and closed["event"] == "window_end")
        require(send["seq"] == echo["seq"] == closed["seq"] == seq)
        elapsed = echo["monotonic_ns"] - send["monotonic_ns"]
        require(0 < elapsed < timeout * 10**9 <= closed["monotonic_ns"] - send["monotonic_ns"])
        require(echo.get("elapsed_ms") == round(elapsed / 10**6, 3))
        require(re.fullmatch(rf"OBR1-[0-9a-f]{{32}}-{seq}", send["nonce"]))
        nonces.append(send["nonce"].encode())
    return host, peer, port, timeout, nonces


def ipv6_vlan(frame):
    # Match TPID and VLAN ID at each layer. Priority and drop eligibility
    # can legitimately differ between multicast and unicast packets.
    tags = []
    offset = 12
    while frame[offset:offset+2] in (b"\x81\x00", b"\x88\xa8"):
        require(len(tags) < 2 and len(frame) >= offset + 6)
        vid = int.from_bytes(frame[offset+2:offset+4], "big") & 0xfff
        require(vid != 0xfff)
        tags.append((frame[offset:offset+2], vid))
        offset += 4
    return tags if frame[offset:offset+2] == b"\x86\xdd" else None


def verify(stream, log, source, instance, hostname, txt):
    host, peer, port, timeout, nonces = trial(log)
    router = IPv6Address(source)
    require(router.is_link_local and router.scope_id is None and "." not in hostname)
    service = (b"_demo", b"_udp", b"local")
    name = (label(instance),) + service
    target = (label(hostname), b"local")
    wanted = {(service, PTR): name, (name, SRV): (5540, target),
              (name, TXT): (txt.encode(),), (target, AAAA): peer}
    # The tap may have a different clock from the Mac. Match by nonce and
    # evaluate packet ordering, deadlines and record TTLs on the tap alone.
    requests = []
    count = 0
    vlan = None
    for stamp, frame in _frames(stream):
        tags = ipv6_vlan(frame)
        if tags is None:
            continue
        require(vlan is None or tags == vlan, "mixed IPv6 VLANs")
        vlan = tags
        observed = _udp(frame, host.packed, {peer.packed: True})
        if not observed:
            continue
        _, direction, client, data = observed
        require(count < 2 * len(nonces) and client == port and data == nonces[count // 2])
        if count % 2:
            require(direction == "inbound" and 0 < stamp - requests[-1] < timeout * 10**9)
        else:
            require(direction == "outbound")
            requests.append(stamp)
        count += 1
    require(count == 2 * len(nonces))

    stream.seek(0)
    expires = {}
    checked = 0
    for stamp, src, dst, packet in packets(stream):
        while checked < len(requests) and requests[checked] < stamp:
            require(all(expires.get(key, 0) > requests[checked] for key in wanted))
            checked += 1
        if dst != GROUP:
            continue
        for owner, kind, ttl, value in records(packet):
            key = owner, kind
            if key not in wanted or (kind == PTR and value != name):
                continue
            require(checked == len(requests) or requests[checked] != stamp,
                    "discovery record tied with request")
            require(src == router and value == wanted[key])
            expires[key] = stamp + ttl * 10**9
    for stamp in requests[checked:]:
        require(all(expires.get(key, 0) > stamp for key in wanted))
    return len(requests)


def main():
    parser = PrivateParser(description=__doc__)
    for name in ("capture", "log", "source", "instance", "hostname", "txt"):
        parser.add_argument(name)
    args = parser.parse_args()
    try:
        with open(args.capture, "rb") as stream, open(args.log) as log:
            count = verify(stream, log, args.source, args.instance, args.hostname, args.txt)
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        parser.error("incomplete discovery or UDP evidence")
    print(f"PASS  live service records preceded {count} matching UDP exchanges")


if __name__ == "__main__":
    main()
