"""Replay in-memory synthetic Ethernet framing of the encrypted bench IPC packets."""
from io import BytesIO
from ipaddress import IPv6Address
import json
import sys

from test_mdns_pcap import frame, header, record
from matter_handoff import verify

host, first, second = map(IPv6Address, ("fd5a:33b4:1701:1::2", "fd5a:33b4:1701:2::3", "fd5a:33b4:1701:2::4"))
macs = ("02:00:00:00:00:01", "02:00:00:00:00:02", "02:00:00:00:00:03")
controller, a, b = (bytes.fromhex(m.replace(":", "")) for m in macs)
markers = {}
trial = json.load(sys.stdin)
watch = "".join(json.dumps(row) + "\n" for row in trial["watch"])


def capture(events):
    stream = BytesIO()
    stream.write(header(nano=True))
    for stamp, event, *fields in events:
        # Add the wall-clock origin here to preserve nanoseconds outside JS Number range.
        stamp += trial["epochMs"] * 1_000_000
        if event in ("cut", "restore"):
            assert event not in markers and not fields
            markers[event] = stamp
            continue
        gateway = {"a": a, "b": b}[event]
        src, sport, dst, dport, payload = fields
        src, dst = IPv6Address(src), IPv6Address(dst)
        outbound = src == host
        data = frame(bytes.fromhex(payload), src, dst, (sport, dport), hops=64 if outbound else 63)
        ethernet = gateway + controller if outbound else controller + gateway
        sec, fraction = divmod(stamp, 10**9)
        stream.write(record(ethernet + data[12:], fraction, sec))
    stream.seek(0)
    return stream


paired = {}
if "commissioning" in trial:
    initial = trial["commissioning"]
    paired = dict(paired_commands="".join(json.dumps(row) + "\n" for row in initial["rows"]),
                  paired_capture=capture(initial["events"]), paired_path=("a", "b"))
    assert not markers
stream = capture(trial["events"])
result = verify(stream, host, first, second, macs, markers["cut"], markers["restore"],
                require_retries=True, watch_log=watch, expected_transport="ipc", path_mode=trial["pathMode"], **paired)
assert result["paired_capture_verified"] == bool(paired)
if paired:
    print("PASS  six IPC commands and watched endpoints matched both synthetic captures")
assert result["transport"] == "ipc"
assert result["controller_port"] == 5550 and min(result["retries"].values()) >= 1
assert set(result["watch"]) == {"always_on", "sleepy"}
print("PASS  timed subscriptions matched synthetic", result["path_mode"],
      "handoff with both inbound retries", result["retries"])
