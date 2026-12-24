"""Replay the two sides of simulated power restoration from a single Nexus tap."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from ipaddress import IPv6Address, IPv6Network
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from renumber_cut_nexus import MACS, MS, ROUTERS, SECOND, ethernet, verify_cut
from renumber_cut import sampler
from renumber_overlap import overlap
from renumber_wired import remaining_at_requests, wired
from withdrawal_wire import ALL_NODES, ALL_NODES_MAC, direct_ra

A, B = (bytes.fromhex(mac.replace(":", "")) for mac in MACS)


def after_return(frames, old, new, enable, high):
    winner, losing = (old, new) if high else (new, old)
    first = {}
    low = zero = None
    for stamp, frame in frames:
        if frame[12:14] != b"\x86\xdd" or not direct_ra(frame[14:]):
            continue
        source = frame[6:12]
        assert source in (A, B) and (source != A or stamp >= enable)
        assert frame[:6] == ALL_NODES_MAC and frame[38:54] == ALL_NODES
        assert IPv6Address(frame[22:38]) == ROUTERS[int(source == B)]
        for prefix in (winner, losing):
            matches = list(sampler["routes"](frame, prefix, check_source=True, with_preference=True))
            if not matches:
                continue
            assert len(matches) == 1
            _, life, preference = matches[0]
            if prefix == winner:
                assert 300 < life < 0xffffffff
                assert not high or stamp >= enable
                if stamp >= enable:
                    first.setdefault(source, stamp)
                continue
            # B can still send a periodic NEW before A reclaims OLD.
            assert high and source == B
            if life > 300:
                assert low is None and life != 0xffffffff
                continue
            assert stamp >= enable and preference == -1
            if life:
                assert zero is None
                if low is None:
                    low = stamp
                assert 299*SECOND < stamp - low + life*SECOND <= 300*SECOND
            else:
                assert low is not None and stamp >= low + 299*SECOND
                if zero is None:
                    zero = stamp
    assert set(first) == {A, B}
    if high:
        assert zero is not None and zero - low <= 310*SECOND
    return first, low, zero


def run(binary, seed, trel, mode, early=False, lan=False):
    trial = "wired" if lan else "overlap" if early else "restore"
    early = early or lan
    with TemporaryDirectory() as tmp:
        capture = Path(tmp) / "radio.pcapng"
        transport = [] if trel else ["--radio-only"]
        result = subprocess.run([Path(binary).resolve(), *transport, "--power-cut", f"--{trial}-{mode}"],
                                cwd=tmp, text=True, capture_output=True, check=True, timeout=30,
                                env=dict(os.environ, OT_NEXUS_SEED=str(seed), OT_NEXUS_PCAP_FILE=str(capture)))
        frames = list(ethernet(capture.read_bytes()))
    assert "PASS  restored gateway and sleepy child reachable after power return" in result.stdout.splitlines()
    (prefixes,) = re.findall(r"^prefix old=(\S+) new=(\S+)$", result.stdout, re.M)
    old, new = map(IPv6Network, prefixes)
    assert old != new and old.prefixlen == new.prefixlen == 64
    (cut,) = re.findall(r"^tap cut_ms=(\d+)$", result.stdout, re.M)
    (times,) = re.findall(r"^restore power_ms=(\d+) router_ms=(\d+) enable_ms=(\d+) "
                          r"converge_ms=(\d+) removed_ms=(\d+)$", result.stdout, re.M)
    power, router, enable, converge, removed = (int(t) * MS for t in times)
    cut = int(cut) * MS
    assert cut < power < router and enable - router == 3000 * MS
    assert enable - power <= 210 * SECOND and 100 * MS <= converge - enable <= 60 * SECOND
    assert all(a[0] <= b[0] for a, b in zip(frames, frames[1:]))
    if early:
        (ages,) = re.findall(r"^overlap old_slaac_low_ms=(\d+) new_slaac_ms=(\d+) old_rio_low_ms=(\d+)$",
                             result.stdout, re.M)
        old_low, preferred, rio_low = (int(t) * MS for t in ages)
        (revival,) = re.findall(r"^overlap revived_ms=(\d+)$", result.stdout, re.M)
        revived = int(revival) * MS
        assert power - preferred == 80 * SECOND and cut < old_low < power < enable < old_low + 300 * SECOND
        assert cut < rio_low < power < enable < rio_low + 300 * SECOND
        first, low, zero, deadline = overlap(frames, old, new, cut, power, enable, mode == "high",
                                             observed_low=rio_low)
        if mode == "auto":
            assert not revived and abs(removed - old_low - 300 * SECOND) <= 100 * MS
        else:
            assert enable < revived <= converge and revived < old_low + 300 * SECOND
    else:
        split = next(i for i, (t, _) in enumerate(frames) if t >= power)
        verify_cut(frames[:split], result.stdout, old, new)
        first, low, zero = after_return(frames[split:], old, new, enable, mode == "high")
    # Every displayed delay is relative to power restoration.
    delays = dict(router=router, enabled=enable, converged=converge, a_rio=first[A], b_rio=first[B])
    if mode == "high":
        assert converge < removed <= enable + 350 * SECOND
        delays.update(b_new_low=low, b_new_zero=zero, removed=removed)
    elif early:
        delays.update(b_old_zero=zero, removed=removed)
    else:
        assert removed == 0
    if early:
        delays.update(old_deadline=old_low + 300 * SECOND, b_last_deadline=deadline)
        if revived:
            delays.update(revived=revived)
    row = {name: (stamp - power) // MS for name, stamp in delays.items()}
    if lan:
        winner, loser = (new, old) if mode == "auto" else (old, new)
        replies = wired(frames, winner, loser, removed, result.stdout)
        (delay,) = re.findall(r"^wired thread_loser_reply_ms=(\d+)$", result.stdout, re.M)
        assert int(delay) <= 10100
        (before,) = re.findall(r"^wired checkpoint_ms=(\d+) absent=0$", result.stdout, re.M)
        before = int(before) * MS
        assert converge < before and before + int(delay) * MS < removed
        remaining = remaining_at_requests(frames, loser, before, removed)
        row["wired"] = (remaining[1], replies, int(delay))
    return row


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary")
    parser.add_argument("--trel", action="store_true", help="use a TREL-enabled Nexus build")
    trials = parser.add_mutually_exclusive_group()
    trials.add_argument("--overlap", action="store_true", help="restore 80 s after NEW becomes preferred")
    trials.add_argument("--wired", action="store_true", help="compare wired and Thread echoes during overlap")
    parser.add_argument("--seeds", type=int, default=1)
    args = parser.parse_args()
    if not 1 <= args.seeds <= 100:
        parser.error("choose 1 to 100 seeds")
    transport = "TREL" if args.trel else "radio-only"
    trial = "wired" if args.wired else "overlap" if args.overlap else "restore"
    for mode in ("auto", "high"):
        with ThreadPoolExecutor(max_workers=3) as pool:
            runs = [pool.submit(run, args.binary, seed, args.trel, mode, args.overlap, args.wired)
                    for seed in range(1, args.seeds + 1)]
            results = []
            for seed, future in enumerate(runs, 1):
                try:
                    results.append(future.result())
                except Exception as error:
                    raise RuntimeError(f"Nexus {trial}-{mode} failed at seed {seed}") from error
        if args.wired:
            samples = [row.pop("wired") for row in results]
            print(f"wired-{mode} B lifetime remaining at removal "
                  f"positive={sum(t > 0 for t, _, _ in samples)}/{len(samples)} "
                  f"max={max(t for t, _, _ in samples)} ms "
                  f"winner via B={sum(pair.count(B) for _, pair, _ in samples)}/{2 * len(samples)} "
                  f"max thread echo={max(delay for _, _, delay in samples)} ms")
        for name in results[0]:
            times = [row[name] for row in results]
            print(f"{trial}-{mode} {name} min={min(times)} max={max(times)} ms after power return")
        if args.overlap or args.wired:
            withdrawal = "b_new_zero" if mode == "high" else "b_old_zero"
            for label, key in (("zero", withdrawal), ("last positive deadline", "b_last_deadline")):
                gaps = [row[key] - row["removed"] for row in results]
                print(f"{trial}-{mode} B {label} minus child removal min={min(gaps)} max={max(gaps)} ms "
                      f"later={sum(gap > 0 for gap in gaps)}/{len(gaps)}")
        print(f"PASS  Nexus {trial}-{mode} advertisements, {len(results)} {transport} seeds")
