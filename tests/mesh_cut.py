"""Compare both peers' full-sized return traffic after a silent gateway cut."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess


def run(build, path, mode, seed, order):
    label = f"{path=} {mode=} {seed=} {order=}"
    proc = subprocess.run([build / "openbr-stop-path", "--mesh-load", path, mode, order],
                          env=dict(os.environ, OT_NEXUS_SEED=str(seed)), timeout=30,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines = proc.stdout.splitlines()
    rows = [line.split() for line in lines if line.startswith("cut_")]
    if (proc.returncode or len(rows) != 121 or rows[-1] != lines[-1].split()
            or len(rows[-1]) != 3 or rows[-1][:2] != ["cut_restored", "128"]):
        raise ValueError(f"{label} incomplete restoration {proc.stdout[-500:]}")
    attached = int(rows[-1][2])
    if not 0 < attached <= 210000:
        raise ValueError(f"{label} invalid reattachment")
    received = missing = expired = latest = 0
    first = []
    for slot, row in enumerate(rows[:-1]):
        seq, peer, route, retries, rtt = map(int, row[1:])
        if (row[0] != "cut_probe" or seq != slot + 5 or peer != (slot % 2) ^ (order == "y-first")
                or route not in (0, 1, 2) or retries < 0 or not 0 <= rtt <= 500):
            raise ValueError(f"{label} invalid sample {row}")
        # 0 selects A, 1 selects B, 2 never reached the peer.
        success = mode == "promote" or (mode == "medium" and slot >= 8)
        if bool(rtt) != success or (route == 1) != success or (mode == "medium" and route == 2):
            raise ValueError(f"{label} unexpected recovery {row}")
        received += bool(rtt)
        missing += route == 2
        expired += retries
        latest = max(latest, rtt)
        if rtt and len(first) < 2:
            first.append(slot * 500 + rtt)
    return received, missing, expired, latest, max(first, default=0), attached


def sweep(build, seeds):
    cases = [(seed, order) for seed in seeds for order in ("x-first", "y-first")]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for path in ("cut", "cut-quiet"):
            for mode in ("passive", "medium", "promote"):
                futures = [pool.submit(run, build, path, mode, *case) for case in cases]
                replies, missed, expired, rtt, both, attached = zip(*(f.result() for f in futures))
                print(path, mode, "replies", sum(replies), "/", 120 * len(cases),
                      "requests missing", sum(missed), "peer retry expiries in slots", sum(expired),
                      "max RTT ms", max(rtt), "both replied from first send ms",
                      (min(both), max(both)) if any(both) else "never",
                      "router attachment ms", (min(attached), max(attached)), flush=True)
    print(f"PASS  {len(seeds)} seeds, both orders and ingress delays, all simulated gateways restored")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    sweep(args.build, range(1, 101) if args.sweep else (1, 4, 16))
