"""Compare five-minute IP deltas when the second mesh probe times out."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from nexus_fade import compile_trial

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from echo_intervals import matching_sequences

FAULTS = ("clean", "drop-request", "drop-reply", "delay-request", "delay-reply", "silent-responder",
          "allocation-failure", "preparation-failure", "submission-failure")


def trial(temp, seed, extra, offset, fault):
    run = subprocess.run([temp / "trial", "--mesh-load", "same", "serial", "b-first"], cwd=temp,
                         env=dict(os.environ, OT_NEXUS_SEED=str(seed), FAULT=str(fault),
                                  OFFSET=str(offset), EXTRA=str(extra)),
                         text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
    label = f"{seed=} {extra=} {offset=} {FAULTS[fault]}"
    rows = [line.split() for line in run.stdout.splitlines() if line.startswith(("interval ", "delta "))]
    if run.returncode or len(rows) != 5 or rows[0][0] != "interval":
        raise ValueError(f"{label} incomplete trial {run.stdout[-250:]}")
    hits, *observed = map(int, rows[0][1:])
    active = fault if not offset else 0
    # CLI replies, request and reply callbacks, direct retry expiries on A and B.
    expected = [10 - bool(active), 10 - (active in (1, 7, 8)), 10 - (active in (1, 2, 5, 6, 7, 8)),
                int(active == 1), int(active == 2)]
    if bool(hits) != (active in (1, 2, 3, 4)) or observed != expected:
        raise ValueError(f"{label} {hits=} {observed=} {expected=}")
    submission, = [line for line in run.stdout.splitlines() if line.startswith("submission ")]
    *stages, denied = map(int, submission.split()[1:])
    submit = int(active not in (1, 5, 6, 7, 8))  # Fault 8 bypasses SendDatagram.
    # ICMP dispatch, attempted allocation, allocation failure, IPv6 submission, acceptance.
    expected_stages = [int(active != 1), int(active not in (1, 5)), int(active == 6), submit, submit]
    if stages != expected_stages or bool(denied) != (active == 6):
        raise ValueError(f"{label} unexpected reply stages {submission}")
    outcome, = [line for line in run.stdout.splitlines() if line.startswith("outcome ")]
    expected_outcome = {1: "-", 5: "s", 6: "a", 7: "p", 8: "f"}.get(active, "q")
    if outcome != "outcome " + expected_outcome:
        raise ValueError(f"{label} recorded {outcome}, inconsistent with {submission}")
    history, = [line for line in run.stdout.splitlines() if line.startswith("history ")]
    _, seq, *entries = history.split()
    requests, replies = [], []
    for entry in entries:
        key, pair = entry.split("=")
        {"req": requests, "reply": replies}[key].append(int(pair.split(",")[0]))
    if [len(requests), len(replies)] != observed[1:3]:
        raise ValueError(f"{label} incomplete callback rings")
    if active in (1, 2, 5, 6, 7, 8):
        gap = "request" if active in (1, 7, 8) else "reply"
        if not matching_sequences(requests, replies, int(seq), 2, 10, gap):
            raise ValueError(f"{label} mismatched callback gap")
    else:
        expected_seq = [(int(seq) - 2 + i) % 65536 for i in range(10)]
        if requests != expected_seq or replies != expected_seq:
            raise ValueError(f"{label} missing or reordered callbacks")
    success = []
    for index, row in enumerate(rows[1:]):
        if row[:2] != ["delta", str(index)]:
            raise ValueError(f"{label} missing board {index}")
        tx, tx_err, rx, rx_err = map(int, row[2:])
        if tx_err != int(active in (1, 2) and index == active - 1) or rx_err or not min(tx, rx):
            raise ValueError(f"{label} unexpected IP counters {row}")
        success.extend((tx, rx))
    return tuple(success), history


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    seeds = range(1, 101) if args.sweep else (1, 2, 18)
    with TemporaryDirectory() as directory, ThreadPoolExecutor(max_workers=3) as pool:
        temp = Path(directory)
        compile_trial(args.build.resolve(), temp, interval=True)
        count = 0
        for extra in (0, 231):
            def batch(offset, fault):
                nonlocal count
                count += len(seeds)
                return list(pool.map(lambda seed: trial(temp, seed, extra, offset, fault), seeds))

            baseline, _ = zip(*batch(0, 0))
            clean = set(baseline)
            clean_pairs = {(row[2], row[1]) for row in baseline}
            for offset in (0, 70):
                for fault, name in enumerate(FAULTS[1:], 1):
                    if offset and fault >= 6:
                        continue  # Synchronous faults have no later window.
                    results, histories = zip(*batch(offset, fault))
                    if name == "silent-responder" and not offset:
                        silent = results, histories
                    if name == "allocation-failure":
                        print(f"gap={1300 + extra} allocation vs silent "
                              f"same counters={sum(a == b for a, b in zip(results, silent[0]))}/{len(seeds)} "
                              f"same callback sequences and times={sum(a == b for a, b in zip(histories, silent[1]))}/{len(seeds)}")
                    same = sum(a == b for a, b in zip(results, baseline))
                    if offset and same != len(seeds):
                        raise ValueError(f"{name} late control changed IP counters without a radio hit")
                    if not offset and name in ("silent-responder", "delay-reply"):
                        matched = sum((row[2], row[1]) in clean_pairs for row in results)
                        higher = sum((row[2]+1, row[1]+1) in clean_pairs for row in results)
                        print(f"gap={1300 + extra} {name} clean B TX/A RX matches={matched}/{len(seeds)} "
                              f"both one higher={higher}/{len(seeds)}")
                    if name == "silent-responder" and not offset:
                        # Index order is TX, RX on A, B and the two wired peers.
                        delta = (0, -1, -1, 0, 0, 0, 0, 0)
                        exact = sum(tuple(x-y for x, y in zip(row, control)) == delta
                                    for row, control in zip(results, baseline))
                        print(f"gap={1300 + extra} silent-responder only B TX and A RX down one={exact}/{len(seeds)} "
                              f"matches any clean seed={sum(row in clean for row in results)}/{len(seeds)}")
                    print(f"gap={1300 + extra} offset={offset} {name} unchanged IP successes={same}/{len(seeds)}",
                          flush=True)
    print(f"PASS  {count} ten-round intervals with 40 wired replies and ten first-leg replies each")


if __name__ == "__main__":
    main()
