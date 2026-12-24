"""Match first wired requests after cable loss against child registration in Nexus."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import product
import os
from pathlib import Path
import re
import subprocess
from typing import NamedTuple


class Result(NamedTuple):
    child: int
    installed: int
    rio: int
    parent: int
    sent: int
    outcome: str
    retry: int
    eligible: int
    recovered: int


def run(job):
    build, poll, high, seed, gate, timers = job
    mode = "cable-high-wired" if high else "cable-wired"
    path = build / f"takeover-{poll}-{mode}-{gate}"
    path.mkdir(exist_ok=True)
    log = path / f"{seed}.log"
    with log.open("w") as out:
        result = subprocess.run([build / "openbr-renumber", "--radio-only", "--" + mode,
                                 "--takeover", gate, "--poll-ms", str(poll)],
                                env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                stdout=out, stderr=subprocess.STDOUT, timeout=30)
    text = log.read_text()
    if result.returncode or not text.endswith("PASS  wired takeover\n"):
        raise ValueError(f"Nexus failed in {log}")
    timeout, delay = timers
    if (text.count(f"external_poll_ms={poll}\n") != 1 or
            text.count(f"query_timeout={timeout} retry_delay={delay} maximum=120\n") != 1):
        raise ValueError(f"Unexpected poll or address query configuration in {log}")
    row, = re.findall(rf"^takeover gate={gate} rio=(\d+) child=(\d+) installed=(\d+) sent=(\d+) reply=(\d+)\n"
                      r"parent=(\d+) query=(\d+) retry=(\d+) cached=(\d+)$", text, re.M)
    rio, child, installed, sent, reply, parent, query, retry, cached = map(int, row)
    eligible = [child]
    if gate != "child":
        eligible.append((rio + 99) // 100 * 100)
    if gate == "registered":
        eligible.extend([parent, installed])
    if sent != max(eligible) + (500 if gate == "settled" else 0):
        raise ValueError(f"Wrong send time in {log}")
    eligible_again = recovered = 0
    if sent < installed:
        outcome = "ingress"
        valid = not (reply or query or retry or cached)
    elif reply:
        outcome = "delivered"
        valid = reply >= sent and cached and not retry
    else:
        outcome = "unresolved"
        # The resolver runs on a one-second ticker. Cache inspection
        # samples the first transition on a 100 ms boundary.
        if not (sent < parent <= retry and (timeout - 1)*1000 <= retry - sent <= timeout*1000 + 100):
            raise ValueError(f"Expected a query before observed registration in {log}")
        recovery, = re.findall(r"^eligible=(\d+) recovered=(\d+)$", text, re.M)
        eligible_again, recovered = map(int, recovery)
        if gate == "upstream":
            learned, = re.findall(r"^learned=(\d+) id=3$", text, re.M)
            valid = (sent < query < retry < int(learned) <= retry + 1000 <= recovered and
                     not eligible_again and cached)
        else:
            valid = (sent < query < retry < eligible_again < cached and recovered >= eligible_again and
                     abs(eligible_again - retry - delay*1000) <= 100)
    if not valid:
        raise ValueError(f"Unexplained result in {log}")
    if gate in ("registered", "settled") and outcome != "delivered":
        raise ValueError(f"Lost ready request in {log}")
    return Result(child, installed, rio, parent, sent, outcome, retry, eligible_again, recovered)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--board-timers", action="store_true")
    args = parser.parse_args()
    timers = (3, 15) if args.board_timers else (6, 4)
    seeds = range(1, 101) if args.full else (1, 4, 16, 86)
    gates = ("child", "advertised", "registered", "settled", "upstream")
    with ThreadPoolExecutor(max_workers=4) as pool:
        for poll, high in product((250, 1000, 5000), (False, True)):
            jobs = product([args.build.resolve()], [poll], [high], seeds, gates, [timers])
            rows = list(pool.map(run, jobs))
            for start in range(0, len(rows), len(gates)):
                matched = rows[start:start+len(gates)]
                if len({row[:2] for row in matched}) != 1:
                    raise ValueError(f"Child or policy changed across gates: {matched}")
                # The upstream arm only changes behavior after the first timeout.
                if matched[1][:7] != matched[4][:7]:
                    raise ValueError(f"Unmatched control: {matched}")
            for i, gate in enumerate(gates):
                group = rows[i::len(gates)]
                counts = Counter(row.outcome for row in group)
                if poll == 5000 and gate == "advertised" and not counts["unresolved"]:
                    raise ValueError("Missing sleepy-child query timeout control")
                print(f"poll={poll} custom={high} gate={gate} {dict(counts)}", flush=True)
                unresolved = [r for r in group if r.outcome == "unresolved"]
                if unresolved:
                    for label in ("retry", "eligible", "recovered"):
                        if label == "eligible" and gate == "upstream":
                            continue
                        values = [getattr(r, label) - r.sent for r in unresolved]
                        print(f"  {label}={min(values)}..{max(values)} ms")
    print(f"PASS  {len(seeds)*len(gates)*6} first-request cable simulations")


if __name__ == "__main__":
    main()
