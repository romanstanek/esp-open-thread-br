"""Replay two actual IPC address sets using synthetic Ethernet paths.

Keep the simulator's UDP endpoints, timestamps, command records and
payloads unchanged. Only Ethernet, IPv6 and UDP framing is synthetic.
"""
from io import BytesIO
from ipaddress import IPv6Address
import json
import sys

from test_mdns_pcap import frame, header, record
from matter_commands import verify


HOST = IPv6Address("fd5a:33b4:1701:1::2")
OLD = (IPv6Address("fd5a:33b4:1701:2::3"), IPv6Address("fd5a:33b4:1701:2::4"))
NEW = (IPv6Address("fd5a:33b4:1701:3::3"), IPv6Address("fd5a:33b4:1701:3::4"))
MACS = ("02:00:00:00:00:01", "02:00:00:00:00:02", "02:00:00:00:00:03")
CLIENT, A, B = (bytes.fromhex(mac.replace(":", "")) for mac in MACS)


def capture(events, peers, gateway):
    stream = BytesIO()
    stream.write(header(nano=True))
    for ms, src, sport, dst, dport, payload in events:
        src, dst = IPv6Address(src), IPv6Address(dst)
        outbound = src == HOST
        assert (dst in peers if outbound else dst == HOST and src in peers)
        packet = frame(bytes.fromhex(payload), src, dst, (sport, dport), hops=64 if outbound else 63)
        macs = gateway + CLIENT if outbound else CLIENT + B
        sec, fraction = divmod(ms, 1000)
        stream.write(record(macs + packet[12:], fraction * 1_000_000, sec))
    stream.seek(0)
    return stream


def commands(part):
    return "".join(json.dumps(row) + "\n" for row in part["rows"])


initial, later = json.load(sys.stdin)
report = verify(capture(later["events"], NEW, B), HOST, *NEW, MACS, ("b", "b"), commands(later),
                expected_transport="ipc", retained_from=commands(initial), paired_peers=OLD,
                paired_capture=capture(initial["events"], OLD, A), paired_path=("a", "b"))
assert report["thread_prefix_changed"] and report["paired_capture_verified"] and report["retained_control"]
assert report["transport"] == "ipc" and len(report["commands"]) == 4
print("PASS  original and renumbered IPC commands replayed on synthetic A/B and B/B paths")
