"""Offline decision experiment. No board commands or firmware policy."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import sys

from manager_second import END, SECONDS, before, read, run_mode, spread

GAPS = (0, 90, 119, 130, 135, 150)


def modes(gap):
    normal = {90: "leader-short", 150: "leader-long"}.get(gap, f"leader-watch-{gap}")
    local = {90: "leader-local-short", 150: "leader-local"}.get(gap, f"leader-local-{gap}")
    grace = [f"leader-local-grace-{gap}"] if gap > 90 else []
    return [normal, local, *grace]


def observation(log, cycle, threshold):
    """Reconstruct the first qualifying increase from B's local samples."""
    previous = last_rx = data = trigger = 0
    evidence = []
    for line in log.read_text().splitlines():
        if not line.startswith("quiet_"):
            continue
        if trigger:
            raise RuntimeError(f"repeated decision: {log}")
        if line.startswith("quiet_trigger "):
            if not data or not last_rx or previous-last_rx < threshold or line != (
                    f"quiet_trigger ms={previous} gap={previous-last_rx} cycle={int(cycle)}"):
                raise RuntimeError(f"unsubstantiated trigger: {log}")
            trigger = previous
            continue
        match = re.fullmatch(r"quiet_(start|reset|rx) ms=(\d+)(?: data=(\d+))?", line)
        if not match or int(match[2]) <= previous or int(match[2]) % 100:
            raise RuntimeError(f"invalid sample: {log}")
        if last_rx and previous-last_rx >= threshold:
            raise RuntimeError(f"missed trigger: {log}")
        kind, previous, value = match[1], int(match[2]), int(match[3] or 0)
        if (kind == "reset") != (match[3] is None):
            raise RuntimeError(f"missing or extra data counter: {log}")
        if kind == "rx":
            if value <= data or not evidence or evidence[-1][0] == "reset":
                raise RuntimeError(f"invalid receive: {log}")
            last_rx = evidence[-1][1]
        else:
            last_rx = 0
        data = value
        evidence.append((kind, previous, data))
    if not any(kind == "rx" for kind, _, _ in evidence) or (
            not trigger and last_rx and previous-last_rx >= threshold):
        raise RuntimeError(f"incomplete observation: {log}")
    return trigger - END*1000 if trigger else None, evidence


def compare(folder, seed, gap, execute=run_mode):
    results = []
    for index, mode in enumerate(modes(gap)):
        log = execute(folder, seed, mode)
        first, rows, stats = read(log, mode, gap=gap)
        trigger, evidence = observation(log, index > 0, 135000 if index == 2 else 120000)
        if trigger is not None and not gap*1000 < trigger <= len(rows)*1000:
            raise RuntimeError(f"trigger outside return interval: {log}")
        if index == 0:
            baseline, original, observed, dry = first, rows, evidence, trigger
        else:
            if (first != baseline or evidence[:len(observed)] != observed or
                    (index == 1 and trigger != dry) or (not trigger and rows != original) or
                    (trigger and before(rows, trigger-1) != before(original, trigger-1))):
                raise RuntimeError(f"unmatched control: {log}")
        post = rows[gap:SECONDS]
        elected = stats["elected"]
        results.append(dict(cycle=bool(index and trigger),
                            premature=bool(index and trigger and (not elected or elected >= trigger)),
                            lag=trigger-gap*1000 if trigger else None,
                            lost=sum(arrival < 0 for _, _, arrival in post),
                            late=sum(arrival > i*1000+1000 for i, (_, _, arrival) in enumerate(post, gap)),
                            tail=sum(arrival < 0 for _, _, arrival in rows[SECONDS:]),
                            leader=stats["final_a"]))
        if index and gap in (0, 90) and trigger:
            raise RuntimeError(f"unexpected short-outage intervention: {log}")
        if index and gap == 150 and (not trigger or not elected or elected >= trigger or
                                     results[-1]["lost"] or results[-1]["late"] or not stats["final_a"]):
            raise RuntimeError(f"long-outage recovery changed: {log}")
    return results


def summarize(gap, trials):
    for mode, rows in zip(modes(gap), zip(*trials)):
        delta = [r["lost"] - t[0]["lost"] for r, t in zip(rows, trials)]
        print(mode, *(f"{k}={sum(r[k] for r in rows)}" for k in rows[0] if k != "lag"),
              "lag_ms=" + spread([r["lag"] for r in rows if r["lag"] is not None]),
              f"improved={sum(n < 0 for n in delta)} worse={sum(n > 0 for n in delta)}")


def main(build):
    (build / "manager-return").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for gap in GAPS:
            trials = list(pool.map(lambda seed: compare(build, seed, gap), range(1, 101)))
            summarize(gap, trials)
    print("PASS  matched local silence observations and radio reunion across six outage durations")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
