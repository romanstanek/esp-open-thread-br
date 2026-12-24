"""Measure the unprobed peer's return path after steering and alternate loss."""
import argparse
from collections import Counter
import os
from pathlib import Path
import subprocess

if not __debug__:
    raise SystemExit("Paired return checks require assertions")


def trial(build, seed, scenario, active, cut):
    command = [build / "openbr-return-path", "--paired-return", "active" if active else "quiet",
               "cut" if cut else "keep", scenario]
    output = subprocess.check_output(command, env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                     text=True, timeout=30)
    start, left, right, first, second = [
        dict(item.split("=", 1) for item in line.split() if "=" in item)
        for line in output.splitlines() if line.startswith("paired ")]
    assert int(start.pop("cut")) == cut and int(start.pop("active")) == active
    assert int(start["delayed"]) == (scenario == "delayed")
    assert int(start["seconds"]) == (5 if scenario == "5" else 12)
    assert int(start["current"]) == (int(start["stale"]) + 2) % 256
    guard = int(start.pop("guard"))
    assert 0 <= guard <= (int(start["seconds"]) if active else 0)
    assert len({start["a"], start["b"], left["rloc"], right["rloc"]}) == 4
    losses = []
    for k, (peer, result) in enumerate(((left, first), (right, second))):
        assert int(peer["peer"]) == int(result["result"]) == k
        assert peer["fresh"] in ("0", "1")
        fresh = peer["fresh"] == "1"
        assert peer["selected"] == start["a" if fresh else "b"]
        a, b = int(result["via_a"]), int(result["via_b"])
        assert 0 <= a < 4096 and 0 <= b < 4096 and not (a & b)
        missing = 12 - (a | b).bit_count()
        if not cut:
            assert missing == 0
        else:
            assert b == 0
        if fresh:
            assert a == 4095
        # Retry counters cover all direct transmissions, including traffic
        # unrelated to this router's own echoes. Check receipt by ID.
        if cut and active and scenario == "delayed" and seed == 14:
            assert int(result["expiries"]) == 4
            assert a == (4095 if k == 0 else 0)
        losses.append(missing)
    return (start, left, right, guard), losses


def retry(build, seed, mode, baseline):
    output = subprocess.check_output([build / "openbr-return-path", "--paired-retry", mode],
                                     env=dict(os.environ, OT_NEXUS_SEED=str(seed)), text=True, timeout=30)
    start, left, right, attempt, decision, first, second = [
        dict(item.split("=", 1) for item in line.split() if "=" in item)
        for line in output.splitlines() if line.startswith(("paired ", "retry ", "decision "))]
    assert int(start.pop("cut")) == (mode != "keep") and start.pop("active") == "1"
    guard = int(start.pop("guard"))
    assert (start, left, right, guard) == baseline
    assert int(attempt["equal"]) == (int(start["current"]) + 1) % 256
    assert int(attempt["attempt"]) == (int(attempt["equal"]) + 1) % 256
    assert int(attempt["restored_ms"]) in range(100, 30001, 100)
    assert all(attempt[key] in (start["a"], start["b"]) for key in ("left", "right"))
    assert 4 <= int(attempt["first"]) <= 14
    assert int(attempt["ready"]) == (mode != "omit")
    assert int(decision["cut"]) == (mode == "cut")
    if mode == "omit":
        assert attempt["second"] == "0" and int(attempt["cleared_ms"]) in range(100, 30001, 100)
    else:
        assert 4 <= int(attempt["second"]) <= 14 and attempt["cleared_ms"] == "0"
    for k, row in enumerate((first, second)):
        assert int(row["result"]) == k
        a, b = int(row["via_a"]), int(row["via_b"])
        assert a | b == 4095 and not (a & b)
        if mode != "omit":
            assert a == 4095 and row["final"] == start["a"]
    return attempt


def compare(build, seeds, scenario):
    totals = Counter()
    examples = []
    recovery = []
    for seed in seeds:
        try:
            identities = []
            for active in (False, True):
                before, _ = trial(build, seed, scenario, active, False)
                observed, losses = trial(build, seed, scenario, active, True)
                assert observed == before
                start, left, right, guard = before
                identities.append((start, left["rloc"], right["rloc"]))
                if scenario == "delayed" and active and seed == 2:
                    # Ten consecutive returns through the survivor still
                    # leave the second peer using the gateway about to fail.
                    assert guard == 10 and left["fresh"] == "1" and right["fresh"] == "0"
                    assert losses == [0, 7]
                if active and scenario == "delayed":
                    keep = retry(build, seed, "keep", before)
                    assert retry(build, seed, "cut", before) == keep
                    omitted = retry(build, seed, "omit", before)
                    for field in ("equal", "restored_ms", "left", "right", "attempt", "first"):
                        assert omitted[field] == keep[field]
                    recovery.append(int(keep["restored_ms"]))
                prefix = "probed" if active else "quiet"
                totals[prefix + "_first_fresh"] += int(left["fresh"])
                totals[prefix + "_second_fresh"] += int(right["fresh"])
                totals[prefix + "_first_losses"] += losses[0]
                totals[prefix + "_second_losses"] += losses[1]
                if guard >= 4 and left["fresh"] == "1":
                    totals["four_replies"] += 1
                    if right["fresh"] == "0":
                        totals["stale_second"] += 1
                        totals["second_affected"] += losses[1] > 0
                        totals["second_misses"] += losses[1]
                        totals["second_all_missing"] += losses[1] == 12
                        if losses[1]:
                            examples.append(seed)
                    else:
                        totals["both_ready"] += 1
                        assert losses == [0, 0]
            assert identities[0] == identities[1]
        except (AssertionError, KeyError, ValueError, subprocess.SubprocessError) as error:
            raise AssertionError(f"scenario {scenario} seed {seed} active {active}") from error
    if recovery:
        print(f"PASS  {len(recovery)} matched retries, equal observed at {min(recovery)}-{max(recovery)} ms, "
              "missing last probe cancelled every cut", flush=True)
    print(f"PASS  paired return {scenario} {len(seeds)} seeds {dict(totals)} examples={examples[:3]}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    for scenario in ("5", "12", "delayed"):
        compare(args.build, range(1, 101) if args.sweep else (1, 2, 4, 14, 16), scenario)
