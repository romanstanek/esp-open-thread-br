"""Verify a single stable discovery and UDP echo phase on an isolated Ethernet tap."""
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
        require(len(lines) < 42 and len(line) <= 4096)
        row = json.loads(line)
        require(isinstance(row, dict) and type(row["time_ns"]) is int and row["time_ns"] > 0)
        require(not lines or row["time_ns"] >= lines[-1]["time_ns"])
        lines.append(row)
    require(len(lines) >= 4)
    start, end = lines[0], lines[-1]
    count, timeout, port = start["count"], start["timeout"], start["port"]
    require(all(type(n) is int for n in (count, timeout, port)))
    require(1 <= count <= 20 and 1 <= timeout <= 240 // count and 1 <= port <= 65535)
    require(start["event"] == "start" and start["service"] == 5540 and len(lines) == 2 * count + 2)
    require(end["event"] == "complete" and end["sent"] == end["echo"] == count)
    require(all(end[k] == 0 for k in ("wrong_source", "wrong_payload", "stale", "timeout", "duplicate")))
    host, peer = IPv6Address(start["host"]), IPv6Address(start["peer"])
    for addr in (host, peer):
        require(addr.scope_id is None and any(addr.packed[8:]) and
                (addr.packed[0] & 0xfe == 0xfc or addr.packed[0] & 0xe0 == 0x20))
    require(host.packed[:8] != peer.packed[:8])
    nonces = []
    for seq in range(1, count + 1):
        send, echo = lines[2*seq-1:2*seq+1]
        require(send["event"] == "sent" and echo["event"] == "echo" and send["seq"] == echo["seq"] == seq)
        require(re.fullmatch(rf"OBR1-[0-9a-f]{{32}}-{seq}", send["nonce"]))
        nonces.append(send["nonce"].encode())
    return host, peer, port, timeout, nonces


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
    for stamp, frame in _frames(stream):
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
        while checked < len(requests) and requests[checked] <= stamp:
            require(all(expires.get(key, 0) > requests[checked] for key in wanted))
            checked += 1
        if dst != GROUP:
            continue
        for owner, kind, ttl, value in records(packet):
            key = owner, kind
            if key not in wanted or (kind == PTR and value != name):
                continue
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
