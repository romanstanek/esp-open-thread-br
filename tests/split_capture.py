"""Replay native Nexus mDNS frames through the Ethernet trial verifier."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from ipaddress import IPv6Address
import os
from pathlib import Path
import re
from statistics import median
import subprocess

from test_mdns_pcap import header, record
from discovery_trial import GROUP, QUERY
from mdns_pcap import packets
from mdns_wire import AAAA, PTR, SRV, TXT, records, require
from split_wire import WithdrawalWindow, verify, withdrawal_deadline


def replay(output):
    phases = {name: bytearray() for name in ("both", "disabled", "restored", "pre", "withdrawn")}
    sources = {}
    missed = bytearray()
    probes = dict.fromkeys(phases, 0)
    last = 0
    order = []
    for line in output.splitlines():
        if not line.startswith("mdns phase="):
            continue
        match = re.fullmatch(r"mdns phase=(\w+) ms=(\d+) source=([012]) ip=([0-9a-f]+)", line)
        require(match, "malformed Nexus trace")
        phase, stamp, node, raw = match.groups()
        ms, node, ip = int(stamp), int(node), bytes.fromhex(raw)
        require(ms >= last and phase in phases, "unexpected capture timeline")
        if not order or order[-1] != phase:
            order.append(phase)
        last = ms
        require(ip[6:8] == b"\x11\x40" and ip[24:40] == GROUP.packed, "unexpected Nexus UDP header")
        src = IPv6Address(ip[8:24])
        require(sources.setdefault(node, src) == src, "Nexus source changed")
        if node == 2:
            probes[phase] += 1
            require(ip[48:] == QUERY, "browser sent a different query")
        # Nexus uses hop limit 64 for all infrastructure UDP. Model the
        # Ethernet envelope and mDNS hop limit only, retaining UDP checksum.
        ethernet = bytes.fromhex("3333000000fb0200000000") + bytes([node + 1]) + b"\x86\xdd"
        frame = ethernet + ip[:7] + b"\xff" + ip[8:]
        item = record(frame, sec=ms // 1000, frac=ms % 1000 * 1000)
        phases[phase] += item
        # A tap that misses the departing gateway after removal still
        # sees the survivor answer both probes after cache expiry.
        if phase == "withdrawn" and node != 1:
            missed += item
    require(len(sources) == 3 and order == list(phases), "incomplete Nexus trace")
    require(list(probes.values()) == [1, 2, 2, 2, 2], "unexpected probe count")
    browser = sources[2]
    routers = [(sources[0], "desk", "left", "12345", "v=1", "fd31:42:1::1"),
               (sources[1], "lamp", "right", "12346", "v=2", "fd31:42:1::2")]

    def capture(*names):
        return BytesIO(header() + b"".join(phases[name] for name in names))

    args = "_demo._udp", routers
    window = WithdrawalWindow()
    verify(capture("both"), *args, window=window)
    verify(capture("disabled"), *args, disabled=browser)
    verify(capture("restored"), *args, restored=browser, window=window)
    verify(capture("pre"), *args, restored=browser, window=window)
    departure = capture("pre", "withdrawn")
    deadline = withdrawal_deadline(departure, *args, browser, window=window)
    require(deadline is not None, "missing native lamp goodbye")
    departure.seek(0)
    verify(departure, *args, withdrawn=browser, window=window)

    loss = BytesIO(header() + phases["pre"] + missed)
    require(withdrawal_deadline(loss, *args, browser) is None, "scheduled probes without a goodbye")
    loss.seek(0)
    try:
        verify(loss, *args, withdrawn=browser, window=window)
    except ValueError:
        pass
    else:
        raise ValueError("surviving answers alone accepted as withdrawal")

    def latency(name, count):
        # Time to the final required RR after the first probe. The wire
        # checker above validates the values and ownership separately.
        start = None
        seen = set()
        for now, src, _, packet in packets(capture(name)):
            if src == browser:
                if start is not None:
                    break
                start = now
            elif start is not None:
                for owner, kind, ttl, _ in records(packet):
                    if ttl and ((kind == PTR and owner == (b"_demo", b"_udp", b"local")) or
                                (kind in (SRV, TXT) and owner[0] in (b"desk", b"lamp")) or
                                (kind == AAAA and owner in ((b"left", b"local"), (b"right", b"local")))):
                        seen.add((src, kind))
                if len(seen) == 4 * count:
                    return (now - start) // 10**6
        raise ValueError(f"{name}: incomplete first browse")

    return latency("restored", 2), latency("withdrawn", 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--seeds", type=int, default=5)
    args = parser.parse_args()
    if args.seeds < 1:
        parser.error("expected positive seed count")

    def run(seed):
        result = subprocess.run([args.build.resolve() / "openbr-srp-split", "--split-wire"],
                                env=dict(os.environ, OT_NEXUS_SEED=str(seed)), text=True,
                                capture_output=True, timeout=30)
        try:
            require(result.returncode == 0, result.stderr[-500:])
            return replay(result.stdout)
        except ValueError as error:
            raise ValueError(f"Nexus split capture seed {seed}: {error}") from error

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(run, range(1, args.seeds + 1)))
    for name, times in zip(("restored", "withdrawn"), zip(*results)):
        print(f"{name} complete browse ms min={min(times)} median={median(times)} max={max(times)}")
    print(f"PASS  Nexus mDNS restart and post-expiry withdrawal through Ethernet replay ({args.seeds} seeds)")


if __name__ == "__main__":
    main()
