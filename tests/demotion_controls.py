"""Match delayed demotion with equal-preference controls, with and without power loss."""
import argparse
from collections import Counter
import os
from pathlib import Path
import subprocess

if not __debug__:
    raise SystemExit("Comparison checks require Python assertions")


def trial(build, seed, mode):
    output = subprocess.check_output([build / "openbr-return-path", "--comparison", mode],
                                     env=dict(os.environ, OT_NEXUS_SEED=str(seed)), text=True, timeout=30)
    rows = [dict(field.split("=", 1) for field in line.split() if "=" in field)
            for line in output.splitlines() if line.startswith(("delayed timeout_ms=", "comparison "))]
    timeout, start, *events, total = rows
    old, alternate, base = start["old"], start["alternate"], int(start["peer_version"])
    assert old != alternate and timeout["peer_selected"] == old and int(timeout["peer_version"]) == base
    assert timeout["action"] == start["action"] == total["action"] == mode and timeout["timeout_ms"] == "5000"
    demote = mode in ("rollback", "demote-cut")
    cut = mode in ("cut", "demote-cut")
    # The peer misses the update while the gateways share it. The 100 ms
    # settling interval is identical even when there is no rollback.
    for row, changes in ((timeout, int(demote)), (start, int(demote) + (mode == "rollback"))):
        assert int(row["leader_version"]) == int(row["alternate_version"]) == (base + changes) % 256

    probes, replies = events[:12], events[12:]
    missed = int(total["missing"])
    assert int(total["late"]) == 0 and int(total["expiries"]) == missed
    assert [int(row["probe"]) for row in probes] == list(range(1, 13))
    assert [int(row["reply"]) for row in replies] == list(range(missed + 1, 13))
    assert all(0 <= int(row["rtt_ms"]) < 1000 for row in replies)
    via = Counter(row["via"] for row in replies)
    assert via["old"] == int(total["old"]) and via["alternate"] == int(total["alternate"])
    assert via["old"] + via["alternate"] == 12 - missed
    if cut:
        assert via["old"] == 0 and 1 <= missed <= 4
    else:
        assert missed == 0 and (demote or via["old"] == 12)

    first_low = None
    selected = old
    for i, row in enumerate(probes, 1):
        assert row["before"] == selected and row["after"] in (old, alternate)
        selected = row["after"]
        assert int(row["expiries"]) == min(i, missed)
        assert row["peer_version"] in (start["peer_version"], start["leader_version"])
        if row["low"] == "1":
            assert mode == "demote-cut" and row["peer_version"] == start["leader_version"]
            first_low = first_low or i
        else:
            assert row["low"] == "0" and first_low is None
        if cut:
            assert selected == (old if i < missed else alternate)
    if cut:
        # Either the low update arrives or four failed transmissions
        # change the route. Neither mechanism can recover earlier here.
        assert missed == min(4, first_low or 4)
    return (old, alternate, base), via["old"], missed, first_low


def compare(build, seeds):
    losses, rollback = Counter(), Counter()
    unseen = 0
    for seed in seeds:
        baseline = None
        for mode in ("keep", "rollback", "cut", "demote-cut"):
            try:
                pair, old, missed, low = trial(build, seed, mode)
                baseline = baseline or pair
                assert pair == baseline
            except (AssertionError, ValueError, KeyError, subprocess.SubprocessError) as error:
                raise AssertionError(f"seed {seed} mode {mode}") from error
            if mode == "rollback":
                rollback[old] += 1
            if mode == "demote-cut":
                losses[missed] += 1
                unseen += low is None
    count = len(seeds)
    print(f"PASS  {count} matched seeds, keep and rollback 12/12, rollback replies via original "
          f"(replies:seeds)={dict(sorted(rollback.items()))}")
    print(f"PASS  cut lost {4 * count}, demote-cut lost {sum(n * k for n, k in losses.items())}, "
          f"losses:seeds={dict(sorted(losses.items()))}, no low observed in 12 s={unseen}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    compare(args.build, range(1, 101) if args.sweep else (1, 4, 16))
