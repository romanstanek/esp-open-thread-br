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
    first: int
    install: int
    received: bool
    blocked: int


def run(binary, seed, arm):
    env = dict(os.environ, OT_NEXUS_SEED=str(seed), OPENBR_STOP_TAP="1")
    lines = subprocess.check_output([binary, "--first-rio", arm], env=env, text=True, timeout=30).splitlines()
    host, a, b = next(line.split()[1:] for line in lines if line.startswith("nodes "))
    frames = [(int(us), src, dst, bytes.fromhex(data)) for _, us, src, dst, data in
              (line.split() for line in lines if line.startswith("tap "))]
    (time, source, gateway, packet), = [f for f in frames if f[3][40] == 128]
    assert source == host and gateway == (b if arm == "survivor" else a)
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
    cut, = [stamp for stamp, ttl in routes if ttl == 0]
    assert any(t < cut and ttl for t, ttl in routes)
    first, lifetime = next((t, ttl) for t, ttl in routes if t > cut and ttl)
    assert lifetime == 1800
    restart = cut + 4500000
    result = dict(field.split("=") for field in lines[-1].split()[1:])
    assert result["arm"] == arm and first == restart + int(result["advertised"]) * 1000
    install = restart + int(result["installed"]) * 1000
    gates = [line for line in lines if line.startswith("gate ")]
    attempt, blocked = first, 0
    if arm.startswith("gate"):
        line, = gates
        gate = dict(field.split("=") for field in line.split()[1:])
        attempt = restart + int(gate["first"]) * 1000
        blocked = int(gate["blocked"])
        assert blocked > 0 and attempt < first == restart + int(gate["allowed"]) * 1000
        assert 0 <= first - install <= 4000000
    else:
        assert not gates
    periodic = restart + (attempt - restart + 499999) // 500000 * 500000
    qualified = min(periodic, attempt + 10000) if arm.startswith("wake-") else periodic
    extra = 1000000 if arm.endswith("dad") else 12000000 if arm.endswith("slow") else 0
    assert install == qualified + extra
    assert time == restart + int(result["sent"]) * 1000
    target = first + (250000 if arm.endswith("delayed") else 1000)
    assert time == (max(target, install) if arm == "installed" else target)
    accepted = gateway == b or time >= install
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
    return Trial(baseline, [f for f in frames if f[0] <= first], attempt, first, install, accepted, blocked)


def paired(binary, seed):
    try:
        arms = ("early", "delayed", "installed", "survivor", "wake-early", "wake-delayed",
                "dad", "slow", "gate", "gate-dad", "gate-slow")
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
        assert runs["gate-slow"].blocked > 1
        return runs
    except Exception as error:
        raise ValueError(f"first RIO seed {seed}: {error}") from error


if __name__ == "__main__":
    binary = Path(sys.argv[1]) / "openbr-stop-path"
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(pool.map(lambda seed: paired(binary, seed), range(1, 101)))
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
