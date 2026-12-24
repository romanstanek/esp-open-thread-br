"""Compare a single LAN echo after the returning gateway's first OMR RIO."""
from concurrent.futures import ThreadPoolExecutor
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
    first = next(t for t, ttl in routes if t > cut and ttl)
    restart = cut + 4500000
    result = dict(field.split("=") for field in lines[-1].split()[1:])
    assert result["arm"] == arm and first == restart + int(result["advertised"]) * 1000
    install = restart + int(result["installed"]) * 1000
    periodic = restart + (first - restart + 499999) // 500000 * 500000
    assert install == (min(periodic, first + 10000) if arm.startswith("wake-") else periodic)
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
    # Match every captured RA through the first positive, and the request
    # bytes. Only the selected Ethernet gateway and send time may differ.
    return ([f for f in frames if f[0] <= first], packet, install - first), accepted


def paired(binary, seed):
    try:
        early, delayed, installed, survivor = [
            run(binary, seed, arm) for arm in ("early", "delayed", "installed", "survivor")]
        assert early[0] == delayed[0] == installed[0] == survivor[0] and installed[1] and survivor[1]
        wake_early, wake_delayed = [run(binary, seed, arm) for arm in ("wake-early", "wake-delayed")]
        assert wake_early[0][:2] == wake_delayed[0][:2] == early[0][:2]
        assert wake_early[0][2] == wake_delayed[0][2] == min(early[0][2], 10000)
        assert wake_early[1] == early[1] and wake_delayed[1]
        return early[0][-1] // 1000, early[1], delayed[1], wake_early[1], wake_delayed[1]
    except Exception as error:
        raise ValueError(f"first RIO seed {seed}: {error}") from error


if __name__ == "__main__":
    binary = Path(sys.argv[1]) / "openbr-stop-path"
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(pool.map(lambda seed: paired(binary, seed), range(1, 101)))
    gaps, successes, delayed, wake_early, wake_delayed = zip(*runs)
    assert 0 < sum(successes) < sum(delayed) < len(runs)
    print(f"PASS  first RIO across {len(runs)} seeds gap_ms={min(gaps)}..{max(gaps)} "
          f"early_A={sum(successes)} delayed_A={sum(delayed)} installed_A={len(runs)} immediate_B={len(runs)} "
          f"wake_early_A={sum(wake_early)} wake_delayed_A={sum(wake_delayed)}")
