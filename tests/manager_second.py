"""Compare a second leader isolation with matched election and reunion controls."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import sys

from manager_return import END, parse, run_mode, spread

MODES = ("leader-short", "leader-plain", "leader-long", "leader-reattach")
SECONDS = 360


def read(log, mode, *, gap=None):
    def require(ok):
        if not ok:
            raise RuntimeError(f"invalid second loss evidence: {log}")

    lines = log.read_text().splitlines()

    def record(prefix, pattern):
        rows = [line for line in lines if line.startswith(prefix)]
        require(len(rows) == 1)
        match = re.fullmatch(pattern, rows[0])
        require(match)
        return tuple(map(int, match.groups()))

    boundary, = [i for i, line in enumerate(lines) if line.startswith("second ")]
    first = parse(log, True, lines=lines[:boundary])
    commit = first[1]["commit"]
    require(f"withdraw ms={commit+10000} via=A" in lines)
    require(all(p.via != "B" for p in first[2][3][commit//1000:]))
    if gap is None:
        gap = 90 if mode == "leader-short" else 150
    duration = SECONDS + (180 if gap == 119 else 0)
    hold = mode != "leader-plain"
    age, rx = record("second ", rf"second away_ms={gap*1000} hold={int(hold)} age_s=(\d+) rx=(\d+)")
    role = 1 if mode == "leader-reattach" else 4
    require(record("second_restore ", rf"second_restore ms={gap*1000} role={role} rx=(\d+)") == (rx,))
    elected, stable, denied, queued, expired, cancelled, restarts, final_rx = record(
        "second_end ", r"second_end elected_ms=(\d+) stable_ms=(\d+) denied=(\d+) queued=(\d+) "
        r"expired=(\d+) cancelled=(\d+) restarts=(\d+) rx=(\d+)")
    require(30000 <= stable <= (duration-gap)*1000 and final_rx > rx > 0)
    if gap == 150:
        require(90000 < elected <= gap*1000)
    if gap <= 90:
        require(not elected)
    if elected:
        require(elected <= duration*1000 and f"second_role ms={elected} role=4" in lines)
    sends = [line for line in lines if line.startswith("second_send ")]
    receipts = [line for line in lines if line.startswith("second_reply ")]
    require(len(sends) == len(receipts) == duration)
    rows = []
    for i, (send, receipt) in enumerate(zip(sends, receipts)):
        seq = END + i + 1
        s = re.fullmatch(r"second_send id=(\d+) a=([1-4]) b=([1-4]) p=([1-4]) ready=([01]) held=([01]) visible=([01])", send)
        r = re.fullmatch(r"second_reply id=(\d+) peer_ms=(-1|\d+) arrival_ms=(-1|\d+)", receipt)
        require(s and r and int(s[1]) == int(r[1]) == seq)
        a, b, peer, ready, held, visible = map(int, s.groups()[1:])
        seen, arrived = map(int, r.groups()[1:])
        require(seen == -1 or i*1000 <= seen <= duration*1000)
        require(arrived == -1 or 0 <= seen <= arrived <= duration*1000)
        require(ready or held or seen == -1)
        require(not held or (hold and elected and elected <= i*1000 < elected+5000))
        if i < gap:
            require(b == 4)
        if i >= duration-10:
            require(ready and visible and arrived >= 0)
        rows.append((s.groups()[1:], seen, arrived))
    require(denied == sum(state[3:5] == ("0", "0") for state, _, _ in rows))
    blocked = set()
    for line in lines[boundary:]:
        if line.startswith(("return_blocked ", "withdraw_blocked ")):
            event = re.fullmatch(r"return_blocked id=(\d+) ms=(\d+)", line)
            require(event)
            i = int(event[1]) - END - 1
            ms = int(event[2]) - END*1000
            require(0 <= i < duration and i not in blocked)
            require(0 <= rows[i][1] <= ms <= duration*1000 and rows[i][2] == -1)
            blocked.add(i)
    held_ids = [i for i, (state, _, _) in enumerate(rows) if state[4] == "1"]
    require(len(held_ids) == queued and 0 <= expired <= queued)
    released = any(line.startswith("weighted lwip ") for line in lines)
    if cancelled > denied:
        # At the election deadline the harness drops the remaining batch.
        # Expire() was last called when the last queued packet arrived.
        require(not released and held_ids and cancelled - denied == queued - expired)
        require(expired == sum(held_ids[-1] - i >= 3 for i in held_ids))
        require(all(rows[i][1] == -1 for i in held_ids))
    elif held_ids:
        release, start, last, wait = record("weighted lwip ", r"weighted lwip release_ms=(\d+) first_id=(\d+) last_id=(\d+) wait_ms=(\d+)")
        release -= END*1000
        require(elected <= release < elected + 5000)
        require(cancelled == denied and expired < queued and expired == sum(release - i*1000 >= 3000 for i in held_ids))
        require(start == END+1+held_ids[expired] and last == END+1+held_ids[-1])
        require(wait == release - held_ids[expired]*1000)
        for i in held_ids[:expired]:
            require(rows[i][1] == -1)
        for i in held_ids[expired:]:
            require(rows[i][1] == -1 or rows[i][1] >= release)
    else:
        require(cancelled == denied)
        if released:
            release, = record("weighted lwip ", r"weighted lwip release_ms=(\d+) first_id=0 last_id=0 wait_ms=0")
            require(hold and elected and elected <= release-END*1000 < elected+5000)
    return (first, age, rx), rows, dict(elected=elected, denied=denied, blocked=len(blocked), queued=queued, expired=expired,
                                        restarts=restarts, stable=stable, final_a=int(rows[-1][0][0] == "4"))


def before(rows, limit):
    return [(state, seen if seen <= limit else -1, arrival if arrival <= limit else -1)
            for state, seen, arrival in rows[:(limit+999)//1000]]


def verify(paths):
    if len(paths) != len(MODES):
        raise RuntimeError("incomplete second loss comparison")
    trials = [read(path, mode) for path, mode in zip(paths, MODES)]
    short, plain, long, reattach = trials
    if (not all(t[0] == short[0] for t in trials)
            or before(short[1], 90000) != before(long[1], 90000)
            or plain[2]["elected"] != long[2]["elected"]
            or before(plain[1], long[2]["elected"]-1) != before(long[1], long[2]["elected"]-1)
            or before(reattach[1], 150000) != before(long[1], 150000)):
        raise RuntimeError(f"unmatched second loss: {paths[0]}")
    results = []
    for mode, (_, rows, stats) in zip(MODES, trials):
        gap = 90 if mode == "leader-short" else 150
        for phase, start, stop in (("away", 0, gap), ("back", gap, SECONDS)):
            section = rows[start:stop]
            stats[phase] = sum(arrival < 0 for _, _, arrival in section)
            stats[phase+"_late"] = sum(arrival > i*1000+1000 for i, (_, _, arrival) in enumerate(section, start))
        results.append(stats)
    if (results[0]["away"] or results[2]["away"] >= results[1]["away"]
            or results[2]["away"] != results[3]["away"]
            or results[3]["back"] or not results[3]["final_a"]):
        raise RuntimeError(f"second loss recovery changed: {paths[0]}")
    return results


def run(build, seed):
    return verify([run_mode(build, seed, mode) for mode in MODES])


def summarize(trials):
    for mode, rows in zip(MODES, zip(*trials)):
        print(mode, *(f"{k}={sum(r[k] for r in rows)}" for k in rows[0] if k not in ("elected", "stable")),
              "elected_ms=" + spread([r["elected"] for r in rows]),
              "stable_ms=" + spread([r["stable"] for r in rows]),
              "seeds_with_losses_after_return=" + str(sum(r["back"] > 0 for r in rows)))


def main(build):
    (build / "manager-return").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        trials = list(pool.map(lambda seed: run(build, seed), range(1, 101)))
    summarize(trials)
    print("PASS  100 matched second leader isolation trials with verified reunion")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
