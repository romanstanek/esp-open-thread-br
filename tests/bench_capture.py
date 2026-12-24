"""Replay in-memory synthetic Ethernet framing of the encrypted bench IPC packets."""
from io import BytesIO
from hashlib import sha256
from ipaddress import IPv6Address
import json
import sys

from test_mdns_pcap import frame, header, record
from matter_handoff import verify
from matter_commands import _match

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
if trial.get("controls"):
    paired["control_log"] = "".join(json.dumps(row) + "\n" for window in trial["controls"] for row in window["rows"])
stream = capture(trial["events"])
result = verify(stream, host, first, second, macs, markers["cut"], markers["restore"],
                require_retries=True, watch_log=watch, expected_transport="ipc", path_mode=trial["pathMode"], **paired)
assert result["paired_capture_verified"] == ("commissioning" in trial)
if "commissioning" in trial:
    print("PASS  six IPC commands and watched endpoints matched both synthetic captures")
assert result["transport"] == "ipc"
assert result["controller_port"] == 5550 and min(result["retries"].values()) >= 1
assert set(result["watch"]) == {"always_on", "sleepy"}
if trial.get("controls"):
    # Use every forwarded datagram between the harness boundaries. Do not
    # select packets by the controller's own timestamps or claimed peer.
    assert len(trial["controls"]) == 2
    assert len(result["controls"]) == 4
    start = trial["controls"][0]["start"]
    prior = trial.get("commissioning", {}).get("events", []) + trial["events"][:start]
    seen = {sha256(bytes.fromhex(event[-1])).digest() for event in prior if event[1] in ("a", "b")}
    previous = trial["watch"][1]["completed_ms"]
    restored = ("b", "b") if trial["pathMode"] == "symmetric" else ("a", "b")
    for window, action, path in zip(trial["controls"], ("off", "on"), (("a", "a"), restored)):
        events = trial["events"][window["start"]:window["end"]]
        rows = window["rows"]
        assert sorted(row["role"] for row in rows) == ["always_on", "sleepy"]
        for row in rows:
            assert row["action"] == action and row["transport"] == "ipc"
            assert row["subscribed"] is True and row["transitioned"] is True
            assert row["before"] is (action == "off") and row["on"] is (action == "on")
            assert row["fabric"] == trial["watch"][0]["fabric"]
            assert row["binding"] == trial["watch"][0]["binding"]
            assert previous < row["started_ms"] < row["completed_ms"]
            previous = row["completed_ms"]
            if action == "off":
                assert (previous + 1) * 10**6 <= markers["restore"]
            else:
                assert row["started_ms"] * 10**6 > markers["restore"]
        _match(capture(events), (host, first, second), macs, path, rows, seen)
    print("PASS  four controls matched the continuous handoff and independent command windows")
print("PASS  timed subscriptions matched synthetic", result["path_mode"],
      "handoff with both inbound retries", result["retries"])
