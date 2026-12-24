"""Compare direct mesh recovery with the same four radios left separated."""
import argparse
from collections import Counter
from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess


@dataclass(frozen=True)
class Probe:
    out: str
    back: str
    req: int
    rep: int
    credit: int
    src_exp: int
    dst_exp: int
    unknown: int
    sec: int
    src_link: int
    dst_link: int

    def direct(self):
        return self.credit and self.out == self.back == "D"


def trial(build, seed, mode, keep=False):
    command = "--keep-edge-down" if keep else "--edge"
    result = subprocess.run([build / "openbr-echo-metrics", command, mode], check=True,
                            env=dict(os.environ, OT_NEXUS_SEED=str(seed)), text=True, stdout=subprocess.PIPE)
    return parse(result.stdout.splitlines())


def parse(lines):
    assert len(lines) == 30
    probes = []
    for i, line in enumerate(lines):
        match = re.fullmatch(rf"edge round={i//2} from={'AB'[i%2]} out=([DXY-]) back=([DXY-]) "
                             r"req=(-?\d+) rep=(-?\d+) credit=([01]) src_exp=(\d+) dst_exp=(\d+) "
                             r"unknown=(\d+) sec=(\d+) src_link=([01]) dst_link=([01])", line)
        assert match, line
        out, back, *values = match.groups()
        p = Probe(out, back, *map(int, values))
        assert -1 <= p.req <= 1500 and (p.rep == -1 or 0 <= p.req <= p.rep <= 1500)
        assert p.rep == -1 or p.rep < 1000
        assert p.credit == (p.rep >= 0)
        probes.append(p)
    return probes


def sweep(build, seeds):
    totals = {mode: Counter() for mode in ("forward", "reverse", "both")}
    for seed in seeds:
        control = trial(build, seed, "control")
        assert all(p.direct() for p in control)
        for mode, counts in totals.items():
            run = trial(build, seed, mode)
            held = trial(build, seed, mode, True)
            assert run[:2] == control[:2] and run[:16] == held[:16]
            assert all(p.credit for p in held[16:])
            for i, p in enumerate(run[16:], 16):
                missed = (mode, seed, i) == ("forward", 23, 17)
                assert p.credit == int(not missed), (seed, mode, i, p)
                assert (not p.src_link and p.back == "D") == missed
            assert run[2].req == control[2].req and run[2].credit == (mode == "forward")
            assert run[2].out == run[2].back == "D"
            assert all(p.credit and p.out in "XY" and p.back in "XY" for p in run[14:16])
            assert all(p.direct() for p in run[-2:])
            assert all(p.src_link and p.dst_link for p in run[-2:])
            cut = run[2:16]
            counts.update(missing_req=sum(p.req < 0 for p in cut),
                          missing_reply=sum(p.req >= 0 and p.rep < 0 for p in cut),
                          received_with_expiry=sum(p.credit and bool(p.src_exp or p.dst_exp) for p in cut),
                          link_disagreements=sum(p.src_link != p.dst_link for p in run[16:]),
                          unlinked_sender_direct_return=sum(not p.src_link and p.back == "D" for p in run[16:]),
                          restored_misses=sum(not p.credit for p in run[16:]),
                          held_misses=sum(not p.credit for p in held[16:]))
            last = max(i//2 for i, p in enumerate(cut) if not p.credit)
            counts[f"clean_from_{30*(last+1)}s"] += 1
            if mode == "forward" and seed == 23:
                p = run[17]
                assert p.out == "Y" and p.back == "D" and p.req >= 0 and p.rep == -1
                assert (p.src_link, p.dst_link) == (0, 1)
                assert (p.src_exp, p.dst_exp, p.unknown, p.sec) == (0, 0, 1, 0)
                assert held[17].credit and held[17].out == held[17].back == "Y"
                assert run[18].direct() and run[19].direct()
    for mode, counts in totals.items():
        print(mode, *[f"{key}={counts[key]}" for key in sorted(counts)])
    print(f"PASS  four-router edge restoration and continued isolation across {len(seeds)} seeds")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    sweep(args.build, range(1, 101) if args.full else (1, 23))
