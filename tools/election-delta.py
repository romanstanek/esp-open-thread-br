#!/usr/bin/env python3
"""Compare two ordered election counter snapshots from main/forward.c offline."""
import argparse
from pathlib import Path
import re
import sys

COUNTERS = (
    "promotions",
    "enqueued",
    "reinjected",
    "expired",
    "cancelled",
    "full",
    "no_memory",
)
FIELDS = (*COUNTERS, "max_wait_ms")
UINT32_MAX = (1 << 32) - 1

LINE_RE = re.compile(
    r"^election " + " ".join(rf"{name}=(0|[1-9][0-9]*)" for name in FIELDS) + r"$"
)
CANDIDATE_RE = re.compile(
    r"^(?:election(?:\s|[=:]|$))|"
    r"election\s+(?:promotions|enqueued|reinjected|expired|cancelled|full|no_memory|max_wait_ms)="
)


def parse_snapshots(lines, *, count=2):
    """Extract the requested number of election snapshots from a raw log without echoing noise."""
    snapshots = []
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or not CANDIDATE_RE.search(line):
            continue
        match = LINE_RE.fullmatch(line)
        if not match:
            raise ValueError(f"Malformed election snapshot at line {number}")
        snapshot = {}
        for name, token in zip(FIELDS, match.groups()):
            value = int(token)
            if value > UINT32_MAX:
                raise ValueError(f"Out-of-range uint32 value for {name} at line {number}")
            snapshot[name] = value
        snapshots.append(snapshot)
    if len(snapshots) != count:
        raise ValueError(f"Expected exactly {count} election snapshots, found {len(snapshots)}")
    return tuple(snapshots)


def _validate_snapshot(snapshot, label):
    if not isinstance(snapshot, dict) or set(snapshot.keys()) != set(FIELDS):
        raise ValueError(f"{label} snapshot must contain exact fields: {', '.join(FIELDS)}")
    for name in FIELDS:
        value = snapshot[name]
        if type(value) is not int or not 0 <= value <= UINT32_MAX:
            raise ValueError(f"{label} field {name} must be an integer in 0..{UINT32_MAX}")


def compare(before, after):
    """Validate monotonicity and compute cumulative deltas plus lifetime max_wait_ms state."""
    _validate_snapshot(before, "first")
    _validate_snapshot(after, "second")

    decreased = [name for name in FIELDS if after[name] < before[name]]
    if decreased:
        detail = ", ".join(f"{name} ({before[name]} -> {after[name]})" for name in decreased)
        raise ValueError(
            "Non-monotonic election snapshot (reboot, reversed order, or different board): " + detail
        )

    deltas = {name: after[name] - before[name] for name in COUNTERS}
    refused = deltas["full"] + deltas["no_memory"]
    outcomes = deltas["reinjected"] + deltas["expired"] + deltas["cancelled"]
    balance = deltas["enqueued"] - outcomes
    before_pending = before["enqueued"] - (before["reinjected"] + before["expired"] + before["cancelled"])
    after_pending = after["enqueued"] - (after["reinjected"] + after["expired"] + after["cancelled"])

    mw_before, mw_after = before["max_wait_ms"], after["max_wait_ms"]
    if mw_after > mw_before:
        mw_state = (
            "new_lifetime_max"
            if deltas["reinjected"] > 0
            else "increased_without_reinjected_delta"
        )
    elif deltas["reinjected"] > 0:
        mw_state = "unchanged_with_reinjections"
    else:
        mw_state = "unchanged_no_reinjections"

    return {
        "before": dict(before),
        "after": dict(after),
        "deltas": deltas,
        "refused": refused,
        "outcomes": outcomes,
        "balance": balance,
        "before_pending": before_pending,
        "after_pending": after_pending,
        "max_wait_ms": {"before": mw_before, "after": mw_after, "state": mw_state},
    }


def format_report(result):
    """Render an offline counter comparison without inferring forwarding or delivery."""
    before = result["before"]
    after = result["after"]
    deltas = result["deltas"]
    outcomes = result["outcomes"]
    enqueued = deltas["enqueued"]
    balance = result["balance"]

    lines = ["Counter deltas (snapshot 1 -> snapshot 2, single boot):"]
    for name in COUNTERS:
        lines.append(f"  {name + ':':11s} +{deltas[name]} ({before[name]} -> {after[name]})")

    if balance == 0 and result["before_pending"] == 0 and result["after_pending"] == 0:
        accounting = f"balanced with enqueued +{enqueued}"
    elif balance == 0:
        accounting = (
            f"matches enqueued +{enqueued}; snapshot enqueued-minus-outcomes "
            f"{result['before_pending']:+d} -> {result['after_pending']:+d}, "
            "counters are sampled separately"
        )
    elif balance > 0:
        accounting = (
            f"enqueued +{enqueued} exceeds outcomes by {balance}; "
            "packets may still be queued or counters were sampled separately"
        )
    else:
        accounting = (
            f"exceeds enqueued +{enqueued} by {-balance}; "
            "packets queued before snapshot 1 may have drained or counters were sampled separately"
        )

    mw = result["max_wait_ms"]
    mw_notes = {
        "new_lifetime_max": f"new lifetime max; interval peak {mw['after']} ms",
        "increased_without_reinjected_delta": (
            "increased while reinjected delta is +0; counters are sampled separately"
        ),
        "unchanged_with_reinjections": f"unchanged; interval peak unknown, <= {mw['after']} ms",
        "unchanged_no_reinjections": "unchanged; no reinjections observed",
    }

    lines.extend([
        "Summary:",
        f"  pre-enqueue refusals (full + no_memory): +{result['refused']}",
        f"  queue outcomes (reinjected + expired + cancelled): +{outcomes} ({accounting})",
        f"  max_wait_ms (lifetime max since boot, not a delta): "
        f"{mw['before']} -> {mw['after']} ms ({mw_notes[mw['state']]})",
        "Notes:",
        "  - reinjected counts packets returned to lwIP for fresh checks, "
        "not confirmed forwarding or end-to-end delivery.",
        "  - max_wait_ms tracks reinjected queue residence time since boot only; "
        "it excludes address resolution and radio delivery.",
        "  - Correlate with gateway logs, query restarts and end-to-end RTTs; "
        "missing sequences before ingress cannot be attributed to this queue.",
    ])
    return "\n".join(lines)


def compare_file(path):
    with Path(path).open(errors="replace") as handle:
        before, after = parse_snapshots(handle)
    return compare(before, after)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "log",
        type=Path,
        help="raw text file containing exactly two election lines from lab stats",
    )
    args = parser.parse_args(argv)
    try:
        result = compare_file(args.log)
    except (OSError, ValueError) as error:
        print(f"Invalid election log: {error}", file=sys.stderr)
        return 2
    print(format_report(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
