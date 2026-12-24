"""Compare keeping and losing the alternate after a peer missed cancellation."""
import argparse
from collections import Counter
import os
from pathlib import Path
import subprocess

if not __debug__:
    raise SystemExit("Comparison checks require Python assertions")


def run(build, seed, delay, mode, steer):
    output = subprocess.check_output([build / "openbr-return-path", "--cancel-loss", mode, str(delay),
                                      *(["--steer"] if steer else [])],
                                     env=dict(os.environ, OT_NEXUS_SEED=str(seed)), text=True, timeout=30)
    start, *events, total = [dict(field.split("=", 1) for field in line.split() if "=" in field)
                             for line in output.splitlines() if line.startswith(("reverse start ", "comparison "))]
    assert start.pop("keep") == str(int(mode == "keep")) and total["action"] == mode
    assert int(start["quiet_ms"]) == delay and int(start["quiet_expiries"]) == 0
    leader, alternate = start["leader"], start["alternate"]
    assert leader != alternate and int(start["steer"]) == steer
    stale, equal, current = start["stale"], start["equal"], start["current"]
    assert int(equal) == (int(stale) + 1) % 256
    assert int(current) == (int(equal) + steer) % 256
    assert start["peer"] in (stale, equal, current) and (delay or start["peer"] == stale)
    confirmed = steer and start["peer"] == current
    assert start["selected"] == (leader if confirmed else alternate)
    probes, replies = events[:12], events[12:]
    assert [int(row["probe"]) for row in probes] == list(range(1, 13))
    selected, version, expired = start["selected"], start["peer"], 0
    for row in probes:
        assert row["before"] == selected and row["after"] in (leader, alternate)
        assert (int(row["peer_version"]) - int(stale)) % 256 in range(
            (int(version) - int(stale)) % 256, 2 + steer)
        selected, version = row["after"], row["peer_version"]
        assert int(row["low"]) == (version == stale)
        assert int(row["alternate_low"]) == (steer and version == current)
        if steer and version == current:
            assert selected == leader
        assert expired <= int(row["expiries"]) <= 4
        expired = int(row["expiries"])
    missed = int(total["missing"])
    assert int(total["late"]) == 0 and int(total["expiries"]) == expired
    assert [int(row["reply"]) for row in replies] == list(range(missed + 1, 13))
    assert all(0 <= int(row["rtt_ms"]) < 1000 for row in replies)
    via = Counter(row["via"] for row in replies)
    assert via["old"] == int(total["old"]) and via["alternate"] == int(total["alternate"])
    assert via["old"] + via["alternate"] == 12 - missed
    if confirmed:
        assert via["old"] == 12 and expired == 0
    if mode == "keep":
        assert missed == expired == 0
    else:
        assert missed < 12 and via["alternate"] == 0
        assert version == current and selected == leader
        if not steer:
            assert missed > 0 and expired == 4
            if start["peer"] == current:
                assert missed == 4
    return start, missed


def compare(build, seeds):
    for delay in (0, 100, 1000, 5000, 12000):
        losses, paired = Counter(), Counter()
        fresh = confirmed = 0
        for seed in seeds:
            try:
                trials = []
                for steer in (False, True):
                    control, _ = run(build, seed, delay, "keep", steer)
                    cut, missed = run(build, seed, delay, "cut", steer)
                    assert control == cut
                    trials.append((cut, missed))
                (baseline, original), (changed, missed) = trials
                for field in ("leader", "alternate", "stale", "equal"):
                    assert baseline[field] == changed[field]
            except (AssertionError, ValueError, KeyError, subprocess.SubprocessError) as error:
                raise AssertionError(f"seed {seed} delay {delay} steer {steer}") from error
            fresh += baseline["peer"] == baseline["current"]
            confirmed += changed["selected"] == changed["leader"]
            paired["fewer" if missed < original else "more" if missed > original else "same"] += 1
            paired["equal_missing"] += original
            paired["steered_missing"] += missed
            losses[missed] += 1
        print(f"PASS  quiet_ms={delay} seeds={len(seeds)} equal_fresh={fresh} steered_confirmed={confirmed} "
              f"keep_missing=0 equal_missing={paired['equal_missing']} steered_missing={paired['steered_missing']} "
              f"fewer={paired['fewer']} same={paired['same']} more={paired['more']} "
              f"steered_losses:seeds={dict(sorted(losses.items()))}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    compare(args.build, range(1, 101) if args.sweep else (1, 4, 16))
