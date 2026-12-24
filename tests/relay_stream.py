"""Match primary 1 Hz probes to actual relay transmissions through preference rollback."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys

from relay_steer import require


def check(stock, traced, mode, cut):
    low = mode == "low"
    records = [line for line in traced.splitlines() if line.startswith(
        ("stream ", "steering ", "forward ", "finish ", "receipt "))]
    require([line for line in traced.splitlines() if not line.startswith(("forward ", "finish "))]
            == stock.splitlines(), "instrumentation changed delivery")
    header = re.fullmatch(r"stream original=(\w{4}) alternate=(\w{4}) relay=(\w{4}) peer=(\w{4}) "
                          fr"cut={cut} low={int(low)}", records.pop(0))
    require(header and len(set(header.groups())) == 4, "topology")
    a, b, relay, peer = header.groups()
    require(all(int(addr, 16) in range(0, 0xfc00, 1024) for addr in header.groups()), "router locator")
    base = int(records[0].split("versions=")[1].split(",")[0])
    baseline = records[:8 * 4]
    losses, rtts, receivers = [], [], []
    redirected = False

    def sample(stage, second):
        row = records.pop(0)
        selected = row.split("selected=")[-1]
        active = low and 9 <= second <= 36
        local = -int(low and 8 <= second < 36)
        version = (base + int(active) + 2 * int(low and second > 36)) % 256
        require(selected in (a, b) and row == (
            f"steering stage={stage} ms={second * 1000} low={15 if active else 0} local={local} "
            f"versions={version},{version},{version},{version} selected={selected}"), "route sample")
        if low or second < cut + 4 or second == 71:
            require(selected == (b if low and second >= 9 else a), "peer selection")
        return selected

    for i in range(1, 43):
        if i == 42:
            sample("end", 41)
        s = 71 if i == 42 else i - 1
        selected = sample("recheck" if i == 42 else "send", s)
        trace = []
        while records and records[0].startswith(("forward ", "finish ")):
            trace.append(records.pop(0))
        retries = 0 if low else min(4, max(0, s - cut + 1))
        match = re.fullmatch(fr"receipt id={i} original=(\d+) alternate=(\d+) rtt=(-?\d+) "
                             fr"relay_delta={retries} peer_delta=0", records.pop(0))
        require(match, "receipt or retry count")
        old, new, rtt = map(int, match.groups())
        require((old, new) in ((i, 0), (0, i), (0, 0)), "wrong or duplicate reply")
        via = a if old else b if new else None
        receivers.append(via)
        ingress = f"forward id={i} node={relay} from={peer} dest="
        finish = f"finish id={i} node={relay} mac="
        if via:
            require(0 <= rtt < 1000, "late reply")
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
            require(not low and cut <= s < cut + 7 and rtt == -1, "unexpected loss")
            losses.append(s)
            if s < cut + 4:
                require(trace == [f"{ingress}{a} prior={a} next={a} result=OK",
                                  f"{finish}{a} result=NoAck"], "missing radio failure")
            else:
                direct = [[f"{ingress}{a} prior={prior} next=fffe result=NoRoute"] for prior in (peer, "fffe")]
                indirect = [[f"{ingress}{a} prior={b} next={b} result=OK",
                             f"forward id={i} node={b} from={relay} dest={a} prior={prior} next=fffe result=NoRoute",
                             f"{finish}{b} result=OK"] for prior in (relay, "fffe")]
                require(trace in direct + indirect, "missing post-restore drop")
    require(not records, "extra events")
    if not low:
        require(len(losses) >= 4 and losses == list(range(cut, cut + len(losses))), "loss window")
    return (header.groups(), baseline), len(losses), receivers[8] == b, max(rtts), receivers[-1] == b, redirected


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


def paired(build, seed):
    results = {}
    baseline = None
    for mode in ("equal", "low"):
        for cut in (22, 24):
            def simulate(binary):
                return subprocess.check_output([build / binary, "--relay-stream", mode, str(cut)],
                                               env=dict(os.environ, OT_NEXUS_SEED=str(seed)), text=True, timeout=30)
            try:
                stock, traced = simulate("openbr-return-path"), simulate("openbr-relay-trace")
                initial, *metrics = check(stock, traced, mode, cut)
                if seed == 84 and mode == "low" and cut == 22:
                    require(metrics[-1], "missing redirected reply control")
                    negative_controls(stock, traced, mode, cut)
                baseline = baseline or initial
                require(initial == baseline, "unmatched starting traffic")
                results[mode, cut] = metrics
            except Exception as error:
                raise ValueError(f"stream seed {seed} {mode} cut {cut}: {error}") from error
    return results


def sweep(build):
    with ThreadPoolExecutor(max_workers=4) as pool:
        trials = list(pool.map(lambda seed: paired(build, seed), range(1, 101)))
    for arm in trials[0]:
        lost, immediate, worst, final, redirected = zip(*(trial[arm] for trial in trials))
        print(f"mode={arm[0]} cut={arm[1]} lost={sum(lost)} first_alternate={sum(immediate)} "
              f"max_rtt_ms={max(worst)} recheck_alternate={sum(final)} redirected={sum(redirected)}")
    print("PASS  continuous return path through demotion, isolation, restoration and rollback")


if __name__ == "__main__":
    sweep(Path(sys.argv[1]))
