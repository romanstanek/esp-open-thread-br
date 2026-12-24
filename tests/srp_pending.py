"""Compare SRP edits made during an outage with edits made after takeover."""
import argparse
import os
import re
from pathlib import Path
import statistics
import subprocess

if not __debug__:
    raise SystemExit("SRP checks require Python assertions")


def trial(build, seed, immediate, ttl, early=False, returning=False, fixed=False, expiry=False):
    mode = "--pending" if immediate else "--deferred"
    assert not fixed or returning
    if returning:
        assert immediate and ttl == 180
        mode = "--pending-return-150" if fixed else "--pending-return"
    if expiry:
        assert fixed
        mode = "--pending-expiry"
    command = [build / "openbr-srp-handoff", mode]
    if ttl == 60:
        command.append("--ttl-60")
    output = subprocess.check_output(command,
                                     env=dict(os.environ, OT_NEXUS_SEED=str(seed)), text=True, timeout=30)
    ending = "expiry" if expiry else "withdrawal"
    assert output.splitlines()[-1] == f"PASS  service edit across power loss, two observers, UDP and {ending}"
    row, = [line for line in output.splitlines() if line.startswith("pending ")]
    result = {key: int(value) for key, value in (field.split("=") for field in row.split()[1:])}
    assert result["immediate"] == immediate and result["delivered"] == (2 if immediate else 1)
    event, = [line for line in output.splitlines() if line.startswith("edit ")]
    match = re.fullmatch(r"edit early=([01]) timeouts=(\d+) switch_ms=(\d+)", event)
    assert match
    policy, timeouts, switched = map(int, match.groups())
    assert policy == early and 0 <= result["selected"] - switched <= 100
    if early:
        assert timeouts == 3 and result["done"] + 3000 < result["removed"] <= result["done"] + 423000
    else:
        assert result["removed"] == result["selected"]
    assert 3000 < result["selected"] <= result["committed"] <= result["done"] <= 600000
    assert result["selected"] <= min(result["warm"], result["cold"])
    assert max(result["cold"], result["warm"]) <= result["done"]
    assert sum(result[key] for key in ("original", "missing", "mixed")) == result["warm"] - 100
    assert result["ttl"] == ttl and result["mixed"] == 0
    assert 0 <= result["empty"] <= result["missing"]
    if ttl == 60 and not early:
        assert result["empty"] == result["missing"] > 0 and 0 < result["original"] < 60000
    else:
        assert result["missing"] == 0
    returns = [line for line in output.splitlines() if line.startswith("edit_return ")]
    if returning:
        line, = returns
        match = re.fullmatch(r"edit_return power=(\d+) router=(\d+) ready=(\d+) advertised=(\d+)", line)
        assert match
        power, router, ready, advertised = map(int, match.groups())
        assert power == (150000 if fixed else result["done"] + 3000)
        assert result["done"] + 3000 <= power < router <= ready <= advertised <= power + 420000
        assert all(ms % 100 == 0 for ms in (power, router, ready, advertised, result["removed"]))
        result.update(power=power, router=router, ready=ready, advertised=advertised)
    else:
        assert not returns
    waits = [line for line in output.splitlines() if line.startswith("departure ")]
    if fixed:
        wait, = waits
        match = re.fullmatch(r"departure settle_ms=(\d+)", wait)
        assert match
        result["settle"] = int(match[1])
        assert result["settle"] <= 15000 and result["settle"] % 100 == 0
    else:
        assert not waits
    leases = [line for line in output.splitlines() if line.startswith("expiry ")]
    if expiry:
        line, = leases
        match = re.fullmatch(r"expiry remaining=(\d+) expired=(\d+) warm_clear=(\d+) cold_clear=(\d+)", line)
        assert match
        remaining, expired, warm, cold = map(int, match.groups())
        assert 1 < remaining <= 180000 and remaining <= expired <= remaining + 1
        assert all(0 <= clear - expired <= 15000 and (clear - expired) % 100 == 0 for clear in (warm, cold))
        result.update(remaining=remaining, expired=expired, warm_clear=warm, cold_clear=cold)
    else:
        assert not leases
    return result


def compare(build, seeds):
    timings = {}
    for immediate, name in ((True, "pending"), (False, "deferred")):
        pairs = []
        for seed in seeds:
            try:
                default = trial(build, seed, immediate, 180)
                short = trial(build, seed, immediate, 60)
                assert default["key_ms"] == short["key_ms"] > 0
                pairs.append((default, short))
            except (AssertionError, KeyError, ValueError, subprocess.SubprocessError) as error:
                raise AssertionError(f"{name} SRP seed {seed}") from error
        for i, ttl in enumerate((180, 60)):
            rows = [pair[i] for pair in pairs]
            timings[name, ttl] = [r["warm"] for r in rows]
            print(name, ttl, "selection at removal", sum(r["selected"] == r["removed"] for r in rows),
                  "warm and cold same sample", sum(r["warm"] == r["cold"] for r in rows))
        for key in ("selected", "committed", "warm", "cold", "original", "missing", "empty"):
            normal, short = zip(*((a[key], b[key]) for a, b in pairs))
            delta = [b - a for a, b in zip(normal, short)]
            for label, values in (("180", normal), ("60", short), ("difference", delta)):
                print(f"{name} {label} {key} ms min={min(values)} median={statistics.median(values)} max={max(values)}")
            print(f"{name} {key} short earlier={sum(n < 0 for n in delta)}/{len(pairs)}")
    for ttl in (180, 60):
        earlier = sum(a < b for a, b in zip(timings["pending", ttl], timings["deferred", ttl]))
        print(f"TTL {ttl} warm pending earlier={earlier}/{len(pairs)}")
    print(f"PASS  {len(pairs)} matched SRP edits at both TTLs, two browsers, port delivery, stability and removal")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    compare(args.build, range(1, 101) if args.sweep else (1, 4, 16))
