"""Replay Nexus IPv6 datagrams on synthetic Ethernet with the physical tap reader."""
import argparse
from collections import Counter
from io import BytesIO
from ipaddress import IPv6Address
import os
from pathlib import Path
import subprocess
import sys

from test_mdns_pcap import header, record

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from handoff_wire import analyze, parse_drops, parse_returns


# Nexus uses 02:00 followed by a big-endian node ID.
def mac(node):
    return b"\x02\x00" + int(node).to_bytes(4, "big")


def replay(binary, mode, *args, seed=4, sweep=False):
    result = subprocess.run([binary, mode, *args], capture_output=True, timeout=30, check=True,
                            env=dict(os.environ, OT_NEXUS_SEED=str(seed), OPENBR_STOP_TAP="1"))
    frames = bytearray(header(nano=True))
    host = peer = router = None
    nodes, = [line.split()[1:] for line in result.stdout.splitlines() if line.startswith(b"nodes ")]
    size = 1232 if "--mtu" in args else 8
    identifiers = set()
    egress = 0
    arrivals = set()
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
        if packet[40] in (128, 129):
            identifiers.add(int.from_bytes(packet[44:46], "big"))
        if packet[40] == 129:
            seq = int.from_bytes(packet[46:48], "big")
            assert seq not in arrivals and source in nodes[1:] and dest == nodes[0]
            arrivals.add(seq)
        if packet[40] == 129 and source == nodes[2]:
            bit = 1 << int.from_bytes(packet[46:48], "big")
            assert dest == nodes[0] and not egress & bit
            egress |= bit
        frames.extend(record(dst + mac(source) + b"\x86\xdd" + packet, fraction * 1000, seconds))
    assert router and host and peer
    identifier, = identifiers
    trace = "".join(line + "\n" for line in result.stdout.decode().splitlines() if line.startswith("drop_trace="))
    returning = "".join(line + "\n" for line in result.stdout.decode().splitlines()
                        if line.startswith("return_trace="))
    # The synthetic LAN never drops local outputs. Check the actual tap
    # sources even when tied timestamps preclude an ordered replay.
    seen, admitted, accepted, failed, elapsed = parse_returns(returning, identifier, size, 24)
    assert seen == admitted == accepted == egress and not failed and elapsed == 24_000_000

    def read(withdraw, evidence=returning):
        return analyze(BytesIO(frames), host, peer, [mac(node).hex(":") for node in nodes], 24,
                       size, withdraw_router=withdraw, return_trace=evidence, return_router="new",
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
        assert echo["return_trace"]["missing_by_stage"]["not_seen"] == [9]
        try:
            read(router)
        except ValueError as error:
            assert "ambiguous advertisement" in str(error)
        else:
            raise AssertionError("timing tie accepted")
        print(f"PASS  simulated tap {mode} locates loss and rejects tied RA")
        return
    if sweep:
        # Account for every sequence independently of the console records.
        assert args == ("--after", "30", "--mtu")
        missing = set(range(24)) - arrivals
        assert not missing or (mode != "staged" and missing == {9})
        rejected, _, _ = parse_drops(trace, identifier, size, 24)
        assert rejected == sum(1 << seq for seq in missing)
        assert (b"seq9=stale-return " in result.stdout) == bool(missing)
        if mode == "staged":
            assert egress & (1 << 9)
        report = read(router)
        probe = report["probes"][9]
        assert report["withdrawal_ra"]["observed_ns"] - probe["sent_ns"] == 30_000_000
        assert report["replies"] == len(arrivals) and report["sustained"]
        assert report["return_trace"]["missing_by_stage"]["not_seen"] == sorted(missing)
        if missing:
            assert b"phase=reply" in result.stdout
            assert report["withdrawal_ra"]["unanswered_before"][probe["request"]] == [9]
            return "rejected"
        return probe["reply"]

    report = read(router)
    before = args == ("--after", "30", "--mtu")
    lost = before or (mode == "return" and args == ("1",))
    drops = report["drop_trace"]
    assert drops["rejected"] == ([9] if lost else [])
    assert report["return_trace"]["missing_by_stage"]["not_seen"] == ([9] if lost else [])
    # Clearing a real output or claiming a departing rejection on the
    # survivor is locally consistent, but contradicts independent evidence.
    if mode == "settled" or lost:
        wrong = accepted | (1 << 9) if lost else accepted & (accepted - 1)
        altered = returning.replace(f"={accepted:016x} ", f"={wrong:016x} ")
        assert altered != returning
        try:
            read(router, altered)
        except ValueError as error:
            assert ("contradicts other gateway" if lost else "without matching gateway output") in str(error)
        else:
            raise AssertionError("accepted inconsistent survivor output")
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


def sweep_after(executable):
    counts = {mode: Counter() for mode in ("ingress", "return", "staged")}
    for seed in range(1, 101):
        for mode, counter in counts.items():
            outcome = replay(executable, mode, "--after", "30", "--mtu", seed=seed, sweep=True)
            counter[outcome] += 1
    for mode, counter in counts.items():
        print(mode, dict(counter))
    assert counts["ingress"]["rejected"] and counts["return"]["rejected"]
    assert not counts["staged"]["rejected"] and counts["staged"]["new"]
    print("PASS  matched gateway traces and full-size Ethernet egress across 100 seeds per mode")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    options = parser.parse_args()
    executable = options.build / "openbr-stop-path"
    if options.sweep:
        sweep_after(executable)
        sys.exit()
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
