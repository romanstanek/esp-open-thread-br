"""Compare fixed-time host probes during retirement of the surviving gateway."""
from concurrent.futures import ThreadPoolExecutor
from ipaddress import IPv6Address
import os
from pathlib import Path
import re
import subprocess
import sys

from stop_wire import mac
from leader_wire import decode_echo
from withdrawal_wire import _lifetimes

STOPS = {"keep": None, "wait0": 0, "wait1000": 1000, "low1000": 1000, "wait5000": 5000, "low5000": 5000}
LARGE_PAYLOAD = {seq: bytes((seq+i) % 256 for i in range(48, 1280)) for seq in range(1, 41)}
PHASES = {False: (996, 998, 1001, 1002, 1004, 1008), True: (1010, 1015, 1020, 1025, 1030, 1040)}


def schedules(mtu, sweep):
    modes = STOPS.copy()
    if sweep:
        modes.update({f"{arm}{ms}": ms for ms in PHASES[mtu] for arm in ("wait", "low")})
        for ms in (1030 if mtu else 1000, 5000):
            modes.update({f"{arm}{ms}": ms for arm in ("route", "rio")})
    return modes


def run(build, leader, mtu, seed, mode):
    cmd = "--rio-leader" if leader == "A" else "--first-rio"
    args = [build / "openbr-stop-path", cmd, "retire-"+mode]
    if mtu:
        args.append("--mtu")
    return subprocess.check_output(args, env=dict(os.environ, OT_NEXUS_SEED=str(seed), OPENBR_STOP_TAP="1"),
                                   text=True, timeout=30).splitlines()


def rio_preference(ip, peer):
    # _lifetimes already verified the options and unique matching /64.
    pos = 56
    while pos < len(ip):
        if ip[pos] == 24 and ip[pos+2] == 64 and ip[pos+8:pos+16] == peer.packed[:8]:
            return ip[pos+3] & 0x18
        pos += ip[pos+1]*8
    raise ValueError("missing route information option")


def check(lines, leader, mtu, mode):
    def require(condition):
        if not condition:
            raise ValueError(f"invalid retirement evidence: {leader=} {mtu=} {mode=}")

    stop = schedules(mtu, True)[mode]
    host, a, b = next(line.split()[1:] for line in lines if line.startswith("nodes "))
    require(len({host, a, b}) == 3)
    result, = [line for line in lines if line.startswith("retire ")]
    match = re.fullmatch(rf"retire mode={mode} installed=(\d+) advertised=(\d+) stable=(\d+) leader={leader}", result)
    require(match)
    installed, advertised, stable = map(int, match.groups())
    require(installed == advertised)
    gates = [line for line in lines if line.startswith("gate_")]
    sample = re.fullmatch(r"gate_sample requested=(\d+) due=(\d+)", gates[0])
    require(sample and int(sample[2]) == int(sample[1])+10 and
            installed == min(int(sample[2]), (int(sample[1])+499)//500*500))
    require(gates[1:] == [f"gate_prefix ms={installed}", f"gate_notify ms={installed}"])
    require(stable == 0 if stop is None else 1000 <= stable <= 11000-stop)
    frames = [(int(us), src, dst, bytes.fromhex(data)) for _, us, src, dst, data in
              (line.split() for line in lines if line.startswith("tap "))]
    require(all(x[0] <= y[0] for x, y in zip(frames, frames[1:])))
    peer = IPv6Address(next(ip[24:40] for _, _, _, ip in frames if ip[40] == 128))
    ads, requests, replies = [], {}, {}
    withdrawn = False
    low_ads = 0
    for us, src, dst, ip in frames:
        # The simulator can finish a reply on the exact stop tick. Preserve
        # capture order so only replies preceding B's withdrawal count.
        require(src != b or not withdrawn)
        require(len(ip) >= 48 and ip[0] >> 4 == 6 and ip[6] == 58)
        if ip[40] == 134:
            require(dst == "0" and src in (a, b) and ip[24:40] == IPv6Address("ff02::1").packed)
            ttl, longer = _lifetimes(ip, mac(src), peer)
            require(not longer)
            if src == b and ttl:
                pref = rio_preference(ip, peer)
                require(pref == (0x18 if mode.startswith(("low", "rio")) else 0))
                low_ads += pref == 0x18
            if src == b and ttl == 0:
                withdrawn = True
            ads.append((us, src, ttl))
            continue
        request = ip[40] == 128
        ident, seq, payload = decode_echo(ip, request)
        records = requests if request else replies
        require(ident == 123 and 1 <= seq <= 40 and seq not in records)
        require(len(ip) == (1280 if mtu else 56))
        require(payload == (LARGE_PAYLOAD[seq] if mtu else bytes([seq])*8))
        if request:
            require(src == host and dst == a and ip[24:40] == peer.packed)
        else:
            require(src in (a, b) and dst == host and seq in requests)
            req = requests[seq][2]
            require(ip[8:24] == req[24:40] and ip[24:40] == req[8:24])
        records[seq] = us, src, ip

    cut, = [us for us, src, ttl in ads if src == a and ttl == 0]
    require(any(us < cut and src == a and ttl for us, src, ttl in ads))
    first = cut + (4500+advertised)*1000
    require(next(ad for ad in ads if ad[0] > cut) == (first, a, 1800))
    origin = first + 1000
    zeros = [us for us, src, ttl in ads if src == b and ttl == 0]
    require(zeros == ([] if stop is None else [origin+stop*1000]))
    if mode in ("low5000", "rio5000"):
        require(low_ads)
    drops = [int(line.removeprefix("rejected after_us=")) for line in lines if line.startswith("rejected ")]
    arrivals = []
    flows = [line for line in lines if line.startswith("flow ")]
    require(len(flows) == len(requests) == 40)
    rejected = mismatch = via_a = 0
    first_a = maximum = None
    for seq, line in enumerate(flows, 1):
        m = re.fullmatch(rf"flow id={seq} sent=(\d+) peer=(\d+) choice=([AB]) exit=([AB]) reply=(\d+) received=(-?\d+)", line)
        require(m)
        sent, seen, exit_ms, received = map(int, (m[1], m[2], m[5], m[6]))
        require(sent == (seq-1)*250 and requests[seq][0] == origin + sent*1000)
        require(sent <= seen <= exit_ms < sent+250)
        arrivals.append((seen, m[3]))
        mismatch += m[3] != m[4]
        if received < 0:
            require(received == -1 and seq not in replies and m[4] == "B" and stop is not None and exit_ms >= stop)
            require(m[3] == "B" and rejected < len(drops) and drops[rejected]//1000 == exit_ms-stop)
            rejected += 1
            continue
        stamp, src, _ = replies[seq]
        require(src == (a if m[4] == "A" else b))
        require((stamp-origin)//1000 == exit_ms <= received < sent+250)
        maximum = max(maximum or 0, received-sent)
        if src == a:
            via_a += 1
            if first_a is None:
                first_a = sent
    require(len(replies)+rejected == 40 and len(drops) == rejected <= 1)
    if mode.startswith(("low", "route")):
        require(not rejected and first_a is not None and first_a <= 250)
    require(not via_a if stop is None else first_a is not None and first_a <= (stop+249)//250*250+250)
    baseline = ((gates, [f for f in frames if f[0] <= first], requests), arrivals,
                [(us-origin, seq, src, ip) for seq, (us, src, ip) in replies.items()])
    return baseline, dict(rejected=rejected, via_a=via_a, mismatch=mismatch, low_rio_runs=int(bool(low_ads)),
                          first_a_send=first_a, rtt=maximum,
                          last_nonsole=11000-stop-stable if stop is not None else None)


def paired(build, leader, mtu, seed, execute=run, sweep=False):
    results = {}
    for mode, stop in schedules(mtu, sweep).items():
        try:
            history, results[mode] = check(execute(build, leader, mtu, seed, mode), leader, mtu, mode)
            if mode == "keep":
                baseline = history
            elif baseline[0] != history[0]:
                raise ValueError("changed restart history or LAN probe")
            elif mode.startswith("wait"):
                for index, limit in ((1, stop), (2, stop*1000)):
                    if [x for x in baseline[index] if x[0] < limit] != [x for x in history[index] if x[0] < limit]:
                        raise ValueError("changed peer choice or LAN reply before stop")
        except Exception as error:
            raise ValueError(f"{leader=} {mtu=} {seed=} {mode=}") from error
    return results


def summarize(leader, mtu, trials):
    for mode in trials[0]:
        rows = [t[mode] for t in trials]
        totals = ("rejected", "via_a", "mismatch", "low_rio_runs")
        print("PASS  simulated retirement", leader, 1280 if mtu else 56, mode,
              *(f"{k}={sum(r[k] for r in rows)}" for k in totals),
              *(f"max_{k}_ms={max((r[k] for r in rows if r[k] is not None), default=None)}" for k in ("first_a_send", "rtt", "last_nonsole")))


if __name__ == "__main__":
    with ThreadPoolExecutor(max_workers=4) as pool:
        for leader in "AB":
            for mtu in (False, True):
                summarize(leader, mtu, list(pool.map(lambda i: paired(Path(sys.argv[1]), leader, mtu, i, sweep="--sweep" in sys.argv), range(1, 101))))
