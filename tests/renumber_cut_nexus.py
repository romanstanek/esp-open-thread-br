"""Replay actual Nexus Ethernet advertisements, without inventing host routes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from ipaddress import IPv6Address, IPv6Network
import os
from pathlib import Path
import re
from struct import unpack_from
import subprocess
from tempfile import TemporaryDirectory

from test_mdns_pcap import header, record
from renumber_cut import advertisements, check_peer_routes

if not __debug__:
    raise RuntimeError("Nexus renumbering replay requires Python assertions")

MS = 1_000_000
SECOND = 1000 * MS
OLD, NEW = map(IPv6Network, ("fd11:1111::/64", "fd22:2222::/64"))
# renumber.cpp creates the independent leader first, then routers A and B.
MACS = ("02:00:00:00:00:01", "02:00:00:00:00:02")
ROUTERS = tuple(map(IPv6Address, ("fe80::ff:fe00:1", "fe80::ff:fe00:2")))


def ethernet(data):
    """Decode the pinned Nexus PCAPNG layout only, retaining microsecond times."""
    offset = 0
    links = []
    while offset < len(data):
        kind, length = unpack_from("<II", data, offset)
        assert length >= 12 and length % 4 == 0 and offset + length <= len(data)
        block = data[offset:offset+length]
        assert unpack_from("<I", block, length-4)[0] == length
        if offset == 0:
            assert kind == 0x0a0d0d0a and unpack_from("<IHH", block, 8) == (0x1a2b3c4d, 1, 0)
        elif kind == 1:
            # No IDB options, hence default timestamp resolution 10^-6.
            assert length == 20
            links.append(unpack_from("<H", block, 8)[0])
        else:
            assert kind == 6 and links == [283, 1] and length >= 32
            index, hi, lo, size, original = unpack_from("<5I", block, 8)
            assert index in (0, 1) and size == original and size <= length - 32
            if index == 1:
                yield ((hi << 32) | lo) * 1000, block[28:28+size]
        offset += length


def run(binary, seed, trel):
    with TemporaryDirectory() as tmp:
        capture = Path(tmp) / "radio.pcapng"
        mode = [] if trel else ["--radio-only"]
        result = subprocess.run([Path(binary).resolve(), *mode, "--power-cut", "--through-deadline"], cwd=tmp,
                                text=True, capture_output=True, check=True, timeout=30,
                                env=dict(os.environ, OT_NEXUS_SEED=str(seed), OT_NEXUS_PCAP_FILE=str(capture)))
        frames = list(ethernet(capture.read_bytes()))
    return verify_cut(frames, result.stdout, OLD, NEW)


def verify_cut(frames, output, old, new, *, return_frames=()):
    assert "PASS  silent power cut" in output
    assert "PASS  survivor advertises NEW and sleepy child answers only NEW beyond A deadline" in output
    raw = BytesIO(header(nano=True) + b"".join(record(frame, ns % SECOND, ns // SECOND)
                                              for ns, frame in frames))
    measurements = dict(re.findall(r"\b([a-z_]+)=([0-9]+)", output))
    cut = int(measurements["cut_ms"]) * MS
    start, end = frames[0][0], frames[-1][0]
    # Bind the narrower-route check to the actual simulated child.
    addresses, = re.findall(r"^tap child_old=(\S+) child_new=(\S+)$", output, re.M)
    old_peer, new_peer = map(IPv6Address, addresses)
    # The cut itself must remain silent. Use the complete capture for
    # peer-route checks even when A powers up later in the same run.
    routes = raw
    if return_frames:
        routes = BytesIO(raw.getvalue() + b"".join(record(frame, ns % SECOND, ns // SECOND)
                                                   for ns, frame in return_frames))
    assert check_peer_routes(routes, (old, new), old_peer, new_peer, None, start)
    trace = advertisements(raw, old, new, MACS, ROUTERS, start, cut, cut, end)
    assert trace["last_frame_ns"] == end
    final_a, lifetime = trace["A"][-1]
    deadline = final_a + lifetime * SECOND
    assert final_a < cut and deadline - cut == int(measurements["last_rio_remaining"]) * MS
    low = next(t for t, seconds in trace["B"] if 0 < seconds <= 300)
    zero = next(t for t, seconds in trace["B"] if seconds == 0)
    assert trace["new"][0][0] - cut == int(measurements["new_rio"]) * MS
    assert low - cut == int(measurements["old_rio_low"]) * MS
    assert zero - cut == int(measurements["old_rio_zero"]) * MS
    # Observe B beyond A's advertised deadline, without inferring a host route.
    last_new = trace["new"][-1][0]
    assert cut < low < zero < deadline and deadline + 10 * SECOND <= last_new <= end
    assert all(not lifetime for stamp, lifetime in trace["B"] if stamp >= zero)
    assert last_new == int(measurements["last_new_ms"]) * MS
    assert all(0 <= int(measurements[name]) <= 10000 for name in ("child_reply_ms", "router_reply_ms"))
    return dict(a_remaining=(deadline-cut)//MS, b_zero=(zero-cut)//MS,
                b_new_past_deadline=(last_new-deadline)//MS,
                child_reply=int(measurements["child_reply_ms"]), router_reply=int(measurements["router_reply_ms"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary")
    parser.add_argument("--trel", action="store_true", help="use a TREL-enabled Nexus build")
    parser.add_argument("--seeds", type=int, default=1)
    args = parser.parse_args()
    if not 1 <= args.seeds <= 100:
        parser.error("choose 1 to 100 seeds")
    with ThreadPoolExecutor(max_workers=3) as pool:
        runs = [pool.submit(run, args.binary, seed, args.trel) for seed in range(1, args.seeds + 1)]
        results = []
        for seed, future in enumerate(runs, 1):
            try:
                results.append(future.result())
            except Exception as error:
                raise RuntimeError(f"Nexus silent cut failed at seed {seed}") from error
    for key in results[0]:
        times = [row[key] for row in results]
        print(f"{key} min={min(times)} max={max(times)} ms")
    transport = "TREL" if args.trel else "radio-only"
    print(f"PASS  Nexus silent cut through A deadline, {len(results)} {transport} seeds")
