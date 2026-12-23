"""Diagnose a completed baseline soak short only on P4. Never qualifies a run."""
import argparse
import json
from pathlib import Path

from soak_report import MODES, report, require


def check(directory, root):
    # Use the fleet results from this exact replay. The private boundary also
    # contains endpoint identities and must never be included in the summary.
    boundary = {}
    try:
        result = report(Path(directory), Path(root), "soak", boundary=boundary)
    except OSError:
        raise ValueError("cannot read completed soak") from None
    require(not result["passed"] and not result["diagnostic_only"]
            and result["build_profile"] == "baseline" and result["health_issues"] == ["p4"],
            "expected an otherwise clean baseline soak with a P4 finding")
    p4 = boundary["boards"]["p4"]
    require(p4["issues"] == {"insufficient_span": 1}, "expected only insufficient P4 span")
    span, interval = MODES["soak"]
    shortfall = span - p4["longest_run_s"]
    require(1 <= shortfall <= 10 and result["clocks"]["p4"]["span_margin_s"] == -shortfall,
            "expected a P4 shortfall of 1 to 10 seconds")
    probes = result["probes"]
    rounds = span // 30
    require(result["samples"] == span // interval + 1 and probes["rounds"] == rounds
            and probes["wired_replies"] == 4 * rounds and probes["mesh_replies"] == 2 * rounds,
            "incomplete mixed workload")
    return dict(passed=False, diagnostic_only=True, end=result["end"], board="p4",
                shortfall_s=shortfall, samples=result["samples"], rounds=rounds)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    try:
        print(json.dumps(check(args.directory, args.build_root), sort_keys=True))
    except ValueError as error:
        parser.error(str(error))
