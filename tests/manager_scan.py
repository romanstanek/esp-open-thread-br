"""Replay scheduled prefix checks after a second simulated leader loss."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import sys

from manager_contact import GAPS, loss_stages
from manager_second import END, SECONDS, before, read, run_mode, spread

ARMS = ("scan", "wake", "poll")


def schedule(start, rio, arm):
    """Reconstruct the first successful sample, including ties at a poll."""
    samples = [start]
    while samples[-1] < rio:
        previous = samples[-1]
        interval = 100 if arm == "poll" and 9000 <= previous-start < 10000 else 500
        samples.append(previous+interval)
    wake = []
    if arm == "wake" and rio+10 <= samples[-1]:
        wake.append(f"scan_wake ms={rio+10} next={samples[-1]}")
        samples[-1] = rio+10
    return samples, wake


def replay(log, arm, rows):
    def require(ok):
        if not ok:
            raise RuntimeError(f"inconsistent prefix scan: {log}")

    lines = log.read_text().splitlines()
    header = f"scan_start wake={int(arm == 'wake')} poll={int(arm == 'poll')}"
    require([s for s in lines if s.startswith("scan_start")] == [header])
    trace = lines[lines.index(header)+1:]
    gates = [s for s in trace if s.startswith("gate ")]
    events = [s for s in trace if s.startswith("scan_")]
    if not gates:
        require(not events)
        return None, [], lines

    require(len(gates) == 2)
    stop = re.fullmatch(r"gate ms=(\d+) running=0 role=[1-4]", gates[0])
    start = re.fullmatch(r"gate ms=(\d+) running=1 role=[34]", gates[1])
    require(stop and start)
    stop, start = int(stop[1])-END*1000, int(start[1])-END*1000
    require(0 < stop <= start-3000)
    ads = [s for s in events if s.startswith("scan_rio ")]
    require(len(ads) == 1)
    rio = int(ads[0].split("=")[1])
    require(9000 <= rio-start <= 10000)
    samples, wake = schedule(start, rio, arm)
    expected = [f"scan_sample ms={t} link=0 omr=1" for t in samples[:-1]]
    expected.extend([f"scan_rio ms={rio}", *wake, f"scan_sample ms={samples[-1]} link=1 omr=1"])
    require(events == expected)
    for i, (state, _, _) in enumerate(rows):
        if i*1000 >= stop:
            require((state[3] == "1") == (i*1000 >= samples[-1]))
    return (stop, start, rio), samples, lines


def compare(build, seed, gap, execute=run_mode):
    results = []
    for arm in ARMS:
        mode = f"leader-{arm}-{gap}"
        log = execute(build, seed, mode)
        first, rows, stats = read(log, mode, gap=gap)
        history, samples, lines = replay(log, arm, rows)
        if arm == "scan":
            base = first, history, stats["elected"]
            original = rows
        else:
            if base != (first, history, stats["elected"]):
                raise RuntimeError(f"unmatched restart: {log}")
            limit = samples[-1]-1 if samples else len(rows)*1000
            if before(rows, limit) != before(original, limit):
                raise RuntimeError(f"traffic changed before eligibility: {log}")
        paired = list(zip(original[gap:SECONDS], rows[gap:SECONDS]))
        gained = sum(old[2] < 0 <= new[2] for old, new in paired)
        lost = sum(new[2] < 0 <= old[2] for old, new in paired)
        stages = loss_stages(lines, rows, gap)
        results.append(dict(**stages, gained=gained, lost=lost, missed=sum(stages.values()), samples=len(samples),
                            late=sum(t > (i+1)*1000 for i, (_, _, t) in enumerate(rows[gap:SECONDS], gap)),
                            tail=sum(t < 0 for _, _, t in rows[SECONDS:]),
                            lag=samples[-1]-history[2] if history else None))
    return results


def summarize(gap, trials):
    for arm, results in zip(ARMS, zip(*trials)):
        delta = [r["missed"]-t[0]["missed"] for r, t in zip(results, trials)]
        lags = [r["lag"] for r in results if r["lag"] is not None]
        if any(x > 0 for x in delta) or any(r["tail"] > t[0]["tail"] for r, t in zip(results, trials)):
            raise RuntimeError(f"increased losses for {arm} at {gap}s")
        if not lags or (arm != "scan" and not any(x < 0 for x in delta)):
            raise RuntimeError(f"missing recovery evidence for {arm} at {gap}s")
        print(f"leader-{arm}-{gap}", *(f"{k}={sum(r[k] for r in results)}" for k in results[0] if k != "lag"),
              f"starts={len(lags)} lag_ms={spread(lags)} fewer={sum(x < 0 for x in delta)} more={sum(x > 0 for x in delta)}")


def main(build):
    (build / "manager-return").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for gap in GAPS:
            summarize(gap, list(pool.map(lambda seed: compare(build, seed, gap), range(1, 101))))
    print("PASS  matched routing manager discovery, prefix sampling and probe delivery")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
