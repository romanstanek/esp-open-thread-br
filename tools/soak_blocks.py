"""Compare alternating mesh delays with post-wired timing and wired peaks."""
import argparse
from collections import defaultdict
from datetime import timedelta
import json
from math import lcm
from pathlib import Path
from statistics import median

from soak_deadlines import compare_rtts
from soak_neighbors import HORIZON, mesh_runs
from soak_report import MODES, require
from soak_routes import diagnostic_pairs


WAIT_US = 2_600_000
WIDTH = 7


def timing(value, controls):
    values = sorted(controls)
    summary = None
    if values:
        summary = dict(count=len(values), median_us=median(values), p95_us=values[(95*len(values)-1)//100],
                       at_least_as_large=sum(v >= value for v in values))
    return dict(value_us=value, controls=summary)


def blocks(pairs, rounds, mode, rtts):
    """Slide over all four-hit runs, retaining only intact intervening probes."""
    require(len(rtts) == len(rounds) and len(pairs) == 2 * len(rounds), "incomplete rounds")
    cycle = lcm(2, MODES[mode][1] // 30)
    residuals, peaks, clean = [], [], []
    controls = defaultdict(list)
    for i, completed in enumerate(rounds):
        a, b = pairs[2*i:2*i+2]
        require(a.index == b.index == i and (a.board, b.board) == ("s3", "waveshare")
                and (a.size, b.size) == ((8, 1232) if i % 2 else (1232, 8)), "unexpected wired round")
        # Both CLI RTTs sit inside the waits. Only subtract the fixed duration.
        elapsed = (completed - max(b.received.values())) // timedelta(microseconds=1)
        require(elapsed >= WAIT_US - 5000, f"round {i} too short for fixed waits")
        residuals.append(elapsed - WAIT_US)
        peaks.append({p.board: max(p.rtts) for p in (a, b) if None not in p.rtts})
        clean.append(all(ms is not None and ms < 1000 for row in (a.rtts, b.rtts, rtts[i]) for ms in row))
        start = i + 1 - WIDTH
        if start >= 0 and all(clean[start:i+1]):
            controls[start % cycle].append(start)

    def contrast(i):
        # Keep the numerator integral so equal contrasts give identical ranks.
        return (3 * sum(residuals[i:i+WIDTH:2]) - 4 * sum(residuals[i+1:i+WIDTH:2])) / 12

    def peak(i):
        return max(residuals[i:i+WIDTH:2])

    rows = []
    for run in mesh_runs(rtts):
        for offset in range(len(run["rtts_ms"]) - 3):
            if any(ms is None or ms >= 1000 for ms in run["intervening_ms"][offset:offset+3]):
                continue
            i = run["first_round"] + 2 * offset
            matched = [k for k in controls[i % cycle] if abs(k-i) >= WIDTH
                       and abs(rounds[k] - rounds[i]) <= HORIZON]
            # A final wired timeout can leave ping6 waiting after its last
            # receipt. Preserve raw intervals but suppress affected ranks.
            incomplete = [j for j in range(i, i+WIDTH) if "waveshare" not in peaks[j]]
            comparable = [] if incomplete else matched
            slots = []
            for j in range(WIDTH):
                idx = i + j
                wired = compare_rtts(peaks[idx], [peaks[k+j] for k in matched])
                # A single reply cannot establish the peak of the pair.
                slots.append(dict(round=idx, mp10_ms=rtts[idx][0], p4_ms=rtts[idx][1],
                                  residual=timing(residuals[idx], (residuals[k+j] for k in ([] if idx in incomplete else matched))),
                                  wired={name: wired.get(name) for name in ("s3", "waveshare")}))
            rows.append(dict(initiator=run["initiator"], first_round=i, controls=len(matched),
                             truncated_before=rounds[i] - rounds[0] < HORIZON,
                             truncated_after=rounds[-WIDTH] - rounds[i] < HORIZON,
                             incomplete_waveshare_rounds=incomplete,
                             contrast=timing(contrast(i), (contrast(k) for k in comparable)),
                             affected_peak=timing(peak(i), (peak(k) for k in comparable)), slots=slots))
    return sorted(rows, key=lambda row: row["first_round"])


def analyze(directory, root, mode, *, btmf=False, limit=None, fixed_waits=False):
    require(fixed_waits, "requires two fixed 1.3-second console waits")
    rtts = []
    result, pairs, rounds = diagnostic_pairs(directory, root, mode, btmf, allow_wired_loss=True, mesh_rtts=rtts)
    if limit is None:
        limit = len(rounds)
    require(0 < limit <= len(rounds), "invalid round limit")
    require(len(rtts) == len(rounds) and len(pairs) == 2 * len(rounds), "inconsistent capture length")
    return dict(diagnostic_only=True, passed=False, rounds=limit, validated_rounds=len(rounds),
                health_issues=result["health_issues"], fixed_wait_us=WAIT_US, window_s=int(HORIZON.total_seconds()),
                blocks=blocks(pairs[:2*limit], rounds[:limit], mode, rtts[:limit]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--rounds", type=int)
    parser.add_argument("--fixed-waits", action="store_true", required=True,
                        help="confirm two fixed 1.3-second CLI waits in every round")
    args = parser.parse_args()
    try:
        summary = analyze(args.directory, args.build_root, args.mode, btmf=args.btmf, limit=args.rounds,
                          fixed_waits=args.fixed_waits)
    except (OSError, ValueError, OverflowError, RecursionError):
        parser.error("check fixed waits, the round limit, completed samples and build evidence")
    print(json.dumps(summary, indent=2))
