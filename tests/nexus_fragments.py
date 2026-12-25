"""Timed radio-only 1280-byte echo loss controls. No changes to SDK sources."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory

from fragment_source import DIGEST, fragment_changes
from nexus_fade import HERE, compile_trial, instrument

sys.path.insert(0, str(HERE.parent / "tools"))
from frag_timeouts import Event, Snapshot, decode


def instrument_fragments(build, temp, commands):
    obj = temp / "frag_ring.o"
    subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-c",
                    HERE.parent / "main/frag_timeouts.c", "-o", obj], check=True)
    return [instrument(build, temp, commands, "/core/thread/mesh_forwarder.cpp",
                       DIGEST, fragment_changes(), header="nexus_fragment.hpp"), obj]


MODES = ("clean", "once", "first", "drop", "delay", "discard")
FIELDS = ("tag offset attempts affected tx exhausted peer delivered pending next next_us after "
          "expired expiry final errors other tx_errors reverse_errors security discarded").split()


def validate(text, mode, reply):
    if mode not in MODES or reply not in (0, 1):
        raise ValueError("invalid fragment trial")
    rows = [line for line in text.splitlines() if line.startswith("fragment ")]
    pattern = rf"fragment mode={mode} reply={reply}" + "".join(rf" {name}=([0-9]+)" for name in FIELDS)
    match = re.fullmatch(pattern, rows[0]) if len(rows) == 1 else None
    if not match:
        raise ValueError("missing or malformed fragment evidence")
    data = dict(zip(FIELDS, map(int, match.groups())))
    complete = mode in ("once", "clean")
    partial = mode in ("drop", "delay", "discard")
    lost = mode in ("first", "drop")
    # Pinned timed-radio configuration. OT_ERROR_NO_ACK is 14.
    # A discard after successful reception leaves the link counters clean.
    expected = dict(affected=data["attempts"] if lost else int(mode not in ("clean", "discard")),
                    exhausted=int(lost), tx=14 if lost else 0, peer=int(complete or reply),
                    delivered=int(complete), pending=int(partial), next=1, after=int(partial),
                    expired=int(partial), final=0, errors=int(partial), other=0, tx_errors=int(lost), reverse_errors=0,
                    security=int(mode == "delay"), discarded=int(mode == "discard"))
    if (not 1 <= data["tag"] <= 65535 or data["offset"] != (0 if mode == "first" else 112)
            or data["attempts"] != (16 if lost else 2 if mode == "once" else 1)
            or not 0 < data["next_us"] <= 1000000
            or not (2000 < data["expiry"] <= 4000 if partial else data["expiry"] == 0)
            or any(data[k] != v for k, v in expected.items())):
        raise ValueError(f"inconsistent fragment evidence: {rows[0]}")
    return data


def verify_snapshot(text, row, reply):
    reports = [line for line in text.splitlines() if line.startswith("frag_timeouts ")]
    times = re.findall(r"^first_sent_ms=([0-9]+)$", text, re.M)
    if len(reports) != 1 or len(times) != 1 or int(times[0]) >= 2**32:
        raise ValueError("missing fragment history or send time")
    entries = ()
    if row["expired"]:
        entries = (Event("p" if reply else "r", (int(times[0]) + row["expiry"]) % 2**32,
                         123, 1, row["tag"], row["offset"]),)
    if decode(reports[0]) != Snapshot(len(entries), entries):
        raise ValueError("firmware timeout history disagrees with reassembly trace")


def run(temp, seed, mode, reply):
    result = subprocess.run([temp / "trial", "--mesh-load", "same", "serial", "b-first"],
                            cwd=temp, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
                            env=dict(os.environ, OT_NEXUS_SEED=str(seed), FRAGMENT_MODE=mode, FRAGMENT_REPLY=str(reply)))
    if result.returncode:
        raise RuntimeError(f"seed={seed} {mode} reply={reply}: {result.stdout[-500:]}")
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--seeds", type=int, default=10)
    args = parser.parse_args()
    if not 1 <= args.seeds < 2**32:
        parser.error("expected a positive uint32 seed count")
    build = args.build.resolve()
    timing = defaultdict(list)
    with TemporaryDirectory(dir=build) as directory, ThreadPoolExecutor(max_workers=4) as pool:
        temp = Path(directory)
        compile_trial(build, temp, fragments=instrument_fragments)
        for seed in range(1, args.seeds+1):
            for reply in (0, 1):
                trials = pool.map(lambda mode: run(temp, seed, mode, reply), MODES)
                tags = set()
                for mode, text in zip(MODES, trials):
                    try:
                        row = validate(text, mode, reply)
                        verify_snapshot(text, row, reply)
                    except ValueError as error:
                        raise ValueError(f"seed={seed}: {error}") from error
                    tags.add(row["tag"])
                    timing["second_us"].append(row["next_us"])
                    if row["expiry"]:
                        direction = "reply" if reply else "request"
                        timing[f"{direction}_{mode}_expiry_ms"].append(row["expiry"])
                    print(f"seed={seed} mode={mode} reply={reply}", *(f"{k}={v}" for k, v in row.items()))
                if len(tags) != 1:
                    raise ValueError(f"unmatched datagram tags at seed {seed}")
    for name, values in sorted(timing.items()):
        print(f"{name} count={len(values)} min={min(values)} median={median(values)} max={max(values)}")
    print(f"PASS  {args.seeds*2*len(MODES)} timed fragment trials in both directions")


if __name__ == "__main__":
    main()
