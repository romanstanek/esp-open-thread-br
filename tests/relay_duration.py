"""Compare reverse cuts from the same pre-restoration radio history."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess

from relay_long import analyze
from relay_long_mutations import check as mutations
from relay_stream import require, rotated


def pair(build, seed, mode, cut, payload):
    def run(binary, duration):
        args = [build / binary, "--relay-rotate", mode, str(cut), str(payload)]
        if duration == 12:
            args.append("--isolate-12")
        return subprocess.check_output(args, env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                       text=True, timeout=30)

    short = run("openbr-relay-trace", 4)
    control = {}
    rotated(run("openbr-return-path", 4), short, mode, cut, payload=payload, observations=(None, control))
    long = run("openbr-relay-trace", 12)
    untraced = run("openbr-return-path", 12)
    # Match the entire first handoff and all relay decisions through
    # the last common isolated probe in the reverse direction.
    boundary = f"\nradio ms={(cut + 4) * 1000} isolated=0"
    prefix, marker, _ = short.rpartition(boundary)
    require(marker and long.startswith(prefix + "\n"), "history diverged before short restoration")
    _, reverse = analyze(long, mode, cut, payload, stock=untraced)
    require(reverse["first_survivor"] is not None, "no survivor reply before radio restoration")
    require(reverse["first_restored"] == cut + 12, "miss at radio restoration")
    if seed == 1:
        mutations(long, mode, cut, payload)
    return control, reverse


def trial(build, seed):
    results = {}
    for payload in (8, 1232):
        for cut in (22, 24):
            for mode in ("equal", "low"):
                try:
                    results[payload, cut, mode] = pair(build, seed, mode, cut, payload)
                except Exception as error:
                    raise ValueError(f"seed={seed} payload={payload} cut={cut} mode={mode}: {error}") from error
    return results


def sweep(build, seeds):
    with ThreadPoolExecutor(max_workers=4) as pool:
        trials = list(pool.map(lambda seed: trial(build, seed), range(1, seeds + 1)))
    for arm in trials[0]:
        payload, cut, mode = arm
        short, long = zip(*(t[arm] for t in trials))
        change = [len(b["losses"]) - len(a["losses"]) for a, b in zip(short, long)]
        extra = [(b["no_route"][s], s in a["original"]) for a, b in zip(short, long)
                 for s in set(b["losses"]) - set(a["losses"])]
        first = [b["first_survivor"] - cut for b in long]
        resumed = [b["first_restored"] - cut - 12 for b in long]
        print(f"payload={payload} cut={cut} mode={mode} short={sum(len(a['losses']) for a in short)} "
              f"long={sum(len(b['losses']) for b in long)} fewer={sum(d < 0 for d in change)} "
              f"same={change.count(0)} more={sum(d > 0 for d in change)} "
              f"expiries={sum(a['retries'] for a in short)}/{sum(b['retries'] for b in long)} "
              f"extra={len(extra)} relay_drop={sum(node == 'relay' for node, _ in extra)} "
              f"short_original={sum(old for _, old in extra)} "
              f"survivor={len(first)} first_s={min(first)}..{max(first)} "
              f"after_restore_s={max(resumed)}")
    print(f"PASS  {seeds * len(trials[0])} paired reverse cuts with matched traffic before restoration")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--seeds", type=int, default=3, choices=range(1, 101), metavar="1..100")
    args = parser.parse_args()
    sweep(args.build, args.seeds)
