"""Replay radio health at the boundaries of planned four-board rotations."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re

from endurance import ECHO, ECHO_TIMES, HISTORY, SECTIONS, echo_marker, snapshots, summarize
from fleet_endurance import PROFILES, build_directory
from handoff_peers import BOARDS, bracket_id
from qualify_fleet import regular


def require(test, message):
    if not test:
        raise ValueError(message)


@dataclass(frozen=True)
class Reading:
    start: int
    end: int
    uptime: int
    block: list
    elf: str
    identity: tuple
    sample: dict


def read_sample(directory, label, seen):
    directory = Path(directory).resolve()
    path = regular(directory, label + ".health")
    info = path.stat()
    key = info.st_dev, info.st_ino
    require(key not in seen, "reused health capture")
    seen.add(key)
    lines = path.read_text().splitlines()
    require(len(lines) == len(SECTIONS) + 2, "missing handoff health fields")
    timing = re.fullmatch(r"monotonic_ns=(\d{1,20}) (\d{1,20})", lines[0])
    require(timing and tuple(line.partition(" ")[0] for line in lines[2:]) == SECTIONS,
            "incomplete handoff health sample")
    start, end = map(int, timing.groups())
    require(start <= end, "reversed health read")
    # The two status replies on either side of this read were also used
    # to verify the peer addresses and the installed firmware.
    peer = regular(directory, label + ".log").read_text().splitlines()
    digests = [line for line in peer if line.startswith("app_elf_sha256=")]
    hosts = [line for line in peer if line.startswith("host=")]
    routers = [line for line in peer if line.startswith("thread_router ")]
    require(len(digests) == len(hosts) == len(routers) == 2 and digests[0] == digests[1] == lines[1]
            and hosts[0] == hosts[1] and routers[0] == routers[1],
            "inconsistent status around health read")
    block = [*lines[1:], digests[1]]
    elf = digests[0].partition("=")[2]
    sample, = snapshots(block, expected_elf=elf)
    require(sample["tagged"] and sample["task_profile"] == PROFILES[BOARDS[label]]
            and sample.get("role") in ("leader", "router") and f' role={sample["role"]} ' in hosts[0],
            "health does not match handoff board")
    boot = bracket_id(peer, BOARDS[label] == "p4")
    return Reading(start, end, sample["t"], block, elf, (hosts[0], routers[0], boot), sample)


def echo_coverage(rows, board, builds, btmf):
    present = "echo_history" in rows[0].sample
    timed = "echo_times" in rows[0].sample
    if builds is not None:
        build = Path(builds).resolve() / build_directory(board, btmf)
        image = regular(build, "open_br_ping.elf").read_bytes()
        require(sha256(image).hexdigest() == rows[0].elf, f"{board}: handoff health image mismatch")
        for keys, expected in ((HISTORY, present), (ECHO_TIMES, timed)):
            for key in keys:
                require(echo_marker(image, key) == expected, f"{board}: echo history disagrees with image")
    # The rotation sends 8 and 1232 payload bytes. Other 32-byte traffic
    # can advance either ring, but cannot alter retained entries.
    if present:
        for left, right in zip(rows, rows[1:]):
            for counter, field, tick in zip(ECHO, HISTORY, ECHO_TIMES):
                delta = right.sample["echo"][counter] - left.sample["echo"][counter]
                require(delta >= 0, f"{board}: echo counter decreased")
                old = left.sample["echo_history"][field]
                new = right.sample["echo_history"][field]
                kept = len(new) - delta
                require(kept <= 0 or old[-kept:] == new[:kept], f"{board}: echo history changed")
                if timed and kept > 0:
                    require(left.sample["echo_times"][tick][-kept:] == right.sample["echo_times"][tick][:kept],
                            f"{board}: echo timestamps changed")
    return len(rows) if present else 0


def radio_health(directories, *, span_s=None, builds=None, btmf=False):
    """Read the ordered before/after pairs, optionally ending with a new baseline."""
    require(directories, "missing health evidence")
    seen, report = set(), {}
    # The console owner polls the four boards serially. No pass or
    # inter-pass gap can begin until the last board has finished.
    stages = []
    end = 0
    for directory in directories:
        stage = {}
        for label in BOARDS:
            reading = read_sample(directory, label, seen)
            require(end <= reading.start, "overlapping board health reads")
            end = reading.end
            stage[label] = reading
        require(len({row.elf for row in stage.values()}) == len(BOARDS), "duplicate board firmware")
        stages.append(stage)
    if span_s is not None:
        latest = max(row.end for row in stages[0].values())
        earliest = min(row.start for row in stages[-1].values())
        require((earliest - latest) / 1e9 >= span_s, "health reads do not bracket traffic")

    for label, board in BOARDS.items():
        rows = [stage[label] for stage in stages]
        for left, right in zip(rows, rows[1:]):
            elapsed = (right.uptime - left.uptime) * 1_000_000_000
            # Uptime truncates to seconds. Each reading could have been
            # taken anywhere within its bounded exchange.
            require(right.start - left.end - 1_000_000_000 < elapsed
                    < right.end - left.start + 1_000_000_000, f"{board}: handoff clock mismatch")
            require(left.identity == right.identity, f"{board}: handoff identity changed")
        lines = [line for row in rows for line in row.block]
        result = summarize(lines, 1, 86400, expected_elf=rows[0].elf, require_stable_topology=True)
        issues = set(result["issues"])
        if len(rows) == 1:
            issues.discard("insufficient_span")
        # IP delivery can suffer during intentional withdrawal. Preserve
        # the errors alongside the independent ping and routing results.
        issues.discard("ip_errors_increased")
        require(not issues, f"{board}: invalid handoff health: {', '.join(sorted(issues))}")
        delta = result["segments"][0]["counter_delta"]
        report[board] = dict(samples=len(rows), uptime_span_s=rows[-1].uptime - rows[0].uptime,
                             boot_id_checked=rows[0].identity[-1] is not None,
                             echo_image_checked=builds is not None,
                             echo_history_samples=echo_coverage(rows, board, builds, btmf),
                             rcp_intervals_observed=result["rcp_intervals_observed"],
                             usb_intervals_observed=result["usb_intervals_observed"],
                             ip_errors={k: delta[k] for k in ("ip_tx_err", "ip_rx_err")} if delta else None)
    return report
