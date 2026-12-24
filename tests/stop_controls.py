"""Compare immediate withdrawal, unchanged routing and cancelled demotion in Nexus."""
import argparse
from collections import Counter, namedtuple
import os
from pathlib import Path
import re
import subprocess


PAIRS = (("return", "equal"), ("early-stop", "early-equal"), ("staged", "cancel"))
LIVE = {"equal", "early-equal", "cancel"}
Probe = namedtuple("Probe", "selected returned delivered")
ROW = re.compile(r"seq=(\d+) ingress=(old|new) accepted=1 peer=1 selected=([0-9a-f]{4}) "
                 r"return=([0-9a-f]{4}) delivered=([01])")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def parse(lines, mode, size):
    probes = []
    switch = 9 if mode in ("return", "equal") else 6
    cache = [line for line in lines if line.startswith("survivor ")]
    require(cache == ["survivor before9=" + ("absent" if switch == 9 else "cached")],
            "unexpected survivor address cache before sequence 9")
    timing = [line for line in lines if line.startswith("probe9 ")]
    require(len(timing) == 1, "missing or ambiguous timing")
    sample = re.fullmatch(rf"probe9 bytes={size} peer_ms=(\d+) return_ms=\d+", timing[0])
    require(sample, "wrong probe size or timing")
    for line in lines:
        if not line.startswith("seq="):
            continue
        match = ROW.fullmatch(line)
        index = len(probes)
        require(match and match[1] == str(index) and match[2] == ("old" if index < switch else "new"),
                f"unexpected probe at index {index}")
        delivered = match[5] == "1"
        require(delivered or (index == 9 and mode in ("return", "early-stop")), "unexpected loss")
        probes.append(Probe(match[3], match[4], delivered))
    require(len(probes) == 24, "expected 24 probe events")
    footer = re.fullmatch(rf"PASS  stop mode={mode} seq9=([a-z-]+) delivered=(\d+)/24 rio_ms=(\d+) lead_ms=0",
                          lines[-1])
    require(footer and sum(line.startswith("PASS  stop ") for line in lines) == 1 and
            int(footer[2]) == sum(p.delivered for p in probes), "missing or inconsistent result")
    require(int(footer[3]) <= (0 if mode in LIVE else 100), "unexpected withdrawal time")
    return probes, footer[1], int(sample[1])


def compare(trials):
    # These runs differ only at sequence 9. Moving ingress from 9 to 6
    # can itself change routing, so compare those controls only through 5.
    for stop, keep in PAIRS:
        require(trials[stop][0][:9] == trials[keep][0][:9], f"unmatched baseline for {stop}/{keep}")
    require(trials["return"][0][:6] == trials["early-stop"][0][:6], "unmatched early switch baseline")
    immediate = trials["return"][0]
    old, new = immediate[0].returned, immediate[-1].returned
    require(old != new and "ffff" not in (old, new), "missing distinct gateways")
    names = {old: "old", new: "new"}
    for mode, (probes, outcome, _) in trials.items():
        require(probes[0].selected == probes[0].returned == old, f"{mode}: wrong initial gateway")
        for i, probe in enumerate(probes):
            require(probe.selected in names and probe.returned in names, f"{mode}: unknown gateway")
            if mode in ("staged", "cancel") and 6 <= i <= 9:
                require(probe.selected == probe.returned == new, f"{mode}: unconfirmed survivor at {i}")
            if mode not in LIVE and i > 9:
                require(probe.selected == probe.returned == new, f"{mode}: stopped gateway still in use")
        ninth = probes[9]
        if mode in LIVE:
            expected = "retained"
        elif not ninth.delivered:
            require(ninth.returned == old, f"{mode}: loss outside departing gateway")
            expected = "stale-return"
        else:
            require(ninth.returned == new, f"{mode}: delivery through stopped gateway")
            expected = names[ninth.selected] + "-lookup"
        require(outcome == expected, f"{mode}: sequence 9 disagrees with result")
    return names


def run(build, seeds, size):
    directory = build / "stop-controls"
    directory.mkdir(exist_ok=True)
    routes = {mode: Counter() for pair in PAIRS for mode in pair}
    peer_times = {mode: [] for mode in routes}
    paired_loss = Counter()
    outcomes = {pair: Counter() for pair in PAIRS}
    for seed in seeds:
        trials = {}
        for mode in routes:
            log = directory / f"{mode}-{size}-{seed}.log"
            cmd = [build / "openbr-stop-path", mode]
            if size == 1280:
                cmd.append("--mtu")
            try:
                with log.open("w") as stream:
                    subprocess.run(cmd, env=dict(os.environ, OT_NEXUS_SEED=str(seed)), check=True,
                                   stdout=stream, stderr=subprocess.STDOUT, timeout=30)
                trials[mode] = parse(log.read_text().splitlines(), mode, size)
            except (ValueError, subprocess.SubprocessError) as error:
                raise SystemExit(f"{log}: {error}") from error
        try:
            names = compare(trials)
        except ValueError as error:
            raise SystemExit(f"seed={seed} bytes={size}: {error}") from error
        for mode, (probes, _, elapsed) in trials.items():
            peer_times[mode].append(elapsed)
            p = probes[9]
            routes[mode][f"{names[p.selected]}->{names[p.returned]}"] += 1
        for stop, keep in PAIRS:
            outcomes[stop, keep][trials[stop][1], trials[keep][1]] += 1
        paired_loss[tuple(mode for mode in ("return", "early-stop") if not trials[mode][0][9].delivered)] += 1
    for mode, counts in routes.items():
        print(f"seq9 bytes={size} mode={mode} peer_ms={min(peer_times[mode])}..{max(peer_times[mode])} "
              f"selected->return {dict(sorted(counts.items()))}")
    print(f"seq9 bytes={size} lost by switch schedule {dict(sorted(paired_loss.items()))}")
    for (stop, keep), counts in outcomes.items():
        losses = counts["stale-return", "retained"]
        print(f"PASS  paired stop bytes={size} {stop}/{keep} seeds={len(seeds)} "
              f"stop_losses={losses} retained_losses=0 outcomes={dict(sorted(counts.items()))}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--sweep", action="store_true", help="compare seeds 1–100")
    args = parser.parse_args()
    for size in (56, 1280):
        run(args.build, range(1, 101) if args.sweep else (1, 4, 16), size)
