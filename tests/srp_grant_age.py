"""Pair Nexus SRP recovery with an aged or freshly armed standby UDP grant."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
from statistics import median
import subprocess


CUT = 150000
LIFETIME = 300000
PROBE = 3000
PASS = "PASS  timed survivor grant, rearm and withdrawal"
PACKET = re.compile(r"wired token=([123]) via=([12]) attempts=1 forwarded=([01]) "
                    r"delivered=([01]) returned=([01]) received=([01]) reply_via=([012])")
TIMING = re.compile(r"removed=(\d+) selected=(\d+) committed=(\d+) resolved=(\d+)")
AGES = re.compile(r"wired_age request_ms=(\d+) return_ms=(-1|\d+)")
CACHE = re.compile(r"incomplete_ms=(\d+) first_update=(\d+)")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def fields(pattern, line):
    match = pattern.fullmatch(line)
    require(match, f"invalid {pattern.pattern.split('=')[0]} record")
    return tuple(map(int, match.groups()))


def parse(stdout, mode):
    """Check a single run, distinguishing a lost request from a denied return."""
    require(mode in ("aged", "fresh"), "unknown grant mode")
    lines = stdout.splitlines()
    # Keep timestamped Nexus traffic for matching the two simulations.
    rows = [line for line in lines if not re.match(r"^\d\d:\d\d:\d\d\.\d+ ", line)]
    require(len(rows) == 8 and rows[-1] == lines[-1] == PASS, "missing trials or withdrawal")
    baseline, cut, timing, probe, ages, rearm, cache, _ = rows
    require(fields(PACKET, baseline) in ((1, 1, 1, 1, 1, 1, 1), (1, 1, 1, 1, 1, 1, 2)),
            "invalid baseline UDP path")
    require(cut == f"wired_cut age_ms={CUT} refreshed={int(mode == 'fresh')}", "invalid grant at cut")
    removed, selected, committed, resolved = fields(TIMING, timing)
    incomplete, updated = fields(CACHE, cache)
    require(0 < removed == selected <= committed < updated <= resolved <= 600000
            and incomplete < resolved
            and all(t % 100 == 0 for t in (removed, selected, committed, resolved, updated, incomplete)),
            "invalid DNS-SD recovery timing")
    request, reply = fields(AGES, ages)
    # Both router callbacks use the same grant clock. The return can
    # cross expiry even if the request arrived before the deadline.
    sent = resolved + (CUT if mode == "aged" else 0)
    require(sent <= request <= sent + PROBE, "request outside recovered probe")
    forwarded = int(request < LIFETIME)
    if forwarded:
        require(request <= reply <= sent + PROBE, "return outside recovered probe")
    else:
        require(reply == -1, "return after denied request")
    received = int(0 <= reply < LIFETIME)
    require(fields(PACKET, probe) == (2, 2, forwarded, forwarded, forwarded, received, 2 * forwarded),
            "unexpected recovered UDP path")
    require(fields(PACKET, rearm) == (3, 2, 1, 1, 1, 1, 2), "failed UDP recovery after rearm")
    prefix = tuple(line for line in lines[:lines.index(timing)] if line != cut)
    return dict(mode=mode, prefix=prefix, removed=removed, selected=selected, committed=committed,
                resolved=resolved, incomplete_ms=incomplete, first_update=updated,
                request_ms=request, return_ms=reply, forwarded=forwarded, received=received)


def compare(aged, fresh):
    """The standby grant clock is the only intervention before the first probe."""
    require((aged["mode"], fresh["mode"]) == ("aged", "fresh"), "wrong grant pair")
    require(aged["prefix"] == fresh["prefix"], "unmatched traffic before recovery")
    for key in ("removed", "selected", "committed", "resolved", "incomplete_ms", "first_update"):
        require(aged[key] == fresh[key], f"unmatched DNS-SD {key}")
    require(aged["request_ms"] - fresh["request_ms"] == CUT, "unmatched request timing")
    if aged["forwarded"] and fresh["forwarded"]:
        require(aged["return_ms"] - fresh["return_ms"] == CUT, "unmatched return timing")
    require(fresh["received"], "fresh grant failed to deliver")
    return aged, fresh


def paired(build, seed):
    trials = []
    for mode in ("aged", "fresh"):
        path = build / f"srp-wired-{mode}" / f"{seed}.log"
        try:
            with path.open("w") as log:
                subprocess.run([build / "openbr-srp-handoff", f"--wired-{mode}"],
                               env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                               stdout=log, stderr=subprocess.STDOUT, check=True, timeout=30)
            trials.append(parse(path.read_text(), mode))
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise ValueError(f"seed={seed} {mode} see {path}: {error}") from error
    try:
        return compare(*trials)
    except ValueError as error:
        raise ValueError(f"seed={seed}: {error}") from error


def bounds(values):
    return f"{min(values)}/{median(values)}/{max(values)}" if values else "none"


def sweep(build, seeds):
    for mode in ("aged", "fresh"):
        (build / f"srp-wired-{mode}").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        aged, fresh = zip(*pool.map(lambda seed: paired(build, seed), range(1, seeds + 1)))
    for key in ("removed", "committed", "resolved", "incomplete_ms", "first_update"):
        print(f"matched {key} min/median/max ms={bounds([row[key] for row in aged])}")
    for mode, rows in (("aged", aged), ("fresh", fresh)):
        ages = [row["request_ms"] for row in rows]
        returns = [row["return_ms"] for row in rows if row["forwarded"]]
        requests = sum(row["forwarded"] for row in rows)
        replies = sum(row["received"] for row in rows)
        print(f"{mode} min/median/max request_age_ms={bounds(ages)} return_age_ms={bounds(returns)} "
              f"request_denied={seeds-requests} return_denied={requests-replies} "
              f"received={replies}/{seeds} rearmed={seeds} withdrawn={seeds}")
    outcomes = Counter((a["received"], b["received"]) for a, b in zip(aged, fresh))
    print(f"paired deliveries both={outcomes[1, 1]} fresh_only={outcomes[0, 1]} "
          f"aged_only={outcomes[1, 0]} neither={outcomes[0, 0]}")
    print(f"PASS  {seeds} matched Nexus SRP recovery pairs with timed survivor grants")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--seeds", type=int, default=100, choices=range(1, 101), metavar="1..100")
    args = parser.parse_args()
    sweep(args.build.resolve(), args.seeds)
