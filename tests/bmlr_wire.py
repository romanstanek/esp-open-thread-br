"""Replay synthetic tap frames and optional actual Nexus/lwIP output."""
from io import BytesIO
from ipaddress import IPv6Address
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from test_mdns_pcap import ARP, frame, header, record

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from bmlr_wire import verify

MESH = "fd12:1234::/64"
GROUP = "ff35:40:fd01::1234"
DEST = IPv6Address("ff32:40:fd12:1234::3")
A = "02:00:00:00:00:01", "fe80::a"
B = "02:00:00:00:00:02", "fe80::b"
POST = (b"\x52\x02\xab\xcdxy\xb1b\x03bmr\xff\x0e\x10" + IPv6Address(GROUP).packed +
        b"\x0b\x04\x00\x00\x01\x2c")


def packet(sender=A, payload=POST, *, hops=1, tags=(), ports=(61631, 61631)):
    mac, local = sender
    raw = frame(payload, IPv6Address(local), DEST, ports, hops, tags)
    return b"\x33\x33" + DEST.packed[-4:] + bytes.fromhex(mac.replace(":", "")) + raw[12:]


def evidence(frames, sender=A, start=0):
    data = header() + record(ARP) + b"".join(record(raw, start+i) for i, raw in enumerate(frames))
    return BytesIO(data), *sender


def reject(frames, after=None, who=B, start=5):
    try:
        verify(MESH, GROUP, 300, evidence(frames), evidence(after, who, start) if after is not None else None)
    except ValueError:
        return
    raise AssertionError("invalid notification accepted")


good = packet()
for tags in ((), (0x8100,), (0x88a8, 0x8100)):
    result = verify(MESH, GROUP, 300, evidence([packet(tags=tags)]),
                    evidence([packet(B, tags=tags)], B, 5))
    assert result == dict(notifications=1, timeout_s=300, survivor_notifications=1, notification_gap_ns=5000)
reject([])
reject([good, good])
reject([good], [packet(B)], start=0)
reject([good], [packet(B, tags=(0x8100,))])
for who in (A, (A[0], B[1]), (B[0], A[1])):
    reject([good], [packet(who)], who)
for raw in (packet(B), packet(hops=2), packet(ports=(61630, 61631)), packet(ports=(61631, 61632)),
            good[:-1], b"\0" + good[1:], good[:-1] + b"\0"):
    reject([raw])
for i in (0, 1, 6, 7, 8, 10, 12, 13, 14, 30, 31, 32, 35, 36):
    bad = bytearray(POST)
    bad[i] ^= 1
    reject([packet(payload=bad)])
reject([good, packet(payload=POST + b"\x00")])
with TemporaryDirectory() as work:
    command = [sys.executable, str(Path(sys.path[0]) / "bmlr_wire.py"), MESH, GROUP, "300"]
    for filename, sender, start in (("first", A, 0), ("second", B, 1)):
        path = Path(work) / filename
        path.write_bytes(evidence([packet(sender)], sender, start)[0].read())
        if start:
            command.append("--after")
        command.extend([str(path), *sender])
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    assert '"notification_gap_ns": 1000' in result.stdout
    result = subprocess.run(command[:-1] + [A[1]], capture_output=True, text=True)
    assert result.returncode == 1 and not result.stdout
    assert not any(secret in result.stderr for secret in (*A, *B, MESH, GROUP, work))
print("PASS  BMLR source, CoAP path, TLVs, timeout, checksum, replay and ordered primary change")

if len(sys.argv) == 2:
    for seed in (1, 3, 56):
        log = subprocess.check_output([sys.argv[1]], text=True, timeout=60,
                                      env=dict(os.environ, OPENBR_BMLR_FIXTURE="1", OT_NEXUS_SEED=str(seed)))
        prefix, = [line.split()[1] for line in log.splitlines() if line.startswith("bmlr_prefix ")]
        mesh = str(IPv6Address(bytes.fromhex(prefix) + bytes(8))) + "/64"
        frames = [bytes.fromhex(line.split()[1]) for line in log.splitlines() if line.startswith("bmlr_frame ")]
        assert len(frames) >= 2
        assert verify(mesh, GROUP, 300, evidence(frames))["notifications"] == len(frames)
        print(f"PASS  seed {seed} verified {len(frames)} Nexus/lwIP BMLR frames with synthetic tap timestamps")
