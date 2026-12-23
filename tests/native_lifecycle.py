"""Replay native OpenThread DNS payloads inside synthetic Ethernet frames."""
from io import BytesIO
from ipaddress import IPv6Address
from pathlib import Path
import sys

from test_mdns_pcap import ARP, GROUP, frame, header, record
from reverse_thread import verify_lifecycle

PROXY = IPv6Address("fe80::1")
SOURCE = IPv6Address("fe80::2")


def replay(lines):
    lines = iter(lines)
    for silent in (False, True):
        replay_trial(lines, silent)
    if any(line.startswith(("LAN_ADDRESS ", "MARK ", "TRACE_END ", "REVERSE ")) for line in lines):
        raise ValueError("unexpected extra trial")


def replay_trial(lines, silent):
    markers = {}
    address = None
    capture = BytesIO()
    capture.write(header(nano=True))
    for line in lines:
        if line.startswith("LAN_ADDRESS "):
            if address is not None:
                raise ValueError("overlapping trials")
            _, address = line.split()
        elif line.startswith("MARK "):
            _, phase, ms = line.split()
            if phase in markers:
                raise ValueError("duplicate phase")
            markers[phase] = int(ms) * 10**6
        elif line.startswith("REVERSE "):
            _, ms, sender, unicast, payload = line.split()
            src, peer = {"proxy": (PROXY, SOURCE), "publisher": (SOURCE, PROXY)}[sender]
            dst = peer if int(unicast) else GROUP
            raw = bytearray(frame(bytes.fromhex(payload), src, dst))
            raw[11] = src.packed[-1]
            if dst == peer:
                raw[:6] = bytes.fromhex("0200000000") + peer.packed[-1:]
            sec, frac = divmod(int(ms), 1000)
            capture.write(record(raw, frac * 10**6, sec))
        elif line.startswith("TRACE_END "):
            # Represent the simulator's capture boundary with a non-mDNS frame.
            _, ms = line.split()
            sec, frac = divmod(int(ms), 1000)
            capture.write(record(ARP, frac * 10**6, sec))
            break
    else:
        raise ValueError("missing trace end")
    capture.seek(0)
    verify_lifecycle(capture, SOURCE, PROXY, "09ab12ef", address, markers, silent=silent)


if __name__ == "__main__":
    with Path(sys.argv[1]).open() as log:
        replay(log)
    print("PASS  native reverse discovery over simulated Ethernet with disabled, withdrawal and silent expiry controls")
