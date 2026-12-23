"""Replay Nexus IPv6 datagrams on synthetic Ethernet with the physical tap reader."""
from io import BytesIO
from ipaddress import IPv6Address
import os
from pathlib import Path
import subprocess
import sys

from test_mdns_pcap import header, record

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from handoff_wire import analyze


# Nexus uses 02:00 followed by a big-endian node ID.
def mac(node):
    return b"\x02\x00" + int(node).to_bytes(4, "big")


def replay(binary, mode, *args, seed=4):
    result = subprocess.run([binary, mode, *args], capture_output=True, timeout=30, check=True,
                            env=dict(os.environ, OT_NEXUS_SEED=str(seed), OPENBR_STOP_TAP="1"))
    frames = bytearray(header(nano=True))
    host = peer = router = None
    for line in result.stdout.splitlines():
        if not line.startswith(b"tap "):
            continue
        _, micros, source, dest, raw = line.split()
        packet = bytes.fromhex(raw.decode())
        seconds, fraction = divmod(int(micros), 1_000_000)
        dst = mac(dest)
        if packet[40] == 134:
            router = IPv6Address(packet[8:24])
            dst = bytes.fromhex("333300000001")
        if packet[40] == 128 and host is None:
            host, peer = IPv6Address(packet[8:24]), IPv6Address(packet[24:40])
        frames.extend(record(dst + mac(source) + b"\x86\xdd" + packet, fraction * 1000, seconds))
    assert router and host and peer
    nodes = next(line for line in result.stdout.splitlines() if line.startswith(b"nodes ")).split()[1:]
    trace = "".join(line + "\n" for line in result.stdout.decode().splitlines() if line.startswith("drop_trace="))
    def read(withdraw):
        return analyze(BytesIO(frames), host, peer, [mac(node).hex(":") for node in nodes], 24,
                       1232 if "--mtu" in args else 8, withdraw_router=withdraw,
                       drop_trace=trace if withdraw else None)

    if not args and mode == "ingress" and seed == 4:
        # On this seed the simulator processes request and reply 17 at
        # the same instant. Do not invent extra timestamp precision.
        try:
            read(None)
        except ValueError as error:
            assert "ambiguous echo reply" in str(error)
        else:
            raise AssertionError("zero-time echo accepted")
        print("PASS  simulated tap rejects tied request and reply")
        return
    if not args and mode in ("ingress", "return"):
        # The immediate request and withdrawal share a clock tick. The
        # echo-only diagnosis is still usable but their order is unknown.
        echo = read(None)
        assert echo["replies"] == 23 and echo["missing_old" if mode == "ingress" else "missing_new"] == [9]
        try:
            read(router)
        except ValueError as error:
            assert "ambiguous advertisement" in str(error)
        else:
            raise AssertionError("timing tie accepted")
        print(f"PASS  simulated tap {mode} locates loss and rejects tied RA")
        return
    report = read(router)
    before = args == ("--after", "30", "--mtu")
    lost = before or (mode == "return" and args == ("1",))
    drops = report["drop_trace"]
    assert drops["rejected"] == ([9] if lost else [])
    if lost:
        # The lwIP host build samples sys_now() in ms. Nexus separately
        # reports microseconds from its own clock at the same callbacks.
        us = int(next(line.split(b"=")[1] for line in result.stdout.splitlines()
                      if line.startswith(b"rejected after_us=")))
        assert drops["first_seq"] == 9 and abs(drops["first_us"] - us) < 1000
    assert report["sustained"] and report["replies"] == (23 if lost else 24)
    assert report["first_new_request"] == {"staged": 6, "ingress": 10}.get(mode, 9)
    ra = report["withdrawal_ra"]
    assert not ra["old_requests_after"] and not ra["old_replies_after"]
    unanswered = {"old": [], "new": []}
    if before:
        assert b"phase=reply" in result.stdout and b"seq9=stale-return" in result.stdout
        assert ra["observed_ns"] - report["probes"][9]["sent_ns"] == 30_000_000
        unanswered["old" if mode == "ingress" else "new"] = [9]
    assert ra["unanswered_before"] == unanswered
    assert not ra["missing_old_after"]
    assert ra["missing_new_after"] == ([9] if lost and not before else [])
    if lost and not before:
        assert ra["first_new_after_ns"] == 1_000_000
    if "--in-flight" in args:
        assert ra["replies_crossing"] == [9]
    else:
        assert not ra["replies_crossing"]
    print(f"PASS  simulated tap {mode} {report['payload_bytes']} bytes, {report['replies']}/24 replies, "
          f"unanswered before {unanswered}, missing after {ra['missing_new_after']}, crossing {ra['replies_crossing']}")


if __name__ == "__main__":
    executable = Path(sys.argv[1]) / "openbr-stop-path"
    replay(executable, "ingress")
    replay(executable, "ingress", seed=1)
    replay(executable, "return")
    replay(executable, "return", "1")
    replay(executable, "settled")
    replay(executable, "settled", "--mtu")
    replay(executable, "return", "--in-flight", "--mtu")
    replay(executable, "staged", "--in-flight", "--mtu")
    replay(executable, "ingress", "--after", "30", "--mtu", seed=16)
    replay(executable, "return", "--after", "30", "--mtu", seed=2)
