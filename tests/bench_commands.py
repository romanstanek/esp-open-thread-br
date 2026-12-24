"""Match encrypted IPC datagrams to six command records using synthetic Ethernet framing."""
from io import BytesIO
from ipaddress import IPv6Address
from hashlib import sha256
import json
import os
import sys
import tempfile
from pathlib import Path

from test_mdns_pcap import frame, header, record
from matter_commands import _header, verify
from grant_fixture import Gateways, through_lwip


host, always, sleepy = map(IPv6Address, ("fd5a:33b4:1701:1::2", "fd5a:33b4:1701:2::3", "fd5a:33b4:1701:2::4"))
macs = ("02:00:00:00:00:01", "02:00:00:00:00:02", "02:00:00:00:00:03")
controller, a, b = (bytes.fromhex(m.replace(":", "")) for m in macs)
trial = json.load(sys.stdin)
rows = trial["rows"][:6]
controls = trial["rows"][6:]
initial = [event for event in trial["events"] if event[0] <= rows[-1]["completed_ms"]]
later = trial["events"][len(initial):]


def log(records):
    return "".join(json.dumps(row) + "\n" for row in records)


def capture(events, *, corrupt=False, outgoing=a, tags=b""):
    stream = BytesIO()
    stream.write(header(nano=True))
    for i, (ms, src, port, dst, service, payload) in enumerate(events):
        src, dst = IPv6Address(src), IPv6Address(dst)
        body = bytes.fromhex(payload)
        if corrupt and not i:
            body = bytes([body[0] ^ 1]) + body[1:]
        outbound = src == host
        data = frame(body, src, dst, (port, service), hops=64 if outbound else 63)
        ethernet = outgoing + controller if outbound else controller + b
        sec, fraction = divmod(ms, 1000)
        stream.write(record(ethernet + tags + data[12:], fraction * 1000000, sec))
    stream.seek(0)
    return stream


def replay(records, *, events=initial, corrupt=False, tags=b"", path=("a", "b"), physical=False, retained=None,
           peers=(always, sleepy), **pair):
    options = {} if physical else {"expected_transport": "ipc"}
    return verify(capture(events, corrupt=corrupt, tags=tags), host, *peers, macs, path,
                  log(records), retained_from=retained, **pair, **options)


def reject(records, **kw):
    try:
        replay(records, **kw)
    except ValueError:
        return
    raise AssertionError("accepted inconsistent command evidence")


report = replay(rows)
assert report["transport"] == "ipc" and len(report["commands"]) == 6
assert all(row["inbound"] and row["outbound"] for row in report["commands"])
assert rows[0]["fabric"] not in json.dumps(report) and rows[0]["binding"] not in json.dumps(report)
reject(rows, physical=True)
reject(rows, corrupt=True)
reject(rows, path=("a", "a"))
reject(rows, events=initial[:-1])
reject(rows, events=initial + initial[-1:])
reject(rows[:-1])
reject(rows[::-1])
for patch in (dict(transport="node-udp6"), dict(subscribed=False), dict(transitioned=False),
              dict(endpoint=2), dict(fabric="c" * 16), dict(binding="0" * 64), dict(port=1234),
              dict(started_ms=rows[0]["started_ms"]), dict(on=False), dict(before=True),
              dict(inbound=rows[0]["inbound"]), dict(outbound=rows[0]["outbound"])):
    changed = list(rows)
    changed[2] = dict(rows[2], **patch)
    reject(changed)
assert report["retained_control"] is False
recovered = replay(controls, events=later, retained=log(rows))
assert recovered["retained_control"] and len(recovered["commands"]) == 4
reject(controls, events=later)
reject(controls, events=later, retained=log(rows[:-1]))
for patch in (dict(fabric="a" * 16), dict(endpoint=2), dict(transport="node-udp6"),
              dict(completed_ms=controls[-1]["completed_ms"])):
    amended = [dict(row, **patch) for row in rows]
    reject(controls, events=later, retained=log(amended))
# Keep both direction hashes and per-command times intact, but reverse
# the direction groups of the first retained command.
first = [event for event in later if event[0] <= controls[0]["completed_ms"]]
backwards = [[controls[0]["started_ms"], *event[1:]]
             for event in sorted(first, key=lambda event: event[1] == str(host))]
reject(controls, events=backwards + later[len(first):], retained=log(rows))

# Keep the wire and both direction digests consistent. Public handshake
# traffic alone cannot satisfy an encrypted unicast round trip.
def check_exchange(index, mutate, check=reject):
    target = rows[index]
    start, end = target["started_ms"], target["completed_ms"]
    packets = [[start, *e[1:]] for e in initial if start <= e[0] <= end]
    clear = [p for p in packets if bytes.fromhex(p[-1])[1:3] == b"\0\0"]
    encrypted = [p for p in packets if p not in clear]
    replacement = mutate(clear, encrypted)
    altered = list(rows)
    altered[index] = dict(target)
    for direction in ("outbound", "inbound"):
        data = [bytes.fromhex(p[-1]) for p in replacement if (p[1] == str(host)) == (direction == "outbound")]
        assert data
        digest = sha256(b"".join(len(d).to_bytes(2, "big") + d for d in data))
        altered[index][direction] = dict(count=len(data), sha256=digest.hexdigest())
    check(altered, events=[e for e in initial if e[0] < start] + replacement +
           [e for e in initial if e[0] > end])


def reflected(clear, encrypted):
    request = next(p for p in encrypted if p[1] == str(host))
    reply = next(p for p in encrypted if p[1] != str(host))
    # Distinct direction digests even though the only apparent replies
    # are two byte-identical echoes of the outbound request.
    echo = [*reply[:-1], request[-1]]
    return clear + [request, echo, echo]


for index in (0, 2):
    check_exchange(index, reflected)
    check_exchange(index, lambda clear, encrypted: clear)
    check_exchange(index, lambda clear, encrypted: clear + sorted(encrypted, key=lambda p: p[1] == str(host)))
    for outbound in (True, False):
        check_exchange(index, lambda clear, encrypted: clear +
                        [p for p in encrypted if (p[1] == str(host)) == outbound])
    # Nonzero session ID with one byte less than exchange header + MIC.
    check_exchange(index, lambda clear, encrypted: clear +
                    [[*p[:-1], (b"\0\1" + bytes(27)).hex()] for p in encrypted])
check_exchange(0, lambda clear, encrypted: encrypted + clear)

# Keep the second light's addresses and encrypted traffic, but give it
# the first light's public setup exchange. Both direction hashes still
# differ from the first command, even without the added retries.
def setup_packets(clear):
    return [p for p in clear if _header(bytes.fromhex(p[-1]),
            "outbound" if p[1] == str(host) else "inbound")[1] is not None]


def copied_setup(clear, encrypted):
    first = setup_packets([e for e in initial if e[0] <= rows[0]["completed_ms"]])
    second = setup_packets(clear)
    assert first and second and rows[1]["action"] == "pair"
    templates = {p[1] == str(host): p for p in second}
    copied = [[*templates[p[1] == str(host)][:-1], p[-1]] for p in first]
    return copied + encrypted


check_exchange(1, copied_setup)
for index in (0, 1):
    check_exchange(index, lambda clear, encrypted: setup_packets(clear) + clear + encrypted, replay)
print("PASS  setup retries stay within their original pairing command")

# Relabel a valid control exchange as commissioning, then try the reverse.
# Substitute the matching hashes as well so only the protocol check catches it.
for index, replacement in ((0, 2), (2, 0)):
    target, substitute = rows[index], rows[replacement]
    assert target["role"] == substitute["role"]
    altered = list(rows)
    altered[index] = dict(target, inbound=substitute["inbound"], outbound=substitute["outbound"])
    packets = [[target["started_ms"], *event[1:]] for event in initial
               if substitute["started_ms"] <= event[0] <= substitute["completed_ms"]]
    reject(altered, events=[e for e in initial if e[0] < target["started_ms"]] + packets +
           [e for e in initial if e[0] > target["completed_ms"]])
# Keep public CASE exchanges and recompute the direction digests, but
# reuse all encrypted packets in one direction from the earlier On.
earlier = [e for e in initial if rows[2]["started_ms"] <= e[0] <= rows[2]["completed_ms"]
           and bytes.fromhex(e[-1])[1:3] != b"\0\0"]
assert rows[2]["role"] == rows[4]["role"] and rows[4]["action"] == "off"
for outbound in (True, False):
    def stale(clear, encrypted):
        result = list(clear)
        for direction in (True, False):
            source = earlier if direction == outbound else encrypted
            result.extend([rows[4]["started_ms"], *e[1:]] for e in source
                          if (e[1] == str(host)) == direction)
        return result
    check_exchange(4, stale)
    # A repeated earlier datagram and a duplicate inside this command
    # are both legal alongside the new ordered encrypted exchange.
    def with_retry(clear, encrypted):
        retry = next(e for e in earlier if (e[1] == str(host)) == outbound)
        return clear + [[rows[4]["started_ms"], *retry[1:]]] + encrypted + encrypted[-1:]
    check_exchange(4, with_retry, replay)

# The earlier capture isn't supplied to the retained command checker.
# An exact copy of a whole direction is still detectable from its log.
for direction in ("outbound", "inbound"):
    duplicate = list(rows)
    duplicate[2] = dict(rows[2], **{direction: controls[0][direction]})
    reject(controls, events=later, retained=log(duplicate))
    duplicate[2] = dict(rows[2], **{direction: controls[1]["inbound" if direction == "outbound" else "outbound"]})
    reject(controls, events=later, retained=log(duplicate))
# Recheck both full captures. A copied exchange with additional retries
# has different whole-direction digests and escapes a log-only comparison.
assert not recovered["paired_capture_verified"]
def paired(tags=b""):
    return dict(paired_capture=capture(initial, tags=tags), paired_path=("a", "b"))

strict = replay(controls, events=later, retained=log(rows), **paired())
assert strict["paired_capture_verified"] and strict["commands"] == recovered["commands"]
survivor = verify(capture(later, outgoing=b), host, always, sleepy, macs, ("b", "b"),
                  log(controls), expected_transport="ipc", retained_from=log(rows), **paired())
assert survivor["paired_capture_verified"] and survivor["commands"] == recovered["commands"]
# Same tap across both captures. Priority may change, VLAN identity cannot.
vlan = bytes.fromhex("8100002a")
assert replay(controls, events=later, retained=log(rows), tags=bytes.fromhex("8100a02a"),
              **paired(vlan)) == strict
for tags in (b"", bytes.fromhex("8100002b"), bytes.fromhex("88a8002a"), vlan + vlan):
    reject(controls, events=later, retained=log(rows), tags=tags, **paired(vlan))
reject(rows, **paired())
for options in (dict(paired_path=("a", "b")), dict(paired_capture=capture(initial)),
                dict(paired_capture=capture(initial[:-1]), paired_path=("a", "b")),
                dict(paired_capture=capture(initial), paired_path=("b", "a"))):
    reject(controls, events=later, retained=log(rows), **options)

# Reframe only the retained IPC traffic and recompute the new address
# binding. This exercises the passive checker, not device reconfiguration.
original = (always, sleepy)
current = tuple(map(IPv6Address, ("fd5a:33b4:1701:3::a", "fd5a:33b4:1701:3::b")))


def renumber(records, events, peers=current):
    port = records[0]["port"]
    binding = sha256(b"".join(ip.packed for ip in (host, *peers)) + port.to_bytes(2, "big")).hexdigest()
    moved = {str(old): str(new) for old, new in zip(original, peers)}
    packets = [[ms, moved.get(src, src), sport, moved.get(dst, dst), dport, body]
               for ms, src, sport, dst, dport, body in events]
    return [dict(row, binding=binding) for row in records], packets


shifted, packets = renumber(controls, later)
options = dict(events=packets, peers=current, retained=log(rows))
renumbered = replay(shifted, **options, paired_peers=original, **paired())
assert renumbered["thread_prefix_changed"] and renumbered["paired_capture_verified"]
reject(shifted, **options, paired_peers=original, tags=vlan, **paired())
assert renumbered["commands"] == strict["commands"]
assert "thread_prefix_changed" not in strict
reject(shifted, **options, **paired())  # no implicit change
reject(shifted, **options, paired_peers=original)  # log-only replay is insufficient
reject(controls, **options, paired_peers=original, **paired())
for old in (original[::-1], original[:1], (always, current[1]), current):
    reject(shifted, **options, paired_peers=old, **paired())
for peers in (original, (always, current[1]), (current[0], sleepy),
              tuple(map(IPv6Address, ("fd5a:33b4:1701:2::a", "fd5a:33b4:1701:2::b")))):
    invalid, events = renumber(controls, later, peers)
    reject(invalid, events=events, peers=peers, retained=log(rows), paired_peers=original, **paired())
for patch in (dict(fabric="0"*16), dict(endpoint=2), dict(port=5551)):
    altered = [dict(row, **patch) for row in controls]
    reject(renumber(altered, later)[0], **options, paired_peers=original, **paired())
reject(shifted, events=later[:1]+packets, peers=current, retained=log(rows), paired_peers=original, **paired())
reject(shifted, **options, paired_peers=original, paired_capture=capture(initial+packets[:1]), paired_path=("a", "b"))
for outbound in (True, False):
    replacement = []
    for direction in (True, False):
        source = earlier * 2 if direction == outbound else first
        replacement.extend([controls[0]["started_ms"], *e[1:]] for e in source
                           if (e[1] == str(host)) == direction)
    changed = [dict(row) for row in controls]
    direction = "outbound" if outbound else "inbound"
    data = [bytes.fromhex(e[-1]) for e in replacement if (e[1] == str(host)) == outbound]
    digest = sha256(b"".join(len(d).to_bytes(2, "big") + d for d in data))
    changed[0][direction] = dict(count=len(data), sha256=digest.hexdigest())
    events = replacement + later[len(first):]
    assert replay(changed, events=events, retained=log(rows))["retained_control"]
    reject(changed, events=events, retained=log(rows), **paired())
    moved, packets = renumber(changed, events)
    reject(moved, events=packets, peers=current, retained=log(rows), paired_peers=original, **paired())
print("PASS  explicit prefix change requires both captures and preserves role, identity and replay checks")
print("PASS  paired capture rejects recycled exchanges with different direction digests")
print("PASS  IPC commissioning and retained controls match synthetic Ethernet paths")

# Run the same IPC payloads through synthetic grant windows on split paths.
with tempfile.TemporaryDirectory() as directory:
    lab = Gateways((host, always, sleepy), rows[0]["port"])
    for commands, events, earlier in ((rows, initial, None), (controls, later, log(rows))):
        path = Path(directory) / f"grant-{len(commands)}"
        lab.run(path, commands)
        if binary := os.environ.get("OPENBR_GRANT_BRIDGE"):
            through_lwip(binary, path, events, host, rows[0]["port"])
        evidence = replay(commands, events=events, retained=earlier, grants=[path])
        assert evidence["grant_windows"][0]["commands"] == len(commands)
print("PASS  six IPC commissioning/control and four retained commands with simulated dual grants",
      "and firmware admission counters" if binary else "")
