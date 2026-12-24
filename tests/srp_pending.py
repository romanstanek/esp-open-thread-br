"""Compare SRP edits made during an outage with edits made after takeover."""
import argparse
import os
from pathlib import Path
import statistics
import subprocess

if not __debug__:
    raise SystemExit("SRP checks require Python assertions")


def trial(build, seed, immediate):
    mode = "--pending" if immediate else "--deferred"
    output = subprocess.check_output([build / "openbr-srp-handoff", mode],
                                     env=dict(os.environ, OT_NEXUS_SEED=str(seed)), text=True, timeout=30)
    assert output.splitlines()[-1] == "PASS  service edit across power loss, two observers, UDP and withdrawal"
    row, = [line for line in output.splitlines() if line.startswith("pending ")]
    result = {key: int(value) for key, value in (field.split("=") for field in row.split()[1:])}
    assert result["immediate"] == immediate and result["delivered"] == (2 if immediate else 1)
    assert 0 < result["removed"] <= result["done"]
    assert 3000 < result["selected"] <= result["committed"] <= result["done"] <= 600000
    assert result["selected"] <= min(result["warm"], result["cold"])
    assert max(result["cold"], result["warm"]) <= result["done"]
    assert sum(result[key] for key in ("original", "missing", "mixed")) == result["warm"] - 100
    return result


def compare(build, seeds):
    pairs = []
    for seed in seeds:
        try:
            pairs.append((trial(build, seed, True), trial(build, seed, False)))
        except (AssertionError, KeyError, ValueError, subprocess.SubprocessError) as error:
            raise AssertionError(f"pending SRP seed {seed}") from error
    for i, name in enumerate(("pending", "deferred")):
        rows = [pair[i] for pair in pairs]
        print(name, "selection at removal", sum(r["selected"] == r["removed"] for r in rows),
              "warm and cold same sample", sum(r["warm"] == r["cold"] for r in rows))
    for key in ("removed", "selected", "committed", "warm", "cold", "original", "missing", "mixed"):
        pending, deferred = zip(*((a[key], b[key]) for a, b in pairs))
        delta = [a - b for a, b in zip(pending, deferred)]
        for label, values in (("pending", pending), ("deferred", deferred), ("paired difference", delta)):
            print(f"{label} {key} ms min={min(values)} median={statistics.median(values)} max={max(values)}")
        print(f"{key} pending earlier={sum(n < 0 for n in delta)}/{len(pairs)}")
    print(f"PASS  {len(pairs)} matched SRP edits, two browsers, port delivery, stability and removal")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    compare(args.build, range(1, 101) if args.sweep else (1, 4, 16))
