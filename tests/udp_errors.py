"""Wrap pinned lwIP's actual IPv6 packets in synthetic Ethernet records."""
from io import BytesIO
import os
from pathlib import Path
import struct
import subprocess
import sys

from test_mdns_pcap import header, record

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from udp_errors import verify

client = "02:00:00:00:00:01"
router = "02:00:00:00:00:02"
peer = "fd5a:33b4:1701:2::1234"
log = subprocess.check_output([sys.argv[1]], text=True, env=dict(os.environ, OPENBR_UDP_ERROR_FIXTURE="1"))
rows = [line.split() for line in log.splitlines() if line.startswith(("REQUEST ", "RESPONSE "))]
assert [label for label, _ in rows] == ["REQUEST", "RESPONSE"] * 2
packets = [bytes.fromhex(data) for _, data in rows]


def check(ips, times=(1, 2, 3, 4), vlans=(1,) * 4, reverse=False, expected=True):
    data = header()
    for i, ip in enumerate(ips):
        macs = client + router if (i % 2) ^ reverse else router + client
        frame = bytes.fromhex(macs.replace(":", "")) + struct.pack("!HHH", 0x8100, vlans[i], 0x86dd) + ip
        data += record(frame, sec=times[i])
    try:
        verify(BytesIO(data), peer, client, router)
    except ValueError:
        if expected:
            raise
    else:
        assert expected, "invalid capture accepted"


check(packets)
peer_reply = packets[0][:8] + packets[0][24:40] + packets[0][8:24] + packets[0][42:44] + packets[0][40:42] + packets[0][44:]
check(packets + [peer_reply], times=range(5), vlans=(1,) * 5, expected=False)
check(packets, times=(1, 2, 11, 12), expected=False)
check(packets[:-1], expected=False)
check(packets, times=(1, 1, 2, 3), expected=False)
check(packets, times=(1, 2, 3, 6), expected=False)
check(packets, vlans=(1, 1, 2, 2), expected=False)
check(packets, reverse=True, expected=False)
check(packets[:2] * 2, expected=False)
for index, offset, repair in [(0, 6, False), (2, 7, False), (2, 48, False), (1, 40, True),
                              (1, 41, True), (1, 7, False), (1, 42, False), (3, 47, True), (3, 55, True),
                              (3, -1, True)]:
    altered = packets.copy()
    ip = bytearray(altered[index])
    ip[offset] ^= 1
    if repair:
        ip[42:44] = bytes(2)
        body = ip[8:40] + struct.pack("!II", len(ip) - 40, 58) + ip[40:]
        ip[42:44] = struct.pack("!H", 65535 - sum(x for x, in struct.iter_unpack("!H", body)) % 65535)
    altered[index] = bytes(ip)
    check(altered, expected=False)
print("PASS  checked manual UDP boundary captures against lwIP and rejected altered evidence")
