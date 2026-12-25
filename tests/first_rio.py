"""Compare a single LAN echo after the returning gateway's first OMR RIO."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from ipaddress import IPv6Address
import os
from pathlib import Path
import subprocess
import sys

if not __debug__:
    raise SystemExit("First RIO verification requires Python assertions")

from stop_wire import mac
from leader_wire import decode_echo
from withdrawal_wire import _lifetimes


@dataclass
class Trial:
    baseline: tuple
    advertisements: list
    attempt: int
    first: int | None
    install: int
    received: bool
    blocked: int
    failed: int
    restored: int
    skipped: int


def run(binary, seed, arm):
    env = dict(os.environ, OT_NEXUS_SEED=str(seed), OPENBR_STOP_TAP="1")
    lines = subprocess.check_output([binary, "--first-rio", arm], env=env, text=True, timeout=30).splitlines()
    host, a, b = next(line.split()[1:] for line in lines if line.startswith("nodes "))
    frames = [(int(us), src, dst, bytes.fromhex(data)) for _, us, src, dst, data in
              (line.split() for line in lines if line.startswith("tap "))]
    (time, source, gateway, packet), = [f for f in frames if f[3][40] == 128]
    stop = arm == "gate-notify-stop"
    replace = arm == "gate-notify-replace"
    fault = arm.replace("gate-notify-", "gate-")
    cancel = arm == "gate-cancel"
    assert source == host and gateway == (b if arm == "survivor" or cancel or stop else a)
    assert decode_echo(packet, True) == (123, 1, b"\x01" * 8)
    peer = IPv6Address(packet[24:40])
    routes = []
    for stamp, src, _, ip in frames:
        if ip[40] == 134:
            assert src == a and ip[24:40] == IPv6Address("ff02::1").packed
            ttl, longer = _lifetimes(ip, mac(a), peer)
            assert not longer
            if ttl is not None:
                routes.append((stamp, ttl))
    withdrawals = [stamp for stamp, ttl in routes if ttl == 0]
    assert len(withdrawals) == (2 if cancel else 1)
    cut = withdrawals[0]
    assert any(t < cut and ttl for t, ttl in routes)
    restart = cut + 4500000
    result = dict(field.split("=") for field in lines[-1].split()[1:])
    assert result["arm"] == arm
    install = restart + int(result["installed"]) * 1000
    gates = [line for line in lines if line.startswith("gate ")]
    failures = [line for line in lines if line.startswith("failure ")]
    drops = [line for line in lines if line.startswith("drop ")]
    cancellations = [line for line in lines if line.startswith("cancel ")]
    failed = restored = skipped = 0
    stops = [line for line in lines if line.startswith("gate_stop ")]
    if stop:
        ms = int(result["installed"])
        assert stops == [f"gate_stop ms={ms} end={ms+6000} success=0 zero=1"]
        assert not cancellations and not any(t > cut and ip[40] == 134 for t, _, _, ip in frames)
        assert result["advertised"] == "0" and time == install + 1000000
        first = None
    elif cancel:
        line, = cancellations
        row = dict(field.split("=") for field in line.split()[1:])
        failed = restart + int(row["failed"]) * 1000
        stopped = restart + int(row["stopped"]) * 1000
        assert install <= failed and withdrawals[1] == stopped == failed + 500000
        assert restart + int(row["end"]) * 1000 == stopped + 6000000
        assert (row["errors"], row["success"], row["skipped"]) == ("1", "1", "0")
        assert [t for t, _, _, ip in frames if ip[40] == 134 and t > cut] == [stopped]
        assert result["advertised"] == "0" and time == stopped + 1000000
        first = None
    else:
        assert not cancellations
        first, lifetime = next((t, ttl) for t, ttl in routes if t > cut and ttl)
        assert lifetime == 1800 and first == restart + int(result["advertised"]) * 1000
    assert stop or not stops
    changes = [line for line in lines if line.startswith("gate_restore ")]
    stale = [int(line.split("=")[1]) for line in lines if line.startswith("gate_stale ms=")]
    if replace:
        ms = int(result["installed"])
        assert stale and stale[0] == ms and stale == sorted(set(stale)) and stale[-1] <= ms+5000
        assert changes == [f"gate_restore ms={ms+5000} stale={len(stale)}"]
        restored = install + 5000000
        assert 0 <= first-restored <= 4000000
        skipped = len(stale)
    else:
        assert not changes and not stale
    attempt, blocked = first, 0
    if fault in ("gate-fail", "gate-lost"):
        line, = failures
        fields = dict(field.split("=") for field in line.split()[1:])
        failed = restart + int(fields["ms"]) * 1000
        skipped = int(fields["skipped"])
        assert install <= failed < first == restart + int(fields["retry"]) * 1000
        assert fields["allowed"] == fields["retry"]
        assert not any(cut < stamp < first and ip[40] == 134 for stamp, _, _, ip in frames)
        if fault == "gate-lost":
            restored = restart + int(fields["restored"]) * 1000
            assert restored == failed + 25000000 and skipped > 0
        else:
            assert fields["restored"] == "0" and not skipped
        assert 0 <= first - (restored or failed) <= 4000000
    else:
        assert not failures
    if fault in ("gate-drop", "gate-confirm"):
        line, = drops
        row = dict(field.split("=") for field in line.split()[1:])
        failed = restart + int(row["ms"]) * 1000
        restored = restart + int(row["restored"]) * 1000
        skipped = int(row["skipped"])
        assert install <= failed < first and restored == failed + 25000000
        assert not any(cut < stamp < first and ip[40] == 134 for stamp, _, _, ip in frames)
        assert (row["errors"], row["success"]) == ("0", "2")
        if fault == "gate-drop":
            assert not skipped and time < restored
        else:
            assert skipped > 0 and 0 <= first - restored <= 4000000
    else:
        assert not drops
    if arm.startswith("gate"):
        line, = gates
        gate = dict(field.split("=") for field in line.split()[1:])
        attempt = restart + int(gate["first"]) * 1000
        blocked = int(gate["blocked"])
        allowed = restart + int(gate["allowed"]) * 1000
        if stop:
            assert blocked == 1 and allowed == restart
        else:
            assert blocked > 0 and attempt < allowed == (failed if cancel or fault == "gate-drop" else first)
            if not failed:
                assert 0 <= first - (restored or install) <= 4000000
    else:
        assert not gates
    periodic = restart + (attempt - restart + 499999) // 500000 * 500000
    notify = arm.startswith("gate-notify")
    notifications = [line for line in lines if line.startswith("gate_notify ")]
    assert notifications == ([f"gate_notify ms={result['installed']}"] if notify else [])
    sample = notify or arm.startswith("gate-wake")
    qualified = min(periodic, attempt + 10000) if sample or arm.startswith("wake-") else periodic
    requests = [line for line in lines if line.startswith("gate_sample ")]
    prefixes = [line for line in lines if line.startswith("gate_prefix ")]
    if sample:
        ms = (attempt - restart) // 1000
        assert requests == [f"gate_sample requested={ms} due={ms+10}"]
        assert prefixes == [f"gate_prefix ms={(qualified-restart)//1000}"]
        assert stop or not any(cut < stamp < first and ip[40] == 134 for stamp, _, _, ip in frames)
    else:
        assert not requests and not prefixes
    extra = 1000000 if arm.endswith("dad") else 12000000 if arm.endswith("slow") else 0
    assert install == qualified + extra
    assert time == restart + int(result["sent"]) * 1000
    if not cancel and not stop:
        target = first + (250000 if arm.endswith("delayed") else 1000)
        assert time == (max(target, install) if arm == "installed" else target)
    accepted = gateway == b or time >= (restored or install)
    assert all(int(result[key]) == accepted for key in ("accepted", "peer", "emitted", "received"))
    assert result["return"] == ("B" if accepted else "-")
    replies = [f for f in frames if f[3][40] == 129]
    assert len(replies) == int(accepted)
    if accepted:
        (stamp, src, dst, reply), = replies
        assert stamp >= time and (src, dst) == (b, host)
        assert reply[8:40] == packet[24:40] + packet[8:24]
        assert decode_echo(reply, False) == decode_echo(packet, True)
    # The gate changes policy timing after restart. Pair by the entire
    # pre-restart RA trace including withdrawal, and exact request bytes.
    baseline = ([f for f in frames if f[0] <= cut], packet)
    return Trial(baseline, [f for f in frames if f[0] <= (first or cut)], attempt, first, install, accepted, blocked,
                 failed, restored, skipped)


FAULTS = tuple("gate-notify-" + name for name in ("stop", "replace", "fail", "lost", "drop", "confirm"))


def faults(runs):
    clean = runs["gate-notify"]
    for arm in FAULTS:
        case = runs[arm]
        assert case.baseline == clean.baseline and case.attempt == clean.attempt
        assert case.install == clean.install and case.blocked == clean.blocked + case.skipped
        assert case.received == (arm != "gate-notify-drop")
        if arm not in ("gate-notify-stop", "gate-notify-replace"):
            assert case.failed == clean.first
    return runs


def fault_summary(runs):
    for arm in FAULTS:
        cases = [row[arm] for row in runs]
        waits = [(case.first - (case.restored or case.failed)) // 1000 for case in cases if case.first]
        skipped = [case.skipped for case in cases]
        if arm == "gate-notify-drop":
            timing = f"before_restoration_ms={-max(waits)}..{-min(waits)}"
        else:
            timing = f"after_ready_ms={min(waits)}..{max(waits)}" if waits else "stopped_ms=6000"
        print(f"PASS  {arm} replies={sum(case.received for case in cases)}/{len(cases)} "
              f"skipped={min(skipped)}..{max(skipped)} {timing}")


def paired(binary, seed):
    try:
        arms = ("early", "delayed", "installed", "survivor", "wake-early", "wake-delayed",
                "dad", "slow", "gate", "gate-dad", "gate-slow", "gate-fail", "gate-lost", "gate-cancel",
                "gate-drop", "gate-confirm", "gate-wake", "gate-wake-dad", "gate-wake-slow",
                "gate-notify", "gate-notify-dad", "gate-notify-slow", *FAULTS)
        runs = {arm: run(binary, seed, arm) for arm in arms}
        early = runs["early"]
        for case in runs.values():
            assert case.baseline == early.baseline and case.attempt == early.first
            if not case.blocked:
                assert case.advertisements == early.advertisements
        assert runs["installed"].received and runs["survivor"].received
        assert runs["wake-early"].received == early.received and runs["wake-delayed"].received
        assert not runs["dad"].received and not runs["slow"].received
        for control, gate in (("early", "gate"), ("dad", "gate-dad"), ("slow", "gate-slow")):
            assert runs[gate].received and runs[gate].install == runs[control].install
        for suffix in ("", "-dad", "-slow"):
            periodic, sample = runs["gate"+suffix], runs["gate-wake"+suffix]
            notify = runs["gate-notify"+suffix]
            assert notify.received and notify.install == sample.install
            assert notify.first == notify.install and notify.blocked == sample.blocked
            assert sample.received and sample.install <= periodic.install
            assert sample.first <= periodic.first and sample.blocked <= periodic.blocked
            if sample.blocked == periodic.blocked:
                assert sample.first == periodic.first
            else:
                assert sample.install <= sample.first < periodic.install
        assert runs["gate-slow"].blocked > 1
        for arm in ("gate-fail", "gate-lost", "gate-cancel", "gate-drop", "gate-confirm"):
            case = runs[arm]
            assert case.received == (arm != "gate-drop") and case.failed == runs["gate"].first
            assert case.blocked == runs["gate"].blocked + case.skipped
        return faults(runs)
    except Exception as error:
        raise ValueError(f"first RIO seed {seed}: {error}") from error


if __name__ == "__main__":
    binary = Path(sys.argv[1]) / "openbr-stop-path"
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(pool.map(lambda seed: paired(binary, seed), range(1, 101)))
    fault_summary(runs)
    totals = {arm: sum(row[arm].received for row in runs) for arm in runs[0]}
    gaps = [(row["early"].install - row["early"].first) // 1000 for row in runs]
    assert 0 < totals["early"] < totals["delayed"] < len(runs)
    print(f"PASS  first RIO across {len(runs)} seeds gap_ms={min(gaps)}..{max(gaps)} "
          f"early_A={totals['early']} delayed_A={totals['delayed']} installed_A={totals['installed']} "
          f"immediate_B={totals['survivor']} wake_early_A={totals['wake-early']} wake_delayed_A={totals['wake-delayed']}")
    for control, gate in (("early", "gate"), ("dad", "gate-dad"), ("slow", "gate-slow")):
        waits = [(row[gate].first - row[gate].install) // 1000 for row in runs]
        blocked = [row[gate].blocked for row in runs]
        print(f"PASS  {gate} across {len(runs)} seeds control={totals[control]} gated={totals[gate]} "
              f"blocked={min(blocked)}..{max(blocked)} after_install_ms={min(waits)}..{max(waits)}")
    for arm in ("gate-fail", "gate-lost"):
        cases = [row[arm] for row in runs]
        waits = [(case.first - (case.restored or case.failed)) // 1000 for case in cases]
        skipped = [case.skipped for case in cases]
        print(f"PASS  {arm} across {len(runs)} seeds received={totals[arm]} skipped={min(skipped)}..{max(skipped)} "
              f"after_ready_ms={min(waits)}..{max(waits)}")
    for suffix in ("", "-dad", "-slow"):
        pairs = [(row["gate"+suffix], row["gate-wake"+suffix]) for row in runs]
        for field in ("install", "first"):
            gains = [(getattr(a, field)-getattr(b, field)) // 1000 for a, b in pairs]
            print(f"gate-wake{suffix} {field} earlier={sum(g > 0 for g in gains)} "
                  f"saved_ms={min(gains)}..{max(gains)} total_ms={sum(gains)}")
        delays = [(row["gate-wake"+suffix].first-row["gate-notify"+suffix].first)//1000 for row in runs]
        print(f"PASS  gate-notify{suffix} replies={totals['gate-notify'+suffix]} "
              f"saved_ms={min(delays)}..{max(delays)} total_ms={sum(delays)}")
    print(f"PASS  gate-cancel across {len(runs)} seeds withdrawal_only=6000ms survivor={totals['gate-cancel']}")
    for arm in ("gate-drop", "gate-confirm"):
        cases = [row[arm] for row in runs]
        waits = [(case.first - case.restored) // 1000 for case in cases]
        skipped = [case.skipped for case in cases]
        print(f"PASS  {arm} across {len(runs)} seeds received={totals[arm]} skipped={min(skipped)}..{max(skipped)} "
              f"relative_to_ready_ms={min(waits)}..{max(waits)}")
