"""Shift just the returning B probe in the asymmetric four-router trial."""
import argparse
from collections import Counter
import os
from pathlib import Path
import re
import subprocess

from echo_edge import parse, trial


def shifted(build, seed, spacing, baseline):
    lines = subprocess.check_output(
        [build / "openbr-echo-metrics", "--edge-spacing-ms", str(spacing)], text=True,
        env=dict(os.environ, OT_NEXUS_SEED=str(seed))).splitlines()
    trace = lines.pop(18)
    match = re.fullmatch(r"dispatch start=(\d+) seq=9 at_request=([DXY])((?: (?:remove|add)=\d+)*)", trace)
    assert match and int(match[1]) == 453000 + spacing, trace
    run = parse(lines)
    # A's observation window varies with spacing. Its RTT and the complete
    # earlier rounds must agree. All dispatches after B keep their schedule.
    assert run[:16] == baseline[:16] and run[16].rep == baseline[16].rep
    assert all(p.credit for p in run[18:])
    if spacing == 1500:
        assert run == baseline
    return run[17], match[2], match[3]


def compare(build, full):
    baseline = trial(build, 23, "forward")
    counts = Counter()
    boundaries = (1300, 1430, 1431, 1432, 1433, 1500, 1535, 1541, 1542, 1545, 1546, 1560)
    for spacing in range(1300, 1561) if full else boundaries:
        p, via, events = shifted(build, 23, spacing, baseline)
        # The probe can move the addition itself. All times below are
        # relative to the start of the restored round on the Nexus clock.
        added = 1543 if spacing <= 1533 else spacing + 10 if spacing <= 1541 else 1545
        assert events == f" remove=409716 add={453000 + added}", (spacing, events)
        assert p.dst_link and p.req >= 0 and p.src_exp == p.dst_exp == p.sec == 0
        assert p.credit == int(not 1431 <= spacing <= 1541) and p.unknown == 1 - p.credit
        assert (p.out, p.src_link) == (("D", 1) if spacing >= 1546 else ("Y", 0))
        assert p.back == ("Y" if spacing < 1433 else "D")
        assert via == ("Y" if spacing < 1431 else "D")
        if p.credit and via == "D":
            assert spacing + p.rep >= added
        counts[p.back, via, p.credit] += 1
    print("seed 23 (return hop before, at request, credited)", dict(counts))
    if full:
        gaps = (1300, 1400, 1500, 1560, 1600, 1800, 2000, 2500)
        mismatched = Counter()
        for seed in range(1, 101):
            base = trial(build, seed, "forward")
            for spacing in gaps:
                p, _, _ = shifted(build, seed, spacing, base)
                assert p.credit == int((seed, spacing) != (23, 1500)), (seed, spacing)
                mismatched[spacing] += p.src_link != p.dst_link
        print("100 paired forward restorations, link disagreements", dict(mismatched))
    print("PASS  shifted dispatch, local router events and subsequent recovery")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    compare(args.build, args.full)
