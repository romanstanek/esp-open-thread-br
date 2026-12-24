"""Replay paired two-node Nexus echo promotion controls from saved logs."""
import argparse
from collections import Counter
from pathlib import Path
import re

MODES = ("immediate", "deadline", "settled")
FIELDS = ("early", "tied", "credited_at_tie", "late", "missing", "promotions")
DELAYS = range(988000, 1002001, 250)


def parse(lines, mode, *, fixed_us=None):
    rows = iter(lines)

    def read(pattern):
        line = next(rows, "")
        match = re.fullmatch(pattern, line, re.ASCII)
        if not match:
            raise ValueError(f"unexpected or missing sweep row {line!r}")
        return tuple(map(int, match.groups()))

    counts = Counter()
    for sender, start in (("A", 45000), ("B", 46500)):
        req, reply = read(rf"echo case=ok from={sender} start_ms={start} req_seq=1 req_ms=(\d+) "
                          r"reply_seq=1 reply_ms=(\d+) next_seq=-1 next_ms=-1")
        if not start <= req <= reply < start + 1000:
            raise ValueError("invalid warmup callback timing")
    for kind, seq in (("reply", 3), ("request", 5)):
        # Each pair runs A then B. Count trials with increments, since a
        # single retry can coincide with more than one MAC security error.
        pattern = rf"reorder delayed={kind} rx_security_errors=(\d+) retry_seq={seq}"
        errors = [read(pattern)[0] for _ in range(2)]
        if not any(errors) or max(errors) >= 2**32:
            raise ValueError("invalid retry security counters")
        counts.update(retries=2, security_increments=sum(bool(n) for n in errors))

    promotion = None
    if len(lines) > 6 and lines[6].startswith("first_frame "):
        role = next(rows)
        if role not in ("first_frame role=child", "first_frame role=router"):
            raise ValueError("invalid transmitter role")
        child = role == "first_frame role=child"
        promotion = read(r"promotion from=A seq=(\d+) delay_us=(\d+) hits=(\d+) first_due_us=(\d+) "
                         r"router_us=(\d+) removed_us=(-1|\d+) added_us=(-1|\d+) unknown=(\d+) missing=([01])")
    absent = None
    if any(line.startswith("missing ") for line in lines):
        absent, = read(r"missing delay_us=(\d+) child_to_router=1 unknown=1")
        if mode != "deadline" or absent not in (DELAYS if fixed_us is None else (fixed_us,)):
            raise ValueError("unexpected missing callback")

    for sender in ("A", "B"):
        values = read(f"deadline from={sender} " + " ".join(rf"{field}=(\d+)" for field in FIELDS))
        early, tied, credited, late, missing, promotions = values
        if (early + tied + late + missing != len(DELAYS) or credited > tied or
                missing != int(absent is not None and sender == "A") or
                not missing <= promotions <= int(sender == "A" and mode != "settled")):
            raise ValueError("inconsistent directional sweep totals")
        if mode == "immediate" and early != len(DELAYS):
            raise ValueError("unexpected immediate reply timing")
        if fixed_us is not None:
            if tied or late or (fixed_us == 0 and missing):
                raise ValueError("unexpected fixed-delay result")
        elif mode != "immediate" and not (early and late):
            raise ValueError("unexpected deadline control")
        counts.update(dict(zip(FIELDS, values)))
    read("PASS  echo deadline sweep in both directions")
    if next(rows, None) is not None:
        raise ValueError("extra sweep rows")

    if promotion is not None:
        seq, delay, hits, due, router, removed, added, unknown, missing = promotion
        if not 6 <= seq < 6 + len(DELAYS):
            raise ValueError("invalid promotion sequence")
        expected = 0 if mode == "immediate" else DELAYS[seq-6]
        incomplete = fixed_us == 6000 and removed == added == -1
        if (not counts["promotions"] or delay != (expected if fixed_us is None else fixed_us) or
                not delay <= due <= 1500000 or router > 1500000 or
                not (incomplete or router <= removed == added <= 1500000) or
                (child and due - delay > router) or (not child and due - delay < router) or
                missing != counts["missing"] or (missing and delay != absent)):
            raise ValueError("inconsistent promotion observation")
        # These are measured relationships in this two-node regression.
        # The hook records scheduled delivery of the first matching frame.
        # It cannot identify that frame as an echo or prove why it was lost.
        if missing:
            if not child or incomplete or hits != 1 or unknown != 1 or due <= removed:
                raise ValueError("unexpected timing for absent callback")
        elif not child:
            if fixed_us is None or incomplete or hits != 1 or unknown or due - delay < removed:
                raise ValueError("unexpected post-promotion transmission")
            counts["router_transmissions"] += 1
        elif hits != 2 or unknown or due >= (router if incomplete else removed):
            raise ValueError("unexpected timing for delivered callback")
        counts["observed_promotions"] += 1
    return counts, promotion


def review(directory, seeds, *, prefix="", require_promotion=False):
    if isinstance(seeds, int):
        seeds = range(1, seeds + 1)
    if not seeds or min(seeds) < 1 or len(set(seeds)) != len(seeds):
        raise ValueError("expected distinct positive seeds")
    totals = {mode: Counter() for mode in MODES}
    for seed in seeds:
        for mode in MODES:
            path = Path(directory) / f"{prefix}{mode}-{seed}.log"
            lines = path.read_text().splitlines()
            try:
                counts, promotion = parse(lines, mode)
            except ValueError as error:
                raise ValueError(f"{path}: {error}") from error
            if mode == "immediate":
                baseline, promoted = lines[:6], counts["promotions"]
                immediate_seq = promotion[0] if promotion else None
            elif lines[:6] != baseline or (mode == "deadline" and counts["promotions"] != promoted):
                raise ValueError(f"{path}: unmatched warmup or promotion controls")
            totals[mode].update(counts)
            if promotion:
                seq, _, _, due, _, removed, _, _, missing = promotion
                if mode == "deadline" and (immediate_seq is None or seq != immediate_seq + missing):
                    raise ValueError(f"{path}: unmatched promotion sequences")
                label = "absent" if missing else "present"
                total = totals[mode]
                total[f"{label}_transitions"] += 1
                for op in (min, max):
                    key = f"{label}_due_minus_removed_us_{op.__name__}"
                    total[key] = op(total.get(key, due - removed), due - removed)
    observed = sum(c["observed_promotions"] for c in totals.values())
    expected = sum(c["promotions"] for c in totals.values())
    if (require_promotion or observed) and observed != expected:
        raise ValueError("incomplete promotion observations")
    return totals


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--seeds", type=int, default=100)
    group.add_argument("--seed-list", type=int, nargs="+")
    parser.add_argument("--prefix", default="")
    parser.add_argument("--require-promotion", action="store_true")
    args = parser.parse_args()
    try:
        result = review(args.directory, args.seed_list or args.seeds, prefix=args.prefix,
                        require_promotion=args.require_promotion)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    for mode, counts in result.items():
        print(mode, *(f"{name}={n}" for name, n in counts.items()))
    print("PASS  matched Nexus echo promotion controls")
