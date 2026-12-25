"""Match primary 1 Hz probes to actual relay transmissions through preference rollback."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import NamedTuple

from relay_steer import require


class Metrics(NamedTuple):
    losses: int
    alternate_at_demotion: bool
    max_rtt_ms: int
    alternate_at_recheck: bool
    retries: int
    retry_during_delivery: bool
    max_peer_ms: int
    redirected: bool


def check(stock, traced, mode, cut, *, offset=0, payload=0, isolation=4, observations=None):
    low = mode == "low"
    restore = cut + isolation
    records = [line for line in traced.splitlines() if line.startswith(
        ("stream ", "steering ", "radio ", "forward ", "finish ", "receipt "))]
    require([line for line in traced.splitlines() if not line.startswith(("forward ", "finish "))]
            == stock.splitlines(), "instrumentation changed delivery")
    header = re.fullmatch(r"stream original=([0-9a-f]{4}) alternate=([0-9a-f]{4}) "
                          r"relay=([0-9a-f]{4}) peer=([0-9a-f]{4}) "
                          fr"cut={cut} low={int(low)} start=(\d+) payload={payload}", records.pop(0))
    require(header and len(set(header.groups()[:4])) == 4, "topology")
    routers = header.groups()[:4]
    start = int(header[5])
    a, b, relay, peer = routers
    require(all(int(addr, 16) in range(0, 0xfc00, 1024) for addr in routers), "router locator")
    base = int(records[0].split("versions=")[1].split(",")[0])
    # Compare whole transmissions, including any redirected replies.
    events = records.copy()
    losses, rtts, receivers = [], [], []
    no_route = {}
    redirected = False
    full = payload == 1232
    retries = 0
    peer_times = []
    retry_during_delivery = False

    def sample(stage, second):
        row = records.pop(0)
        selected = row.split("selected=")[-1]
        active = low and 9 <= second <= 36
        local = -int(low and 8 <= second < 36)
        version = (base + int(active) + 2 * int(low and second > 36)) % 256
        require(selected in (a, b) and row == (
            f"steering stage={stage} ms={second * 1000} low={15 if active else 0} local={local} "
            f"versions={version},{version},{version},{version} selected={selected}"), "route sample")
        if low or second < cut + (1 if full else 4) or second == 71:
            require(selected == (b if low and second >= 9 else a), "peer selection")
        return selected

    for slot in range(1, 43):
        if slot == 9:
            baseline = events[:len(events) - len(records)]
        if slot == 23:
            before_cut = events[:len(events) - len(records)]
        if slot == 42:
            sample("end", 41)
        s = 71 if slot == 42 else slot - 1
        if s in (cut, restore):
            require(records.pop(0) == f"radio ms={s * 1000} isolated={int(s == cut)}", "radio boundary")
        selected = sample("recheck" if slot == 42 else "send", s)
        i = slot + offset
        trace = []
        while records and records[0].startswith(("forward ", "finish ")):
            trace.append(records.pop(0))
        previous = retries
        match = re.fullmatch(fr"receipt id={i} original=(\d+) alternate=(\d+) rtt=(-?\d+) "
                             r"peer_ms=(\d+) relay_delta=(\d+) peer_delta=0", records.pop(0))
        require(match, "receipt or retry count")
        old, new, rtt, reached, retries = map(int, match.groups())
        require(reached < 1000, "late peer receipt")
        peer_times.append(reached)
        if full and not low and s >= cut:
            # Fragments can exhaust the retry budget several times in
            # one slot, including while the next reply succeeds.
            require(previous <= retries < 2**32 and retries >= 4, "fragment retry count")
            if s >= restore:
                require(retries == previous, "retry after restoration")
        else:
            require(retries == (0 if low else min(4, max(0, s - cut + 1))), "retry count")
        require((old, new) in ((i, 0), (0, i), (0, 0)), "wrong or duplicate reply")
        via = a if old else b if new else None
        receivers.append(via)
        ingress = f"forward id={i} node={relay} from={peer} dest="
        finish = f"finish id={i} node={relay} mac="
        if via:
            require(reached <= rtt < 1000, "reply outside peer window")
            retry_during_delivery |= retries > previous
            if cut <= s < restore:
                require(via == b, "receipt through isolated radio")
            if low:
                require(via == (a if s < 8 else b) or s == 8, "unexpected receiver")
            elif s < cut or s == 71:
                require(via == selected, "equal preference receiver")
            rtts.append(rtt)
            expected = [f"{ingress}{via} prior={via} next={via} result=OK", f"{finish}{via} result=OK"]
            if low and s == 8 and via == b and len(trace) == 4:
                # The old gateway can forward the reply back through
                # the relay after learning low ahead of the peer.
                redirected = True
                expected = [f"{ingress}{a} prior={a} next={a} result=OK", f"{finish}{a} result=OK",
                            f"forward id={i} node={relay} from={a} dest={b} prior={b} next={b} result=OK",
                            f"{finish}{b} result=OK"]
            require(trace == expected, "gateway and transmission disagree")
        else:
            require(not low and cut <= s < restore + 3 and rtt == -1, "unexpected loss")
            losses.append(s)
            # Only the fragment containing the ICMP header is traced.
            # Require its MAC failure on the first isolated full-size
            # probe. Subsequent requests can already take another path.
            if s < cut + (1 if full else 4):
                require(trace == [f"{ingress}{a} prior={a} next={a} result=OK",
                                  f"{finish}{a} result=NoAck"], "missing radio failure")
            else:
                direct = [[f"{ingress}{a} prior={prior} next=fffe result=NoRoute"] for prior in (peer, "fffe")]
                indirect = [[f"{ingress}{a} prior={b} next={b} result=OK",
                             f"forward id={i} node={b} from={relay} dest={a} prior={prior} next=fffe result=NoRoute",
                             f"{finish}{b} result=OK"] for prior in (relay, "fffe")]
                require(trace in direct + indirect, "missing no-route drop")
                no_route[s] = "relay" if trace in direct else "survivor"
    require(not records, "extra events")
    if not low:
        require(len(losses) >= (1 if full else 4) and losses == list(range(cut, cut + len(losses))), "loss window")
    if observations is not None:
        observations.update(losses=losses, retries=retries, no_route=no_route,
                            original=[s for s, receiver in enumerate(receivers[:41]) if receiver == a],
                            first_survivor=next((s for s in range(cut, restore) if receivers[s] == b), None),
                            first_restored=next(s for s in range(restore, 41) if receivers[s]))
    identity = (routers, start, base, baseline)
    metrics = Metrics(len(losses), receivers[8] == b, max(rtts), receivers[-1] == b,
                      retries, retry_during_delivery, max(peer_times), redirected)
    return identity, before_cut, metrics


def negative_controls(stock, traced, mode, cut):
    # Corrupt both outputs identically so stock/trace agreement alone
    # cannot mask a missing sample, duplicate receipt or late packet.
    row = next(line for line in stock.splitlines() if line.startswith("receipt id=23 "))
    bad = [(row, row.replace("alternate=23", "alternate=22")),
           (row, row.replace("original=0", "original=23")),
           (row, re.sub(r"rtt=\d+", "rtt=1000", row)),
           ("stage=send ms=22000 ", "stage=send ms=21999 "),
           ("stage=recheck ms=71000 ", "stage=recheck ms=41000 "),
           ("receipt id=42 ", "receipt id=41 ")]
    for before, after in bad:
        require(before in stock and before != after, "missing mutation target")
        try:
            check(stock.replace(before, after), traced.replace(before, after), mode, cut)
        except ValueError:
            continue
        raise ValueError("accepted corrupt stream")
    # Check the old gateway leg even when the final receipt is correct.
    leg = next(line for line in traced.splitlines() if line.startswith("finish id=9 "))
    try:
        check(stock, traced.replace(leg + "\n", ""), mode, cut)
    except ValueError:
        return
    raise ValueError("accepted missing relay leg")


def rotated(stock, traced, mode, cut, *, payload=0, isolation=4, observations=None):
    def split(text):
        boundary = text.rindex("\nstream ")
        return text[:boundary], text[boundary + 1:]

    first_stock, second_stock = split(stock)
    first_trace, second_trace = split(traced)
    first, second = observations if observations is not None else (None, None)
    initial, _, _ = check(first_stock, first_trace, "low", 22, payload=payload, observations=first)
    reverse, prefix, metrics = check(second_stock, second_trace, mode, cut, offset=42, payload=payload,
                                     isolation=isolation, observations=second)
    (a, b, relay, peer), start, version, _ = initial
    require(reverse[:3] == ((b, a, relay, peer), start + 72000, (version + 2) % 256),
            "rotation continuity")
    return (first_trace, reverse), prefix, metrics


def rotation_controls(stock, traced, payload):
    # Change both outputs to ensure these failures are caught by the
    # cross-cycle and radio checks, independently of trace agreement.
    start = re.findall(r"^stream .* start=(\d+) payload=", stock, re.M)[1]
    receipt = next(line for line in stock.splitlines() if line.startswith("receipt id=67 "))
    missing = re.sub(r"alternate=67 rtt=\d+", "alternate=0 rtt=-1", receipt)
    for before, after, cut, reason in (
        (receipt, missing, 24, "unexpected loss"),
        (receipt, re.sub(r"rtt=\d+", "rtt=1000", receipt), 24, "reply outside peer window"),
        (receipt, re.sub(r"peer_ms=\d+", "peer_ms=1000", receipt), 24, "late peer receipt"),
        (f"start={start} payload={payload}", f"start={start} payload=7", 24, "topology"),
        (f"start={start}", f"start={int(start) + 1}", 24, "rotation continuity"),
        ("receipt id=43 ", "receipt id=1 ", 24, "receipt or retry count"),
        ("radio ms=28000 isolated=0", "radio ms=29000 isolated=0", 24, "radio boundary"),
        ("cut=24 low=1", "cut=22 low=1", 22, "radio boundary"),
    ):
        require(stock.count(before) == 1 and before != after, "missing rotation control target")
        try:
            rotated(stock.replace(before, after), traced.replace(before, after), "low", cut, payload=payload)
        except ValueError as error:
            require(str(error) == reason, "wrong reason for rejecting rotation")
            continue
        raise ValueError("accepted inconsistent rotation")


def paired(build, seed, rotate=False, payload=0):
    results = {}
    baseline = None
    option = "--relay-rotate" if rotate else "--relay-stream"
    for mode in ("equal", "low"):
        common = None
        for cut in (22, 24):
            def simulate(binary):
                command = [build / binary, option, mode, str(cut)]
                if payload:
                    command.append(str(payload))
                return subprocess.check_output(command,
                                               env=dict(os.environ, OT_NEXUS_SEED=str(seed)), text=True, timeout=30)
            try:
                stock, traced = simulate("openbr-return-path"), simulate("openbr-relay-trace")
                initial, prefix, metrics = (rotated if rotate else check)(stock, traced, mode, cut, payload=payload)
                common = common or prefix
                require(prefix == common, "different traffic before first possible cut")
                if rotate and seed == 84 and mode == "low" and cut == 24:
                    rotation_controls(stock, traced, payload)
                if not rotate and seed == 84 and mode == "low" and cut == 22:
                    require(metrics.redirected, "missing redirected reply control")
                    negative_controls(stock, traced, mode, cut)
                baseline = baseline or initial
                require(initial == baseline, "unmatched starting traffic")
                results[mode, cut] = metrics
            except Exception as error:
                raise ValueError(f"stream seed {seed} {mode} cut {cut}: {error}") from error
    return results


def sweep(build, rotate=False, payload=0):
    with ThreadPoolExecutor(max_workers=4) as pool:
        trials = list(pool.map(lambda seed: paired(build, seed, rotate, payload), range(1, 101)))
    for arm in trials[0]:
        lost, immediate, worst, final, retries, concurrent, reached, redirected = zip(*(trial[arm] for trial in trials))
        print(f"payload={payload} rotate={int(rotate)} mode={arm[0]} cut={arm[1]} lost={sum(lost)} first_alternate={sum(immediate)} "
              f"retries={sum(retries)} concurrent={sum(concurrent)} max_peer_ms={max(reached)} "
              f"max_rtt_ms={max(worst)} recheck_alternate={sum(final)} redirected={sum(redirected)}")
    if rotate:
        differences = [trial["equal", 24].losses - trial["equal", 22].losses for trial in trials]
        print(f"second cut at 24 vs 22 s: fewer={sum(d < 0 for d in differences)} "
              f"same={differences.count(0)} more={sum(d > 0 for d in differences)}")
        print("PASS  reverse handoff in the same simulation after the first rollback")
    else:
        print("PASS  continuous return path through demotion, isolation, restoration and rollback")
    return trials


def compare_sizes(small, full):
    # The same seeds start each pair. Packet size changes radio timing
    # throughout both passes, so this is not an identical radio history.
    for cut in (22, 24):
        pairs = [(a["equal", cut], b["equal", cut]) for a, b in zip(small, full)]
        fewer = sum(b.losses < a.losses for a, b in pairs)
        more_retries = sum(b.retries > a.retries for a, b in pairs)
        require(len(pairs) == 100 and fewer and more_retries, "missing packet size contrast")
        print(f"cut={cut} full_size_fewer_losses={fewer} full_size_more_retry_expiries={more_retries}")


if __name__ == "__main__":
    build = Path(sys.argv[1])
    sweep(build)
    sweep(build, rotate=True)
    compare_sizes(sweep(build, rotate=True, payload=8), sweep(build, rotate=True, payload=1232))
