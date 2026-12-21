"""Exercise the real report CLI on synthetic dual- and triple-publisher runs."""
import ipaddress
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

TOOL = Path(__file__).resolve().parents[1] / "tools/route-expiry.py"
OMR = "fd12:3456:789a:1::/64"
START = 1_800_000_000
A, B, C = "fe80::a", "fe80::b", "fe80::c"


def ra(hop, lifetime):
    # Default-router lifetime zero, long-lived Ethernet PIO and two RIOs.
    # Only the second RIO supplies the tested OMR deadline.
    ip = ipaddress.IPv6Address
    pair = ip(hop).packed + ip("ff02::1").packed
    msg = struct.pack("!BBHBBHII", 134, 0, 0, 64, 0, 0, 0, 0)
    msg += struct.pack("!BBBBIII16s", 3, 4, 64, 192, 7200, 3600, 0, ip("fdca:fe::").packed)
    for prefix, seconds in (("fd99::/64", 3600), (OMR, lifetime)):
        network = ipaddress.IPv6Network(prefix)
        msg += struct.pack("!BBBBI8s", 24, 2, 64, 8, seconds, network.network_address.packed[:8])
    data = pair + struct.pack("!II", len(msg), 58) + msg
    total = sum(n for n, in struct.iter_unpack("!H", data))
    while total >> 16:
        total = (total >> 16) + (total & 65535)
    msg = msg[:2] + struct.pack("!H", 65535 - total) + msg[4:]
    ethernet = bytes.fromhex("3333000000010200000000") + ip(hop).packed[-1:]
    return ethernet + struct.pack("!HHHIHBB", 0x8100, 320, 0x86dd, 6 << 28, len(msg), 58, 255) + pair + msg


def run(root, records, changes, expected, message):
    capture = root / "test.pcap"
    samples = root / "samples.jsonl"
    with capture.open("wb") as f:
        f.write(struct.pack(">IHHIIII", 0xa1b23c4d, 2, 4, 0, 0, 65535, 1))
        for second, hop, lifetime in records:
            frame = ra(hop, lifetime)
            f.write(struct.pack(">IIII", START + second, 250000000, len(frame), len(frame)))
            f.write(frame)
    with samples.open("w") as f:
        active = []
        for second in range(1932):
            active = changes.get(second, active)
            # Includes samples exactly coincident with advertisements.
            row = dict(at=START + second + 0.25, interface="en0", prefix=OMR, gateways=active)
            print(json.dumps(row), file=f)
    result = subprocess.run([sys.executable, TOOL, "report", samples, capture],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == expected and message in result.stdout, (result.stdout, result.stderr)


with tempfile.TemporaryDirectory() as tmp:
    folder = Path(tmp)
    ads = [(1, A, 1800), (2, B, 1800), (120, B, 1800)]
    selected = {1: [A], 60: [A, B], 61: [B], 1921: []}
    run(folder, ads, selected, 0, "between +1920.00s and +1921.00s")
    run(folder, ads, {**selected, 121: [], 123: [B]}, 2, "INTERRUPTED")
    run(folder, ads, {**selected, 1805: [A], 1806: [B]}, 1, "STALE")
    run(folder, ads + [(140, C, 1780)], {**selected, 141: [C]}, 0, "consistent")
    run(folder, ads + [(140, C, 1780)], {**selected, 139: [C]}, 2, "before matching")
    run(folder, ads + [(140, B, 0), (141, B, 1779)], selected, 2, "Explicit withdrawal")
print("PASS  simulated 32-minute VLAN expiry CLI, overlapping publishers and three-hop selection")
