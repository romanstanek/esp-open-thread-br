"""Match IPC On/Off across a prefix change using two complete synthetic Ethernet captures."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from ipaddress import IPv6Address
import json
import sys

from test_mdns_pcap import frame, header, record
from matter_group_wire import compare

before, after = json.load(sys.stdin)
host = IPv6Address("fd5a:33b4:1701:1::2")
old, new = [tuple(IPv6Address(f"fd5a:33b4:1701:{n}::{i}") for i in (3, 4)) for n in (2, 3)]
macs = tuple(f"02:00:00:00:00:0{i}" for i in (1, 2, 3))
controller, a, b = (bytes.fromhex(mac.replace(":", "")) for mac in macs)


def capture(events, survivor=None, tags=()):
    data = BytesIO(header(nano=True))
    data.seek(0, 2)
    for ms, source, port, target, service, body in events:
        src, dst = IPv6Address(source), IPv6Address(target)
        if dst.is_multicast:
            path, hops = b"\x33\x33" + dst.packed[-4:] + controller, 8
        elif src == host:
            path, hops = (survivor or a) + controller, 64
        else:
            path, hops = controller + (survivor or b), 63
        packet = frame(bytes.fromhex(body), src, dst, (port, service), hops=hops, tags=tags)
        sec, fraction = divmod(ms, 1000)
        data.write(record(path + packet[12:], fraction * 1_000_000, sec))
    data.seek(0)
    return data


def replay(left=before, right=after, *, peers=new, label="b", gateway=b, tags=(), transport="ipc"):
    return compare(capture(left["events"]), json.dumps(left["row"]),
                   capture(right["events"], gateway, tags), json.dumps(right["row"]),
                   host, old, macs, label, after_peers=peers, expected_transport=transport)


def reject(**kwargs):
    try:
        replay(**kwargs)
    except ValueError:
        return
    raise AssertionError("invalid group transition accepted")


for label, gateway in (("a", a), ("b", b)):
    result = replay(label=label, gateway=gateway)
    assert result["renumbered"] and result["survivor"] == label
    assert result["before"]["action"] == "group-on" and result["after"]["action"] == "group-off"
    assert result["before"]["transport"] == result["after"]["transport"] == "ipc"
    assert not any(str(v) in json.dumps(result) for v in (*old, *new, host, *macs, before["row"]["fabric"]))

reject(peers=None)
reject(peers=old)
reject(peers=new[::-1])
reject(peers=(new[0], old[1]))
reject(gateway=None)
reject(gateway=a)
reject(tags=(0x8100,))
reject(transport="node-udp6")
changed = deepcopy(after)
changed["row"]["states"][0]["endpoint"] += 1
reject(right=changed)

# An attempt via the other phase's /64 must invalidate an otherwise
# complete transcript, in either direction and for either light.
for side, source, other in (("left", before, new), ("right", after, old)):
    for ip in other:
        for src, dst, ports in ((host, ip, (5550, 5540)), (ip, host, (5540, 5550))):
            extra = deepcopy(source)
            ms = extra["events"][0][0]
            extra["events"].insert(0, [ms, str(src), ports[0], str(dst), ports[1], "01"])
            reject(**{side: extra})

# Recompute the complete direction digest after replacing every inbound
# post-send packet with an earlier encrypted datagram. A matching transcript
# must still contain a fresh return from each light.
for i, peer in enumerate(new):
    earlier = next(e[-1] for e in before["events"] if IPv6Address(e[1]) == old[i]
                   and bytes.fromhex(e[-1])[1:3] != b"\0\0")
    copied = deepcopy(after)
    sent = False
    digest = sha256()
    for event in copied["events"]:
        if IPv6Address(event[3]).is_multicast:
            sent = True
        if IPv6Address(event[1]) == peer:
            if sent:
                event[-1] = earlier
            body = bytes.fromhex(event[-1])
            digest.update(len(body).to_bytes(2, "big") + body)
    copied["row"]["unicast"][i]["inbound"]["sha256"] = digest.hexdigest()
    reject(right=copied)

print("PASS  paired two-prefix IPC captures, both synthetic survivor paths, stale traffic and copied returns")
