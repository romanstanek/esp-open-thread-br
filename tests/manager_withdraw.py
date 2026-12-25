"""Measure return-path continuity after withdrawing the survivor's publications."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import sys

from manager_retry import check as check_retry
from manager_return import END, SWITCH, parse, run_mode, spread

DELAYS = {"stop-retry": 750, "stop-retry-900": 900}
MODES = ("checked-return", "stop-now", "stop-later", "stop-staged", "stop-isolated", *DELAYS)
AWAY, BACK = 210, 255


def history(trace, limit):
    baseline, summary, (_, _, requests, replies, _) = trace
    # A reply at the boundary has already run before this slot's send.
    cutoff = limit * 1000
    return (baseline, summary["commit"], requests[:limit],
            [(p.peer if p.peer <= cutoff else -1, (p.via, p.arrival) if 0 < p.arrival <= cutoff else None)
             for p in replies[:limit]])


def losses(group):
    return sum(not p.arrival for p in group)


def verify(logs):
    if len(logs) != len(MODES):
        raise RuntimeError("incomplete withdrawal comparison")
    traces = [parse(path, True) for path in logs]
    control = traces[0]
    commit = control[1]["commit"] // 1000
    results = []
    for mode, log, trace in zip(MODES, logs, traces):
        def require(ok):
            if not ok:
                raise RuntimeError(f"invalid withdrawal evidence: {log}")

        _, stats, (_, _, requests, replies, _) = trace
        require(stats["commit"] == 1000 * commit and SWITCH < commit < AWAY - 10)
        require(all("ingress=A admit=1" in row for row in requests[commit-1:]))
        require("witness=1" in requests[commit-1] and replies[commit-1].arrival)
        start = commit if mode == "stop-now" or mode in DELAYS else commit + 10
        limit = start if mode == "stop-later" else commit
        require(history(trace, limit) == history(control, limit))
        if mode == "stop-isolated":
            require(history(trace, AWAY) == history(traces[MODES.index("stop-staged")], AWAY))
        lines = log.read_text().splitlines()
        if mode not in DELAYS:
            require(not any(line.startswith(("retry ", "resend ", "retry_route ", "repeat ")) for line in lines))
        blocked = set()
        for line in lines:
            if not line.startswith("withdraw_blocked "):
                continue
            match = re.fullmatch(r"withdraw_blocked id=(\d+) ms=(\d+)", line)
            require(mode != "checked-return" and match)
            index, ms = int(match[1])-1, int(match[2])
            require(0 <= index < END and index not in blocked and start * 1000 <= ms <= END * 1000)
            require(0 <= replies[index].peer <= ms and not replies[index].arrival)
            blocked.add(index)
        events = [line for line in lines if line.startswith(("prepare ", "withdraw ", "radio_b "))]
        expected = []
        if mode != "checked-return":
            expected = [f"prepare mode={mode} ms={commit*1000} via={replies[commit-1].via}",
                        f"withdraw ms={start*1000} via={replies[start-1].via}"]
            require(all(p.via != "B" or p.arrival <= start * 1000 for p in replies))
            require(all(p.via != "B" for p in replies[start:]))
            require(all(p.via == "A" for p in replies[-10:]))
        if mode in ("stop-staged", "stop-isolated"):
            require(replies[start-1].via == "A" and replies[start-1].arrival <= start * 1000)
        if mode == "stop-isolated":
            require(len(events) == 5)
            opening = re.fullmatch(rf"radio_b ms={AWAY*1000} away=1 rx=(\d+)", events[2])
            require(opening and int(opening[1]) > 0)
            restored = re.fullmatch(r"radio_b restored rx=(\d+)", events[4])
            require(restored and int(restored[1]) > int(opening[1]))
            expected += [events[2], f"radio_b ms={BACK*1000} away=0 rx={opening[1]}", events[4]]
            require(all(p.via == "A" and p.arrival < BACK*1000 for p in replies[AWAY:BACK]))
            require(all(p.via == "A" for p in replies[BACK:]))
        require(events == expected)
        # Equal windows from commit, independent of actual stop time.
        after = replies[commit:]
        require([bool(p.arrival) for p in after] == [bool(p.arrival) for p in control[2][3][commit:]])
        repeats = []
        if mode in DELAYS:
            delay = DELAYS[mode]
            repeats = check_retry(log, f"retry-{delay}", traces[MODES.index("stop-now")], start=commit)
            require(len(repeats) == losses(after))
            for repeat in repeats:
                require(not repeat.late and not repeat.duplicate)
                if repeat.elapsed:
                    require(repeat.via == "A" and repeat.elapsed >= delay)
                else:
                    require(repeat.via == "-")
        results.append(dict(precommit=losses(replies[SWITCH:commit]), total=losses(after), early=losses(after[:10]),
                            recoveries=[e.elapsed for e in repeats if 0 < e.elapsed <= 1000],
                            unanswered=sum(not e.elapsed for e in repeats),
                            overdue=sum(e.elapsed > 1000 for e in repeats),
                            later=losses(replies[commit+10:AWAY]), away=losses(replies[AWAY:BACK]),
                            back=losses(replies[BACK:]), no_peer=sum(p.peer == -1 for p in after),
                            via_b=sum(p.via == "B" for p in after), attempts=len(after),
                            witness_b=int(replies[commit-1].via == "B"),
                            first_a=next((p.arrival - commit*1000 for p in after if p.via == "A"), None)))
    return results


def run(build, seed):
    return verify([run_mode(build, seed, mode) for mode in MODES])


def summarize(trials):
    for mode, rows in zip(MODES, zip(*trials)):
        print(mode, *(f"{k}={sum(r[k] for r in rows)}" for k in rows[0] if k not in ("first_a", "recoveries")),
              "first_A_ms=" + spread([r["first_a"] for r in rows if r["first_a"] is not None]))
        if mode in DELAYS:
            recoveries = [ms for r in rows for ms in r["recoveries"]]
            print(f"recovered={len(recoveries)} elapsed_ms={spread(recoveries)}")
    for i, j in ((1, 2), (2, 3), (3, 4)):
        savings = [trial[i]["total"] - trial[j]["total"] for trial in trials]
        print(MODES[j], "vs", MODES[i], f"fewer={sum(n>0 for n in savings)} equal={savings.count(0)} "
              f"more={sum(n<0 for n in savings)}")


def main(build):
    (build / "manager-return").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        trials = list(pool.map(lambda seed: run(build, seed), range(1, 201)))
    for start in (0, 100):
        print(f"seeds {start+1} through {start+100}")
        summarize(trials[start:start+100])
    print("PASS  200 matched returns with survivor withdrawal and bounded radio isolation")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
