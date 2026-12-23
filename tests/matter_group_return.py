"""Offline CLI checks using synthetic public headers, opaque data and Ethernet frames."""
from hashlib import sha256
from ipaddress import IPv6Address
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
import tempfile
import unittest

from test_mdns_pcap import frame, header, record
ports = run_path(str(Path(__file__).with_name("matter_ports.py")))
HOST, FIRST, SECOND, MACS, HOST_MAC, GW_A, GW_B, PORT, TOOLS = (ports[key] for key in
    ("HOST", "FIRST", "SECOND", "MACS", "HOST_MAC", "GW_A", "GW_B", "PORT", "TOOLS"))

OLD = (FIRST, SECOND)
NEW = tuple(map(IPv6Address, ("fd00:3::5", "fd00:3::6")))
GROUP = IPv6Address("ff35:40:fd00::100:1234")


def fixture(root, peers, on, gateway):
    start = 1000 if on else 2000
    path = root / ("on" if on else "off")
    body = b"\x06\x01\x02\x81" + bytes([on]) * 40
    row = dict(transport="node-udp6", role="both", action="group-on" if on else "group-off",
               group=str(GROUP), states=[], subscribed=True, fabric="ab" * 8, port=PORT,
               binding=sha256(b"".join(ip.packed for ip in (HOST, *peers)) + PORT.to_bytes(2, "big")).hexdigest(),
               started_ms=start, invoked_ms=start+10, changed_ms=[start+20, start+20], completed_ms=start+30,
               group_sha256=sha256(body).hexdigest(), unicast=[])
    frames = []

    def add(offset, data, peer, inbound=False):
        src, dst, ports = (peer, HOST, (5540, PORT)) if inbound else (HOST, peer, (PORT, 5540))
        mac = b"\x33\x33" + peer.packed[-4:] if peer.is_multicast else gateway
        raw = frame(data, src, dst, ports, hops=8 if peer.is_multicast else 63)
        eth = HOST_MAC + mac if inbound else mac + HOST_MAC
        frames.append((offset, record(eth + raw[12:], offset * 10**6, start // 1000)))

    add(10, body, GROUP)
    for i, (role, addr) in enumerate(zip(("always_on", "sleepy"), peers)):
        row["states"].append(dict(role=role, endpoint=i+1, before=not on, on=on))
        totals = dict(role=role)
        for direction, offsets in (("outbound", (1,)), ("inbound", (2, 15))):
            digest = sha256()
            for offset in offsets:
                data = bytes([0, 1, 0, 0, on, i, offset]) + bytes(32)
                digest.update(len(data).to_bytes(2, "big") + data)
                add(offset, data, addr, direction == "inbound")
            totals[direction] = dict(count=len(offsets), sha256=digest.hexdigest())
        row["unicast"].append(totals)
    path.write_bytes(header(nano=True) + b"".join(packet for _, packet in sorted(frames)))
    path.with_suffix(".json").write_text(json.dumps(row))
    return [str(path), str(path.with_suffix(".json"))]


class GroupReturn(unittest.TestCase):
    def test_replay(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            tap, log = fixture(root, OLD, True, GW_A)
            base = [sys.executable, TOOLS / "matter_group_wire.py", tap, str(HOST), *map(str, OLD),
                    "--macs", *MACS, "--command", log]
            def run(extra, code=0):
                p = subprocess.run(base + extra, capture_output=True, text=True, timeout=5)
                self.assertEqual(p.returncode, code, p.stderr)
                for token in (*MACS, folder, *map(str, (HOST, GROUP, *OLD, *NEW)), "Traceback"):
                    self.assertNotIn(token, p.stdout + p.stderr)
                if code:
                    self.assertFalse(p.stdout)
                else:
                    return json.loads(p.stdout)

            self.assertEqual(run([])["action"], "group-on")
            moved = ["--after-peers", *map(str, NEW)]
            run(moved, 2)
            for peers in (OLD, NEW):
                after = ["--after", *fixture(root, peers, False, GW_B), "--survivor", "b"]
                self.assertEqual(run(after + (moved if peers == NEW else []))["renumbered"], peers == NEW)
                run(after + (moved if peers == OLD else []), 2)
                run(after + ["--after-peers", *map(str, reversed(NEW))], 2)
                run(after + ["--after-peers", *map(str, OLD)], 2)
                run(after[:-2] + moved, 2)


if __name__ == "__main__":
    unittest.main()
