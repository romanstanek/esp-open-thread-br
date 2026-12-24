"""Compare sampled router-table transitions with multicast standby promotion."""
import re
from statistics import median


def link_summary(rows):
    fields = ("leader_zero", "parent_zero", "last_zero", "leader_lost", "parent_lost", "removed", "after_zero")
    return " ".join(f"{key}={median(row[key] for row in rows)}" for key in fields)


def deadline_summary(rows, age):
    automatic = sum(row["automatic"] for row in rows)
    deadline = 300000 - age
    # Attribute each expired reservation to its first missed milestone.
    primary = sum(row["primary"] >= deadline for row in rows)
    listener = sum(row["primary"] < deadline <= row["registration"] for row in rows)
    worker = sum(not row["automatic"] and row["registration"] < deadline for row in rows)
    if automatic + primary + listener + worker != len(rows):
        raise SystemExit("Inconsistent deadline accounting")
    return f"late_primary={primary} late_listener={listener} late_join={worker}"


def read_links(lines, primary, observed):
    """Replay the linked observations in the pinned two-neighbor cut scenario."""
    rows = [line for line in lines if line.startswith(("zero_quality ", "links "))]
    if len(rows) != 2:
        raise SystemExit("Missing or duplicate router observations")
    quality = re.fullmatch(r"zero_quality leader_ms=([0-9]+) parent_ms=([0-9]+)", rows[0])
    links = re.fullmatch(r"links leader_ms=([0-9]+) parent_ms=([0-9]+) removed_ms=([0-9]+)", rows[1])
    if not quality or not links:
        raise SystemExit("Invalid router observations")
    leader_zero, parent_zero = map(int, quality.groups())
    leader_lost, parent_lost, removed = map(int, links.groups())
    # Zero denotes an unobserved change. The two links can disappear in
    # either order, even after a long period with zero outgoing quality.
    if (any(ms % 100 for ms in (leader_zero, parent_zero, leader_lost, parent_lost, removed)) or
            not 0 < leader_zero <= leader_lost <= removed == primary <= observed or
            not 0 < parent_zero <= parent_lost <= observed):
        raise SystemExit("Unexpected router transition timing")
    return dict(leader_zero=leader_zero, parent_zero=parent_zero, leader_lost=leader_lost,
                parent_lost=parent_lost, removed=removed, last_zero=max(leader_zero, parent_zero),
                after_zero=removed-max(leader_zero, parent_zero))
