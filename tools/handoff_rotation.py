"""Plan or replay a complete four-board rotation offline. Never controls a board.

Use 'plan' for both peer assignments. For 'review', supply the runner
transcript and the common filename stem preceding -mp.log, -pw.log, etc.
Peer labels are claims by the runner unless corroborated by a peer map.
"""
import argparse
import ast
import json
from ipaddress import IPv6Network
from pathlib import Path

from handoff_matrix import matrix, _peer_roles
from handoff_guard import _polls, secondary_guard
from handoff_peers import BOARDS, admit_capable, path_capable, return_capable
from handoff_wire import check_path_traces, parse_admissions
from handoff_preflight import scan
from planned_handoff import analyze

CHAIN = "mpwsmwpswmspm"
MODES = {"immediate": 24, "staged": 36}


def schedule(alternate):
    return [(a, b, [c for c in "swmp" if c not in (a, b)][int(alternate)])
            for a, b in zip(CHAIN, CHAIN[1:])]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def restored(lines):
    require(len(lines) == 26 and lines[-1] == "restored True", "incomplete runner transcript")
    try:
        require(len(lines[-2]) < 256, "oversized restoration record")
        rows = ast.literal_eval(lines[-2])
        require(isinstance(rows, list) and len(rows) == 4 and
                all(type(row) is tuple and len(row) == 3 for row in rows) and
                {board for board, _, _ in rows} == set("swmp") and
                sum(role == "leader" for _, role, _ in rows) <= 1 and
                all(role in ("router", "leader") and enabled is (board in "mp")
                    for board, role, enabled in rows), "unexpected final topology")
    except (ValueError, TypeError, SyntaxError, RecursionError):
        raise ValueError("invalid restoration record") from None
    return {board: role for board, role, _ in rows}


def poll_samples(lines):
    return [(float(t), gateway, int(req), int(rep), int(denied))
            for t, gateway, req, rep, denied in
            (line.split() for line in lines if len(line.split()) == 5)]


def check_timing(lines, trial, stream, mode):
    # The event marker precedes its poll, which can run late while the
    # runner is waiting for console replies. Do not interpolate counters.
    staged = mode == "staged"
    events = [(i, row.split()[1]) for i, row in enumerate(lines) if len(row.split()) == 3]
    require(events == ([(8, "steer"), (23, "withdraw")] if staged else [(8, "withdraw")]),
            "event at wrong poll")
    require(trial["sent"] == stream.sent == MODES[mode], "wrong trial length")
    marker = trial["steer_s"] if staged else trial["withdraw_s"]
    require(8 <= marker < 9, "first event outside eight-second poll")
    samples = poll_samples(lines)
    _polls(samples[:8], samples[-1][1], initial=True)
    for i, (stamp, *_) in enumerate(samples):
        # Permit the observed backlog at steer and during the staged guard.
        deadline = 26 if staged and 22 <= i <= 25 else i + (2 if i == 8 else 1)
        require(i <= stamp < deadline, "poll outside rotation schedule")
    require(trial["survivor_total"]["denied"] == 0, "survivor registered denials")
    before = trial["survivor_to_last_prewithdraw_poll"]
    require(all(trial["survivor_total"][key] > before[key] for key in ("requests", "replies")),
            "missing survivor counter growth after pre-withdrawal poll")
    require(0 in stream.sends_us, "missing initial reply for cadence check")
    # The runner starts its clock before spawning ping. This lower
    # bound can disprove a guard, but cannot prove actual alignment.
    # Match the live guard's 5 ms clock tolerance. Sequence 8 cannot
    # replace one of the first eight probes even if it arrived earlier.
    def earliest_reply(i):
        return stream.sends_us[i] - stream.sends_us[0] + round(stream.rtts_ms[i] * 1000)

    deadline = round(marker * 1_000_000) + 5_000
    require(earliest_reply(0) <= deadline, "initial reply too late for first event")
    require(sum(i in stream.sends_us and earliest_reply(i) <= deadline for i in range(8)) >= 7,
            "too few initial replies by first event")
    if staged:
        require(22 <= trial["withdraw_s"] < 25 and trial["prewithdraw_paired_tail"] >= 3 and
                all(stream.rtts_ms.get(i, 1000) < 1000 for i in range(18, 22)),
                "staged withdrawal lacks timely guard evidence")
        for i in range(18, 22):
            require(earliest_reply(i) < round(trial["withdraw_s"] * 1_000_000),
                    "guard reply too late for withdrawal")
    for seq, send in stream.sends_us.items():
        require(abs(send - stream.sends_us[0] - seq * 1_000_000) <= 500_000,
                "observed sends inconsistent with one-second cadence")


RESTORE_FILES = {"s": "restored.large", "w": "restored-w.large"}


def restored_probe(row, peer, stream, source, target, *, overlap=False):
    """Check an isolated three-echo window. Return only public labels and counts."""
    require(type(row) is list and len(row) == 6, "invalid restoration record")
    label, network, first, before, last, after = row
    require(label == peer and first in ("m", "p") and first == last, "unstable restored route")
    require(isinstance(network, str) and network == str(IPv6Network((source, 64), strict=False))
            and stream.pair == (source, target), "wrong restored endpoints")
    for sample in (before, after):
        require(type(sample) is list and len(sample) == 2 and
                all(type(v) is list and len(v) == 3 and
                    all(type(n) is int and 0 <= n < 2**32 for n in v) for v in sample),
                "invalid restoration counters")
    replies = {}
    for k, old, new in zip("mp", before, after):
        requests, replies[k], denied = (b - a for a, b in zip(old, new))
        require(requests == (3 if k == first else 0) and replies[k] >= 0 and denied == 0,
                "unexpected restored transit")
    require(sum(replies.values()) == 3, "missing or extra restored replies")
    require(max(stream.rtts_ms.values()) < 1000, "late overlap reply" if overlap else "late restored reply")
    for seq, send in stream.sends_us.items():
        require(abs(send - stream.sends_us[0] - seq * 1_000_000) <= 500_000,
                "invalid restoration cadence")
    return dict(gateway=first, replies=replies, max_ms=max(stream.rtts_ms.values()))


def post_stop_probe(record, peer, survivor, target, primary, stream, final_poll):
    """Check the second peer's isolated MTU train before the next gateway starts."""
    require(type(record) is list and len(record) == 5, "invalid post-stop record")
    label, first, before, last, after = record
    require(label == peer and first == last == survivor, "unexpected post-stop route")
    require(stream.pair == (primary.pair[0], target) and target != primary.pair[1],
            "wrong post-stop endpoints")
    for sample in (before, after):
        require(type(sample) is list and len(sample) == 3 and
                all(type(n) is int and 0 <= n < 2**32 for n in sample), "invalid post-stop counters")
    require(before[0] >= final_poll[0] and before[1] >= final_poll[1] and before[2] == final_poll[2],
            "reset or denial before post-stop probes")
    require([b - a for a, b in zip(before, after)] == [3, 3, 0], "unexpected post-stop transit")
    for seq, send in stream.sends_us.items():
        require(abs(send - stream.sends_us[0] - seq * 1_000_000) <= 500_000 and stream.rtts_ms[seq] < 1000,
                "late or mistimed post-stop probe")
    require(all(primary.rtts_ms.get(i, 1000) < 1000 for i in (primary.sent - 2, primary.sent - 1)),
            "missing or late primary recovery replies")
    gap = (stream.earliest_us - primary.stamps_us[-1]) % 86_400_000_000
    require(0 < gap <= 10_000_000, "overlapping or stale post-stop probes")
    return gap + stream.stamps_us[-1] - stream.earliest_us


def review(summary, stem, mode, *, alternate=False, peer_map=None, transit=False, builds=None, btmf=False):
    require(not btmf or builds is not None, "--btmf requires --build-root")
    require(not alternate or peer_map is not None, "alternate rotation needs --peer-map")
    lines = summary.read_text().splitlines()
    radio = len(lines) == 27 and lines[-3] == "transit sw radio swmp"
    if not radio:
        require(not any((stem.parent / side / f"{label}.health").exists()
                        for side in ("before", "after") for label in "swmp"),
                "missing runner health marker")
    if radio or (len(lines) == 27 and lines[-3] == "transit sw"):
        transit = True
        lines.pop(-3)
    restored_roles = restored(lines)
    triples = schedule(alternate)
    # These are the runner's local stop acknowledgements. Only the separate
    # Ethernet capture can establish that an RA reached the wire.
    receipts = stem.parent / "withdrawals.txt"
    local_withdrawals = None
    if radio or receipts.exists() or receipts.is_symlink():
        expected = "".join(f"{a} ['withdrawal_ra=sent cleanup=ok']\n" for a, _, _ in triples).encode("ascii")
        require(not receipts.is_symlink() and receipts.is_file() and receipts.stat().st_size == len(expected)
                and receipts.read_bytes() == expected, "missing or invalid local withdrawal receipts")
        local_withdrawals = len(triples)
    files = [stem.parent / f"{stem.name}-{a}{b}.log" for a, b, _ in triples]
    report = matrix(files, preflight=True, peer_map=peer_map)[mode]
    require(not report["missing"], "expected all twelve directions in the selected mode")
    last = None
    duration = 0
    day = 86_400_000_000
    windows = []
    dual = mode == "staged" and radio
    capable = ({k for k, board in BOARDS.items() if admit_capable(builds, board, btmf)}
               if builds is not None else None)
    admission_trials = 0
    full_path = path_capable(builds, btmf) if builds is not None else None
    returning = {k for k, board in BOARDS.items() if full_path and return_capable(builds, board, btmf)}
    path_trials = 0
    return_trials = 0
    if dual:
        require(peer_map is not None, "second peer evidence needs --peer-map")
        targets = {role: ip for ip, role in _peer_roles(peer_map).items()}
    counts = {key: dict(trials=0, sent=0, received=0, late=0) for key in "swmp"}
    for i, ((a, b, peer), log) in enumerate(zip(triples, files)):
        require(lines[2*i] == f"{a}->{b} peer {peer} arming", "wrong gateway order or peer")
        if peer_map is not None:
            require(f"{a}->{b}@{peer}" in report["peer_coverage"]["observed"],
                    "peer label differs from observed target")
        ping = log.with_suffix(".ping").read_text()
        polls = log.read_text().splitlines()
        trial = analyze(polls, ping)
        require(trial["direction"] == f"{a}->{b}", "log direction differs from runner")
        require(lines[2*i+1] == f"{a}{b} final {b} {[ping.splitlines()[-2]]!r}",
                "runner and ping results differ")
        full = scan(log.with_suffix(".large").read_text(), 1232, preflight=True)
        small = scan(ping, 8)
        check_timing(polls, trial, small, mode)
        trace = log.with_suffix(".admit")
        require(not trace.is_symlink(), "linked admission evidence")
        if capable is not None:
            require(trace.exists() == (b in capable), "survivor admission evidence disagrees with build")
        if trace.exists():
            require(radio and trace.is_file() and trace.stat().st_nlink == 1, "invalid admission evidence")
            parse_admissions(trace.read_bytes().decode("ascii"), small.sent, dual)
            admission_trials += 1
        records = [log.with_suffix(ext) for ext in (".peer", ".second", ".drop")]
        traced = any(path.exists() or path.is_symlink() for path in records)
        require(full_path is None or traced == full_path, "path evidence disagrees with fleet")
        active = log.with_suffix(".return")
        require(not active.is_symlink(), "linked return evidence")
        has_return = active.exists()
        require(not has_return or traced, "return evidence requires full path traces")
        if builds is not None:
            require(has_return == (b in returning), "survivor return evidence disagrees with build")
        if traced:
            check_path_traces(log, small.sent, dual)
            path_trials += 1
            return_trials += int(has_return)
        if dual:
            other = next(k for k in targets if k not in (a, b, peer))
            secondary = log.with_suffix(".other")
            require(secondary.is_file() and not secondary.is_symlink(), "missing second peer probes")
            samples = poll_samples(polls[:23])
            secondary_guard(samples, b, secondary.read_text(), (small.pair[0], targets[other]), small.sends_us)
        # Wall times contain no date. Only accept an ordered rotation
        # spanning less than a day, allowing a single midnight rollover.
        if last is not None:
            gap = (full.earliest_us - last) % day
            require(gap > 0, "overlapping trials")
            duration += gap
        duration += (small.stamps_us[-1] - full.earliest_us) % day
        last = small.stamps_us[-1]
        if dual:
            after, record = log.with_suffix(".after"), log.with_suffix(".after.json")
            require(all(p.is_file() and not p.is_symlink() for p in (after, record)), "missing post-stop evidence")
            stream = scan(after.read_text(), 1232, preflight=True)
            final_poll = tuple(map(int, polls[-1].split()[2:]))
            duration += post_stop_probe(json.loads(record.read_text()), other, b, targets[other],
                                        small, stream, final_poll)
            last = stream.stamps_us[-1]
        require(duration < day, "inconsistent capture order")
        windows.append(dict(direction=trial["direction"], peer=peer, received=trial["received"],
                            **trial["survivor_windows"]))
        row = counts[peer]
        row["trials"] += 1
        row["sent"] += trial["sent"]
        row["received"] += trial["received"]
        row["late"] += trial["late_1hz"]
    evidence = {}
    if transit:
        require(peer_map is not None, "restored transit needs --peer-map")
        targets = {role: ip for ip, role in _peer_roles(peer_map).items()}
        records = (stem.parent / "restored.jsonl").read_text().splitlines()
        require(len(records) == 2, "incomplete restoration evidence")
        # The final trial may have lost its last replies.
        tail = 0 if dual else max(0, small.sends_us[0] + (small.sent - 1) * 1_000_000 - 500_000 - last)
        previous = None
        for (peer, filename), record in zip(RESTORE_FILES.items(), records):
            stream = scan((stem.parent / filename).read_text(), 1232, preflight=True)
            row = json.loads(record)
            evidence[peer] = restored_probe(row, peer, stream, small.pair[0], targets[peer])
            require(previous is None or row[3] == previous, "discontinuous restoration counters")
            previous = row[5]
            gap = (stream.earliest_us - last) % day
            duration += gap + stream.stamps_us[-1] - stream.earliest_us
            require(gap > tail and duration < day, "overlapping or stale restoration")
            last, tail = stream.stamps_us[-1], 0
    health = None
    require(builds is None or radio, "image check requires health captures")
    if radio:
        from handoff_health import radio_health, read_sample
        after = stem.parent / "after"
        health = radio_health([stem.parent / "before", after],
                              span_s=duration / 1e6, builds=builds, btmf=btmf)
        # The collector checks each closing status against the same restored
        # snapshot it prints in the runner summary. Preserve that binding.
        seen = set()
        require(all(read_sample(after, label, seen).sample["role"] == restored_roles[label]
                    for label in BOARDS), "restored roles disagree with closing health")
    return dict(mode=mode, radio_health=health, restored_transit=evidence, local_withdrawals=local_withdrawals,
                admission_trials=admission_trials, path_trials=path_trials, return_trials=return_trials,
                secondary_replies=4 * len(triples) if dual else 0,
                post_stop_replies=3 * len(triples) if dual else 0,
                peer_evidence="mapped" if peer_map else "runner_labels",
                by_peer=counts, observed_span_s=duration / 1_000_000,
                runner_reported_restored=True, survivor_windows=windows, totals=report["totals"])


def review_campaign(directory, builds, *, btmf=False, report_sha256=None):
    """Reconstruct all 48 trials from raw files, ignoring any saved matrix."""
    from handoff_health import radio_health
    from handoff_peers import qualified_candidate, stable_peers
    from handoff_preflight import endpoints

    require(btmf or report_sha256 is None, "qualification digest requires --btmf")
    candidate = qualified_candidate(builds, report_sha256) if report_sha256 is not None else None
    paths, health, restorations = [], [], {}
    secondary_replies = 0
    admission_trials = 0
    path_trials = 0
    return_trials = 0
    post_stop_replies = 0
    source, mapping = None, None
    for mode in MODES:
        for alternate in (False, True):
            session = directory / (mode + ("-alternate" if alternate else "-first"))
            peer_map = session / "peers.json"
            roles = _peer_roles(peer_map)
            expected = {label: str(addr) for addr, label in roles.items()}
            prefix = IPv6Network(expected["m"] + "/64", strict=False)
            before, after = session / "before", session / "after"
            require(stable_peers(before, after, str(prefix), builds, btmf=btmf) == expected,
                    "peer evidence disagrees with map")
            mapping = mapping or peer_map
            require(_peer_roles(mapping) == roles, "peers changed between passes")
            result = review(session / "runner.txt", session / "session", mode,
                            alternate=alternate, peer_map=peer_map, transit=True, builds=builds, btmf=btmf)
            admission_trials += result["admission_trials"]
            path_trials += result["path_trials"]
            return_trials += result["return_trials"]
            require(result["radio_health"], "campaign requires handoff health records")
            wired, _ = endpoints((session / RESTORE_FILES["s"]).read_text())
            require(source is None or wired == source, "wired source changed between passes")
            source = wired
            restorations[session.name] = result["restored_transit"]
            secondary_replies += result["secondary_replies"]
            post_stop_replies += result["post_stop_replies"]
            health.extend((before, after))
            paths.extend(session / f"session-{a}{b}.log" for a, b, _ in schedule(alternate))
    report = matrix(paths, preflight=True, peer_map=mapping)
    for mode in MODES:
        require(not report[mode]["peer_coverage"]["missing"], "incomplete peer coverage")
    if candidate:
        report["candidate"] = candidate
    report["radio_health"] = radio_health(health, builds=builds, btmf=btmf)
    report["restored_transit"] = restorations
    report["secondary_replies"] = secondary_replies
    report["admission_trials"] = admission_trials
    report["path_trials"] = path_trials
    report["return_trials"] = return_trials
    report["post_stop_replies"] = post_stop_replies
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("plan")
    campaign = commands.add_parser("campaign", help="replay four passes against local firmware builds")
    campaign.add_argument("directory", type=Path)
    campaign.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    campaign.add_argument("--btmf", action="store_true")
    campaign.add_argument("--report-sha256", help="independent qualification report digest for --btmf")
    check = commands.add_parser("review")
    check.add_argument("mode", choices=MODES)
    check.add_argument("summary", type=Path)
    check.add_argument("stem", type=Path)
    check.add_argument("--alternate", action="store_true")
    check.add_argument("--transit", action="store_true", help="require both restored peer captures and counters")
    check.add_argument("--peer-map", type=Path)
    check.add_argument("--build-root", type=Path, help="bind health records to the four local ELFs")
    check.add_argument("--btmf", action="store_true", help="use Backbone TMF builds with --build-root")
    args = parser.parse_args()
    if args.command == "plan":
        print("from to first_peer alternate_peer")
        for (a, b, first), (_, _, second) in zip(schedule(False), schedule(True)):
            print(a, b, first, second)
        return
    try:
        if args.command == "campaign":
            result = review_campaign(args.directory, args.build_root, btmf=args.btmf, report_sha256=args.report_sha256)
        else:
            result = review(args.summary, args.stem, args.mode, alternate=args.alternate,
                            peer_map=args.peer_map, transit=args.transit, builds=args.build_root, btmf=args.btmf)
    except (ValueError, OSError, RecursionError) as error:
        parser.error(str(error) if isinstance(error, ValueError) and not isinstance(error, UnicodeError)
                     else "unreadable rotation files")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
