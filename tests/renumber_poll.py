"""Pair OLD advertisement retries across all seeds without a diagnostic gap probe."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import re
from statistics import median

from renumber_restore import MS, SECOND, first_old_rio, run
from renumber_second import verify_poll

PERIODS = (1000, 5000, 8000)


def trigger_time(frames, start, peer, request):
    # Timestamp equality does not establish capture order on a shared tick.
    rio = first_old_rio(frames[:frames.index(request)], start, peer)
    assert rio > 180000 and request[0] <= start + 600 * SECOND
    return rio


def observe(binary, seed, trel, arm, period, hold):
    row = run(binary, seed, trel, "auto", second=True, arm=arm, poll=(period, hold))
    frames, start, peer, output = row["expiry"]
    (count,) = re.findall(rf"^poll external_ms={period} keep_alive_ms={period} "
                          r"from_ms=60000 to_ms=180000 count=(\d+)$", output, re.M)
    assert int(count) > 0
    rio = trigger_time(frames, start, peer, row["second"][0][-1])
    result = verify_poll(frames, start, peer, output, rio, hold)
    result.update(count=int(count), rio=rio, start=start, frames=frames, signature=row["second"])
    return result


def match(first, later, delta):
    assert all(first[k] == later[k] for k in ("start", "rio", "count"))
    cutoff = first["start"] + first["sent_ms"] * MS
    assert [(t, f) for t, f in first["frames"] if t < cutoff] == [
        (t, f) for t, f in later["frames"] if t < cutoff]
    assert later["sent_ms"] == first["sent_ms"] + delta
    sig, *history = first["signature"]
    other, *prior = later["signature"]
    assert history == prior and sig[:-1] == other[:-1] and sig[-1][1] == other[-1][1]


def sweep(binary, seed, trel, arm):
    prefix = None
    for period in PERIODS:
        try:
            holds = sorted({0, 5000, period})
            trials = {h: observe(binary, seed, trel, arm, period, h) for h in holds}
            now = trials[0]
            start = now["start"]
            if prefix is None:
                prefix = [(t, f) for t, f in now["frames"] if t < start + 60 * SECOND]
            assert prefix == [(t, f) for t, f in now["frames"] if t < start + 60 * SECOND]
            for first, later in zip(holds, holds[1:]):
                match(trials[first], trials[later], later - first)
            for hold in holds:
                trial = trials[hold]
                label = {0: "now", 5000: "fixed"}.get(hold, "period")
                replied = trial["reply_ms"] >= 0
                yield dict(period=period, label=label, polls=trial["count"], registered=trial["registered"],
                           reached=int(trial["child_ms"] >= 0), replied=int(replied),
                           early=int(replied and not trial["registered"]), missed=int(not replied and trial["registered"]),
                           gain=(trials[5000]["reply_ms"] - trial["reply_ms"]
                                 if replied and trials[5000]["reply_ms"] >= 0 else None),
                           rtt=trial["reply_ms"] - trial["sent_ms"] if replied else None,
                           elapsed=trial["reply_ms"] - trial["rio"] if replied else None)
        except Exception as error:
            raise RuntimeError(f"poll experiment arm={arm} seed={seed} period={period}") from error


def summary(rows):
    for period in PERIODS:
        for label in (("now", "fixed") if period == 5000 else ("now", "fixed", "period")):
            cohort = [r for r in rows if r["period"] == period and r["label"] == label]
            stats = [f"{k}={sum(r[k] for r in cohort)}"
                     for k in ("registered", "reached", "replied", "early", "missed")]
            for key in ("polls", "rtt", "elapsed", "gain"):
                values = [r[key] for r in cohort if r[key] is not None]
                if values:
                    stats.append(f"{key}={min(values)}/{median(values)}/{max(values)}")
            print(period, label, len(cohort), *stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary")
    parser.add_argument("--trel", action="store_true")
    parser.add_argument("--seeds", type=int, default=1)
    args = parser.parse_args()
    if not 1 <= args.seeds <= 100:
        parser.error("choose 1 to 100 seeds")
    for arm in ("A", "steer"):
        def trial(seed):
            return list(sweep(args.binary, seed, args.trel, arm))

        with ThreadPoolExecutor(max_workers=3) as pool:
            summary([r for rows in pool.map(trial, range(1, args.seeds + 1)) for r in rows])
        print(f"PASS  paired OLD probes {arm}, {args.seeds} seeds, TREL={args.trel}")
