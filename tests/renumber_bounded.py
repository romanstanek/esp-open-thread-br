"""Measure whether a failed first lookup changes later OLD probe delivery."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import re
from statistics import median

from renumber_poll import PERIODS, match, trigger_time
from renumber_restore import run
from renumber_second import verify_bounded, verify_poll


def resolver(output, attempts, board):
    lines = [line for line in output.splitlines() if line.startswith("resolver ")]
    timeout, initial = (3, 15) if board else (6, 4)
    assert lines and lines.pop(0) == f"resolver timeout={timeout} initial={initial} maximum=120"
    assert len(lines) == 2 * len(attempts)
    for ident, row in enumerate(attempts, 11):
        state = re.fullmatch(rf"resolver id={ident} state=(none|query|eligible|waiting|cached|snooped)", lines.pop(0))
        tx = re.fullmatch(rf"resolver id={ident} tx=(OK|AddressQuery|Drop) delay_ms=(\d+)", lines.pop(0))
        assert state and tx
        row.update(state=state[1], tx=tx[1], delay=int(tx[2]))
        assert row["delay"] < 10000
        if row["child_ms"] >= 0:
            assert row["tx"] == "OK"


def trial(args, seed, arm, period, hold):
    data = run(args.binary, seed, args.trel, "auto", second=True, arm=arm, poll=(period, hold))
    frames, start, peer, output = data["expiry"]
    (count,) = re.findall(rf"^poll external_ms={period} keep_alive_ms={period} "
                          r"from_ms=60000 to_ms=180000 count=(\d+)$", output, re.M)
    assert int(count) > 0
    rio = trigger_time(frames, start, peer, data["second"][0][-1])
    if hold == "bounded":
        attempts = verify_bounded(frames, start, peer, output, rio, third=True)
    else:
        attempts = [verify_poll(frames, start, peer, output, rio, hold)]
    resolver(output, attempts, args.board_timers)
    return dict(start=start, count=count, frames=frames, signature=data["second"], rio=rio,
                sent_ms=attempts[0]["sent_ms"], attempts=attempts)


def compare(args, seed, arm, period):
    early, delayed = [trial(args, seed, arm, period, hold) for hold in ("bounded", 10000)]
    match(early, delayed, 10000)
    requests = early["attempts"]
    final, control = requests[-1], delayed["attempts"][0]
    if len(requests) > 1:
        assert requests[1]["sent_ms"] == control["sent_ms"]
    result = dict(tries=len(requests), success=int(final["reply_ms"] >= 0),
                  control=int(control["reply_ms"] >= 0))
    if final["reply_ms"] >= 0:
        result["elapsed"] = final["reply_ms"] - early["rio"]
    if control["reply_ms"] >= 0:
        result["control_elapsed"] = control["reply_ms"] - delayed["rio"]
        if "elapsed" in result:
            result["gain"] = control["reply_ms"] - final["reply_ms"]
    if args.stock:
        stock_args = argparse.Namespace(binary=args.stock, trel=False, board_timers=False)
        stock = trial(stock_args, seed, arm, period, "bounded")
        match(early, stock, 0)
        # Include all frames at the trigger timestamp up to and including
        # the first request, even when the RIO shares that timestamp.
        def history(data):
            packets = data["frames"]
            return packets[:packets.index(data["signature"][0][-1]) + 1]

        assert history(early) == history(stock)
        other = stock["attempts"]
        assert all(requests[0][k] == other[0][k] for k in ("preferred", "registered", "state", "tx"))
        assert final["reply_ms"] >= 0 and other[-1]["reply_ms"] >= 0
        assert (len(requests) > 1) == (len(other) > 1)
        if len(requests) > 1:
            assert requests[1]["sent_ms"] == other[1]["sent_ms"]
            result["profile_extra_ms"] = final["reply_ms"] - other[-1]["reply_ms"]
            result["stock_drop"] = int(other[1]["tx"] == "Drop")
    return requests, control, result


def summarize(rows):
    results = [r for _, _, r in rows]
    print("attempts", sum(r["tries"] for r in results), "success", sum(r["success"] for r in results),
          "control", sum(r["control"] for r in results))
    assert all(r["control"] and r["success"] for r in results)
    if any("stock_drop" in r for r in results):
        print("profile stock drops", sum(r.get("stock_drop", 0) for r in results))
    for name in ("elapsed", "control_elapsed", "gain", "profile_extra_ms"):
        values = [r[name] for r in results if name in r]
        if values:
            print(name, len(values), min(values), median(values), max(values))
    for i in range(4):
        probes = [control if i == 0 else attempts[i-1] for attempts, control, _ in rows if len(attempts) >= i]
        if not probes:
            continue
        states = Counter((p["state"], p["tx"], p["registered"], int(p["child_ms"] >= 0),
                          int(p["reply_ms"] >= 0)) for p in probes)
        delays = [p["delay"] for p in probes]
        print("step", i, "tx_delay_ms", min(delays), max(delays), sorted(states.items()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary")
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--trel", action="store_true")
    profile.add_argument("--board-timers", action="store_true")
    parser.add_argument("--stock", help="also match the stock radio-only binary against --board-timers")
    parser.add_argument("--seeds", type=int, default=1)
    args = parser.parse_args()
    if args.stock and not args.board_timers:
        parser.error("--stock requires --board-timers")
    if not 1 <= args.seeds <= 100:
        parser.error("choose 1 to 100 seeds")
    for arm in ("A", "steer"):
        for period in PERIODS:
            def pair(seed):
                try:
                    return compare(args, seed, arm, period)
                except Exception as error:
                    raise RuntimeError(f"bounded {arm} poll={period} seed={seed}") from error

            with ThreadPoolExecutor(max_workers=3) as pool:
                summarize(list(pool.map(pair, range(1, args.seeds + 1))))
            print(f"PASS  bounded OLD replay {arm} poll={period} seeds={args.seeds}")
