"""Cross-check one real IPC group command with synthetic Ethernet framing."""
from hashlib import sha256
from io import BytesIO
from ipaddress import IPv6Address
import json
import sys

from test_mdns_pcap import frame, header, record
from matter_group_wire import verify


assert sys.argv[1:] in ([], ["--renumber"])
prefix = "fd5a:33b4:1701:3::" if sys.argv[1:] else "fd5a:33b4:1701:2::"
host, always, sleepy = map(IPv6Address, ("fd5a:33b4:1701:1::2", prefix + "3", prefix + "4"))
macs = ("02:00:00:00:00:01", "02:00:00:00:00:02", "02:00:00:00:00:03")
controller, a, b = (bytes.fromhex(m.replace(":", "")) for m in macs)
trial = json.load(sys.stdin)
row, events = trial["row"], trial["events"]
group = IPv6Address(row["group"])
assert group.is_multicast and row["action"] in ("group-on", "group-off")
group_mac = b"\x33\x33" + group.packed[-4:]
group_index, = (i for i, event in enumerate(events) if IPv6Address(event[3]) == group)


def capture(*, omit=(), duplicate=False, corrupt=None, hops=8, mac=group_mac, tags=(),
            group_body=None, extra_group=None):
    stream = BytesIO()
    stream.write(header(nano=True))
    for i, (ms, source, port, target, service, payload) in enumerate(events):
        if i in omit:
            continue
        src, dst = IPv6Address(source), IPv6Address(target)
        body = bytearray.fromhex(payload)
        if i == corrupt:
            # Change ciphertext before the MIC and recompute the UDP checksum.
            assert len(body) > 24
            body[-17] ^= 1
        if i == group_index:
            assert (src, port, dst, service) == (host, row["port"], group, 5540)
            ethernet, ttl, vlan = mac + controller, hops, tags
            if group_body is not None:
                body = group_body
        elif src == host:
            assert dst in (always, sleepy)
            ethernet, ttl, vlan = a + controller, 64, ()
        else:
            assert src in (always, sleepy) and dst == host
            ethernet, ttl, vlan = controller + b, 63, ()
        packet = frame(bytes(body), src, dst, (port, service), hops=ttl, tags=vlan)
        sec, fraction = divmod(ms, 1000)
        entry = record(ethernet + packet[12:], fraction * 1_000_000, sec)
        stream.write(entry)
        if duplicate and i == group_index:
            stream.write(entry)
        if extra_group is not None and i == group_index:
            extra = frame(bytes(body), src, extra_group, (port, service), hops=ttl)
            dest = b"\x33\x33" + extra_group.packed[-4:]
            stream.write(record(dest + controller + extra[12:], fraction * 1_000_000, sec))
    stream.seek(0)
    return stream


def replay(result=row, *, physical=False, **options):
    mode = {} if physical else {"expected_transport": "ipc"}
    return verify(capture(**options), host, always, sleepy, macs, json.dumps(result), **mode)


def reject(result=row, **options):
    try:
        replay(result, **options)
    except ValueError:
        return
    raise AssertionError("inconsistent group evidence accepted")


report = replay()
assert report["action"] == row["action"]
output = json.dumps(report)
assert all(value not in output for value in (row["binding"], row["fabric"], row["group"],
                                               *map(str, (host, always, sleepy, group)), *macs))
reject(physical=True)
reject(tags=(0x8100,))
reject(mac=group_mac[:-1] + bytes([group_mac[-1] ^ 1]))
reject(hops=1)
reject(omit=(group_index,))
reject(duplicate=True)
reject(extra_group=IPv6Address("ff05::fa"))
reject(corrupt=group_index)
# Match both the packet checksum and controller hash so only the public
# Matter envelope can reject truncated, unicast or non-private messages.
original = bytes.fromhex(events[group_index][-1])
assert original[0] == 6 and original[3] == 0x81
for body in (b"", original[:40], b"\x00" + original[1:], original[:3] + b"\x01" + original[4:],
             bytes.fromhex(events[0][-1])):
    reject(dict(row, group_sha256=sha256(body).hexdigest()), group_body=body)
for index, peer in enumerate((always, sleepy)):
    inbound = [i for i, event in enumerate(events) if i > group_index and IPv6Address(event[1]) == peer]
    outbound = [i for i, event in enumerate(events) if IPv6Address(event[3]) == peer]
    assert inbound and outbound
    reject(omit=inbound)
    # Even matching per-direction digests cannot substitute for a return
    # from this peer between the group send and the reported state change.
    prior = [bytes.fromhex(event[-1]) for event in events[:group_index] if IPv6Address(event[1]) == peer]
    assert prior
    digest = sha256(b"".join(len(body).to_bytes(2, "big") + body for body in prior))
    unicast = list(row["unicast"])
    unicast[index] = dict(unicast[index], inbound=dict(count=len(prior), sha256=digest.hexdigest()))
    reject(dict(row, unicast=unicast), omit=inbound)
    reject(corrupt=inbound[0])
    reject(corrupt=outbound[-1])


def with_endpoint(index, value):
    states = [dict(state) for state in row["states"]]
    if value is None:
        del states[index]["endpoint"]
    else:
        states[index]["endpoint"] = value
    return dict(row, states=states)


for index in range(2):
    for valid in (1, 65534):
        replay(with_endpoint(index, valid))
    for invalid in (None, True, False, 0, -1, 65535, 1.0, "1"):
        reject(with_endpoint(index, invalid))
changed_states = [dict(state) for state in row["states"]]
changed_states[0]["on"] = changed_states[0]["before"]
for patch in (dict(group=str(IPv6Address(int(group) ^ 1))),
              dict(group_sha256="0" * 64), dict(transport="node-udp6"),
              dict(states=changed_states), dict(states=row["states"][::-1]),
              dict(port=row["port"] + 1), dict(subscribed=False),
              dict(changed_ms=[row["started_ms"], row["changed_ms"][1]]),
              dict(changed_ms=[row["changed_ms"][0], row["completed_ms"] + 1])):
    reject(dict(row, **patch))
print(output)
