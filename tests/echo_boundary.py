"""Move one Nexus frame across the observed child removal, preserving prior traffic."""
import argparse
import os
from pathlib import Path
import re
import subprocess

from echo_promotion import parse


def experiment(binary, seed):
    def run(*args):
        result = subprocess.run([binary, *map(str, args)], check=True, text=True,
                                env=dict(os.environ, OT_NEXUS_SEED=str(seed)), stdout=subprocess.PIPE)
        return result.stdout.splitlines()

    baseline = run("--deadline")
    _, promotion = parse(baseline, "deadline")
    if not promotion or not promotion[-1]:
        return False
    seq, slot, hits, due, router, removed, added, _, _ = promotion
    sent = due - slot
    assert hits == 1 and sent < removed == added
    reference = None
    for offset in (due - removed, -1, 0, 1):
        hold = removed + offset - sent
        assert 0 <= hold <= 1002000
        lines = run("--single-hold", slot, hold)
        observation = re.fullmatch(r"single start_us=(\d+) request_ms=(\d+) reply_seq=(-?\d+) "
                                   r"credited=([01]) sec=(\d+)", lines.pop(6))
        assert observation, (seed, offset, lines)
        start, request, reply, credited, sec = map(int, observation.groups())
        if reference is None:
            assert lines == baseline
            reference = start, request
        assert reference == (start, request)
        assert start // 1000 <= request <= (start + sent) // 1000
        lost = int(offset > 0)
        assert (reply, credited, sec) == (-1 if lost else seq, 1 - lost, 0), (seed, offset, observation.group())
        assert lines[:7] == baseline[:7] and lines[6] == "first_frame role=child"
        assert lines[7] == (f"promotion from=A seq={seq} delay_us={hold} hits=1 first_due_us={removed+offset} "
                            f"router_us={router} removed_us={removed} added_us={added} unknown={lost} missing={lost}")
        if lost:
            assert lines[8] == f"missing delay_us={hold} child_to_router=1 unknown=1"
        assert lines[-1] == baseline[-1]
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    seeds = range(1, 101) if args.full else (1,)
    matched = sum(experiment(args.build / "openbr-echo-metrics", seed) for seed in seeds)
    assert matched == (53 if args.full else 1)
    print(f"PASS  {matched} matched promotions at -1, 0, +1 us around child removal")
