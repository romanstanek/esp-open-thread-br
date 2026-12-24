"""Compare keeping and losing the alternate after a peer missed cancellation."""
import argparse
from collections import Counter
import os
from pathlib import Path
import subprocess

if not __debug__:
    raise SystemExit("Comparison checks require Python assertions")


def run(build, seed, delay, mode):
    output = subprocess.check_output([build / "openbr-return-path", "--cancel-loss", mode, str(delay)],
                                     env=dict(os.environ, OT_NEXUS_SEED=str(seed)), text=True, timeout=30)
    start, *events, total = [dict(field.split("=", 1) for field in line.split() if "=" in field)
                             for line in output.splitlines() if line.startswith(("reverse start ", "comparison "))]
    assert start.pop("keep") == str(int(mode == "keep")) and total["action"] == mode
    assert int(start["quiet_ms"]) == delay and int(start["quiet_expiries"]) == 0
    leader, alternate = start["leader"], start["alternate"]
    assert leader != alternate and start["selected"] == alternate
    stale, current = start["stale"], start["current"]
    assert int(current) == (int(stale) + 1) % 256
    assert start["peer"] in (stale, current) and (delay or start["peer"] == stale)
    probes, replies = events[:12], events[12:]
    assert [int(row["probe"]) for row in probes] == list(range(1, 13))
    selected, version, expired = start["selected"], start["peer"], 0
    for row in probes:
        assert row["before"] == selected and row["after"] in (leader, alternate)
        assert row["peer_version"] in (version, current)
        selected, version = row["after"], row["peer_version"]
        assert int(row["low"]) == (version == stale)
        assert expired <= int(row["expiries"]) <= 4
        expired = int(row["expiries"])
    missed = int(total["missing"])
    assert int(total["late"]) == 0 and int(total["expiries"]) == expired
    assert [int(row["reply"]) for row in replies] == list(range(missed + 1, 13))
    assert all(0 <= int(row["rtt_ms"]) < 1000 for row in replies)
    via = Counter(row["via"] for row in replies)
    assert via["old"] == int(total["old"]) and via["alternate"] == int(total["alternate"])
    assert via["old"] + via["alternate"] == 12 - missed
    if mode == "keep":
        assert missed == expired == 0
    else:
        assert 0 < missed < 12 and expired == 4 and via["alternate"] == 0
        assert version == current and selected == leader
        if start["peer"] == current:
            assert missed == 4
    return start, missed


def compare(build, seeds):
    for delay in (0, 100, 1000, 5000, 12000):
        losses = Counter()
        fresh = 0
        for seed in seeds:
            try:
                control, _ = run(build, seed, delay, "keep")
                cut, missed = run(build, seed, delay, "cut")
                assert control == cut
            except (AssertionError, ValueError, KeyError, subprocess.SubprocessError) as error:
                raise AssertionError(f"seed {seed} delay {delay}") from error
            fresh += cut["peer"] == cut["current"]
            losses[missed] += 1
        print(f"PASS  quiet_ms={delay} fresh={fresh}/{len(seeds)} alternate_selected={len(seeds)} "
              f"keep_missing=0 cut_missing={sum(n * k for n, k in losses.items())} "
              f"losses:seeds={dict(sorted(losses.items()))}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    compare(args.build, range(1, 101) if args.sweep else (1, 4, 16))
