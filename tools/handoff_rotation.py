"""Plan or replay a complete four-board rotation offline. Never controls a board.

Use 'plan' for both peer assignments. For 'review', supply the runner
transcript and the common filename stem preceding -mp.log, -pw.log, etc.
Peer labels are claims by the runner unless corroborated by a peer map.
"""
import argparse
import ast
import json
from pathlib import Path

from handoff_matrix import matrix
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
    clocks = [float(row.split()[0]) for row in lines if len(row.split()) == 5]
    for i, stamp in enumerate(clocks):
        # Permit the observed backlog at steer and during the staged guard.
        deadline = 26 if staged and 22 <= i <= 25 else i + (2 if i == 8 else 1)
        require(i <= stamp < deadline, "poll outside rotation schedule")
    require(trial["survivor_total"]["denied"] == 0, "survivor registered denials")
    before = trial["survivor_to_last_prewithdraw_poll"]
    require(all(trial["survivor_total"][key] > before[key] for key in ("requests", "replies")),
            "missing survivor counter growth after pre-withdrawal poll")
    require(0 in stream.sends_us, "missing initial reply for cadence check")
    if staged:
        require(22 <= trial["withdraw_s"] < 25 and trial["prewithdraw_paired_tail"] >= 3 and
                all(stream.rtts_ms.get(i, 1000) < 1000 for i in range(18, 22)),
                "staged withdrawal lacks timely guard evidence")
        # The runner starts its clock before spawning ping. This lower
        # bound can disprove a guard, but cannot prove actual alignment.
        for i in range(18, 22):
            earliest = stream.sends_us[i] - stream.sends_us[0] + round(stream.rtts_ms[i] * 1000)
            require(earliest < round(trial["withdraw_s"] * 1_000_000),
                    "guard reply too late for withdrawal")
    for seq, send in stream.sends_us.items():
        require(abs(send - stream.sends_us[0] - seq * 1_000_000) <= 500_000,
                "observed sends inconsistent with one-second cadence")


def review(summary, stem, mode, *, alternate=False, peer_map=None):
    require(not alternate or peer_map is not None, "alternate rotation needs --peer-map")
    lines = summary.read_text().splitlines()
    restored(lines)
    triples = schedule(alternate)
    files = [stem.parent / f"{stem.name}-{a}{b}.log" for a, b, _ in triples]
    report = matrix(files, preflight=True, peer_map=peer_map)[mode]
    require(not report["missing"], "expected all twelve directions in the selected mode")
    last = None
    duration = 0
    day = 86_400_000_000
    windows = []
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
        # Wall times contain no date. Only accept an ordered rotation
        # spanning less than a day, allowing a single midnight rollover.
        if last is not None:
            gap = (full.earliest_us - last) % day
            require(gap > 0, "overlapping trials")
            duration += gap
        duration += (small.stamps_us[-1] - full.earliest_us) % day
        require(duration < day, "inconsistent capture order")
        last = small.stamps_us[-1]
        windows.append(dict(direction=trial["direction"], peer=peer, received=trial["received"],
                            **trial["survivor_windows"]))
        row = counts[peer]
        row["trials"] += 1
        row["sent"] += trial["sent"]
        row["received"] += trial["received"]
        row["late"] += trial["late_1hz"]
    return dict(mode=mode, peer_evidence="mapped" if peer_map else "runner_labels",
                by_peer=counts, observed_span_s=duration / 1_000_000,
                runner_reported_restored=True, survivor_windows=windows, totals=report["totals"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("plan")
    check = commands.add_parser("review")
    check.add_argument("mode", choices=MODES)
    check.add_argument("summary", type=Path)
    check.add_argument("stem", type=Path)
    check.add_argument("--alternate", action="store_true")
    check.add_argument("--peer-map", type=Path)
    args = parser.parse_args()
    if args.command == "plan":
        print("from to first_peer alternate_peer")
        for (a, b, first), (_, _, second) in zip(schedule(False), schedule(True)):
            print(a, b, first, second)
        return
    try:
        result = review(args.summary, args.stem, args.mode, alternate=args.alternate, peer_map=args.peer_map)
    except (ValueError, OSError) as error:
        parser.error(str(error) if isinstance(error, ValueError) and not isinstance(error, UnicodeError)
                     else "unreadable rotation files")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
