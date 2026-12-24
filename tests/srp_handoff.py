"""Run isolated OpenThread Nexus processes and summarize simulated elapsed milliseconds."""
import argparse
import os
from pathlib import Path
import re
import statistics
import subprocess


RETURN_MODES = ("aged-return", "aged-return-late")


def return_measurements(lines, mode, log):
    fields = "power router ready opt_in advertised removed committed fresh warm gap updated".split()
    pattern = "return_ms " + " ".join(name + r"=([0-9]+)" for name in fields) + " owner=([AB])"
    rows = [line for line in lines if line.startswith("return_ms ")]
    match = re.fullmatch(pattern, rows[0]) if len(rows) == 1 else None
    if not match or [line for line in lines if line.startswith("cut_delay_ms=")] != ["cut_delay_ms=315000"]:
        raise SystemExit(f"Missing aged power return evidence in {log}")
    *times, owner = match.groups()
    row = dict(zip(fields, map(int, times)))
    delay = 180000 if mode == "aged-return-late" else 0
    if not (all(t <= 600000 and t % 100 == 0 for t in row.values())
            and row["power"] == 5000 < row["router"] <= row["ready"]
            and row["ready"] + delay == row["opt_in"] <= row["advertised"]
            and row["power"] < row["removed"] and row["power"] < row["fresh"]
            and row["power"] < row["committed"]
            and (owner == "B" or row["advertised"] <= row["committed"])
            and (row["gap"] == row["warm"] == 0 or 0 < row["gap"] <= row["warm"] - row["power"])
            and 0 < row["updated"] <= 60000):
        raise SystemExit(f"Inconsistent aged power return evidence in {log}")
    return owner, row


def run(build, mode, seeds):
    directory = build / ("srp-" + mode)
    directory.mkdir(exist_ok=True)
    command = [str(build / "openbr-srp-handoff")]
    if mode != "withdraw":
        command.append("--" + mode)
    marker = ("PASS  mDNS-only shutdown leaves SRP selection unchanged and restart republishes"
              if mode == "mdns-only" else "PASS  automatic SRP handoff and cold Ethernet resolution")
    if mode in ("warm", "aged"):
        marker = "PASS  warm LAN observer follows SRP failover and updated Thread UDP endpoint"
    if mode.startswith("miss"):
        marker = "PASS  transient response loss recovers on the original server"
    if mode == "no-survivor":
        marker = "PASS  no surviving router leaves no cached service"
    if mode == "retry":
        marker = "PASS  timeout switch preserves discovery before old server removal"
    if mode == "wired":
        marker = "PASS  discovered LAN UDP round trips across SRP failover and enforces grants"
    if mode == "split-grants":
        marker = "PASS  independent router grants gate both directions through expiry, revocation and SRP failover"
    if mode == "cable-shared":
        marker = "PASS  shared OMR preserves survivor discovery after cable loss"
    if mode == "cable-renumber":
        marker = "PASS  OMR change withdraws discovery until explicit opt-in on the survivor"
    if mode == "cable-rapid":
        marker = "PASS  rapid survivor opt-in replaces warm AAAA and serves a fresh browser"
    if mode in RETURN_MODES:
        marker = "PASS  early power return preserves single SRP ownership and recovers both observers"
        owners = dict(A=0, B=0)
    results = []
    for seed in range(1, seeds + 1):
        log = directory / f"{seed}.log"
        with log.open("w") as stream:
            proc = subprocess.run(command, env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                  stdout=stream, stderr=subprocess.STDOUT, timeout=30)
        lines = log.read_text().splitlines()
        if proc.returncode or not lines or lines[-1] != marker:
            raise SystemExit(f"Nexus SRP {mode} failed for seed {seed}, see {log}")
        if mode in RETURN_MODES:
            owner, row = return_measurements(lines, mode, log)
            owners[owner] += 1
            results.append(row)
            continue
        if mode.startswith("miss"):
            drops = int(mode[-1])
            case = int(drops == 3)
            pattern = (rf"miss={drops} remaining=0 timeouts={drops} switch=(\d+) "
                       r"overlap=0 gap=0 original=1 standby=0 registered=1")
            rows = [re.fullmatch(pattern, line) for line in lines if line.startswith("miss=")]
            row = rows[0] if len(rows) == 1 else None
            if (not row or bool(int(row[1])) != bool(case) or lines.count("cut_delay_ms=315000") != 1
                    or lines.count(f"duplicates={case} other=0 selected_first=1") != 1):
                raise SystemExit(f"Bad response loss control in {log}")
            results.append(dict(switch=int(row[1])))
            continue
        if mode == "no-survivor":
            row = re.fullmatch(r"expired=(\d+)", lines[-2])
            if not row or not 0 < int(row[1]) <= 180100 or lines.count("cut_delay_ms=315000") != 1:
                raise SystemExit(f"Bad no-survivor control in {log}")
            results.append(dict(expired=int(row[1])))
            continue
        if mode == "cable-rapid":
            row = re.fullmatch(r"rapid stopped=(\d+) offline=(\d+) committed=(\d+) first_new=(\d+) "
                               r"old_gone=(\d+) old_only=(\d+) mixed=0 mixed_callbacks=0 incomplete=0 "
                               r"resolved=(\d+) cold=(\d+)", lines[-2])
            if not row:
                raise SystemExit(f"Missing or mixed AAAA during rapid re-opt-in in {log}")
            stopped, offline, committed, new, gone, old_only, resolved, cold = map(int, row.groups())
            if not (0 < stopped <= offline <= stopped + 3000 and 0 < committed <= resolved
                    and old_only < new == gone <= old_only + 100 <= resolved and 0 < cold <= 5000):
                raise SystemExit(f"Inconsistent warm AAAA change in {log}")
            results.append(dict(stopped=stopped, offline=offline, committed_after_opt_in=committed,
                                stale_after_opt_in=gone, resolved_after_opt_in=resolved, cold_browse=cold))
            continue
        if mode.startswith("cable-"):
            row = re.fullmatch(r"cable stopped=(\d+) offline=(\d+) stale=(\d+) absent=(\d+) "
                               r"committed=(\d+) resolved=(\d+)", lines[-2])
            if not row:
                raise SystemExit(f"Missing discovery measurements in {log}")
            stopped, offline, stale, absent, committed, resolved = map(int, row.groups())
            if mode == "cable-renumber":
                if not (0 < stopped <= offline < absent <= 180100 and 0 < stale <= absent - offline and not committed):
                    raise SystemExit(f"Unexpected discovery withdrawal in {log}")
                results.append(dict(stopped=stopped, offline=offline, stale=stale, absent=absent,
                                    resolved_after_opt_in=resolved))
            else:
                if stopped or offline or stale or absent or not committed:
                    raise SystemExit(f"Unexpected shared OMR interruption in {log}")
                results.append(dict(committed=committed, cold_browse=resolved))
            continue
        if mode == "mdns-only":
            continue
        rows = [re.fullmatch(r"removed=(\d+) selected=(\d+) committed=(\d+) resolved=(\d+)", line)
                for line in lines if line.startswith("removed=")]
        if len(rows) != 1 or not rows[0]:
            raise SystemExit(f"Missing handoff measurements in {log}")
        removed, selected, committed, resolved = map(int, rows[0].groups())
        if mode == "retry":
            if (not 0 < selected <= committed < resolved < removed <= 600000
                    or lines.count("timeouts=3") != 1 or lines.count("cut_delay_ms=315000") != 1):
                raise SystemExit(f"Invalid early timeout switch in {log}")
        elif not 0 < removed == selected <= committed < resolved <= 600000:
            raise SystemExit(f"Unexpected SRP transition order in {log}")
        row = dict(removed=removed, selected=selected, committed=committed, resolved=resolved,
                   registration_after_selection=committed-selected)
        if mode in ("wired", "split-grants"):
            packets = [re.fullmatch(r"wired token=(\d+) via=(\d+) attempts=1 forwarded=(\d+) "
                                    r"delivered=(\d+) returned=(\d+) received=(\d+) reply_via=(\d+)", line)
                       for line in lines if line.startswith("wired token=")]
            split = mode == "split-grants"
            if len(packets) != (9 if split else 7) or not all(packets):
                raise SystemExit(f"Missing UDP trials in {log}")
            first, survivor = packets[0][2], packets[-1][2]
            back = packets[0][7]
            if first == survivor or back not in (first, survivor):
                raise SystemExit(f"Invalid initial router choice in {log}")
            other = first if back == survivor else survivor
            if split:
                ingress = [first, other, back, other, other, other, other, survivor, survivor]
                returns = [back, back, "0", back, back, back, back, "0", survivor]
                blocked_replies = (4, 6)
            else:
                ingress = [first] + [survivor] * 6
                returns = [back, survivor, "0", "0", survivor, "0", survivor]
                blocked_replies = ()
            for seq, packet in enumerate(packets, 1):
                token, via, forwarded, delivered, returned, received, reply = packet.groups()
                expected = "1" if returns[seq-1] != "0" else "0"
                if (int(token) != seq or via != ingress[seq-1] or reply != returns[seq-1]
                        or (forwarded, delivered, returned) != (expected,) * 3
                        or received != ("0" if seq in blocked_replies else expected)):
                    raise SystemExit(f"Unexpected UDP path for request {seq} in {log}")
        if mode in ("warm", "aged", "retry", "wired", "split-grants"):
            samples = [re.fullmatch(r"incomplete_ms=(\d+) first_update=(\d+)", line)
                       for line in lines if line.startswith("incomplete_ms=")]
            if len(samples) != 1 or not samples[0]:
                raise SystemExit(f"Missing warm observer measurements in {log}")
            missing, updated = map(int, samples[0].groups())
            if not committed < updated <= resolved or missing > resolved:
                raise SystemExit(f"Invalid warm cache observation in {log}")
            if mode == "retry" and missing:
                raise SystemExit(f"Discovery gap after early switch in {log}")
            if mode == "aged":
                traces = [re.fullmatch(r"refresh record=(ptr|srv|txt|aaaa) ttl_s=180 last_ms=-(\d+) missing_ms=(\d+)", line)
                          for line in lines if line.startswith("refresh ")]
                if (len(traces) != 4 or not all(traces)
                        or {m[1] for m in traces} != {"ptr", "srv", "txt", "aaaa"}):
                    raise SystemExit(f"Missing refresh evidence in {log}")
                for m in traces:
                    age, observed = int(m[2]), int(m[3])
                    if not (0 < age < 180000 and 180000 <= age + observed <= 180100):
                        raise SystemExit(f"Unexpected cache expiry in {log}")
                    row[m[1] + "_age"] = age
            if mode in ("aged", "split-grants"):
                if lines.count("cut_delay_ms=315000") != 1:
                    raise SystemExit(f"Missing matched cut delay in {log}")
                gaps = [re.fullmatch(r"gap first=(\d+) longest=(\d+) ptr=(\d+) srv=(\d+) txt=(\d+) aaaa=(\d+)", line)
                        for line in lines if line.startswith("gap ")]
                if len(gaps) != 1 or not gaps[0]:
                    raise SystemExit(f"Missing discovery gap measurements in {log}")
                start, longest, *records = map(int, gaps[0].groups())
                if (bool(start) != bool(missing) or bool(longest) != bool(missing)
                        or longest > missing or start + missing > resolved + 100
                        or not max(records) <= missing <= sum(records)
                        or any(x % 100 for x in (start, longest, missing, *records))):
                    raise SystemExit(f"Inconsistent discovery gap measurements in {log}")
                row.update(first_gap=start, longest_gap=longest)
                row.update(zip(("missing_ptr", "missing_srv", "missing_txt", "missing_aaaa"), records))
            row.update(incomplete_ms=missing, first_update=updated, update_after_commit=updated-committed)
        else:
            row["cold_browse"] = resolved-committed
        if mode == "power-cut":
            restored = [int(line.split("=")[1]) for line in lines if line.startswith("router_restored=")]
            if len(restored) != 1 or not 0 < restored[0] <= 200000:
                raise SystemExit(f"Missing router recovery in {log}")
            row["router_restored"] = restored[0]
        results.append(row)
    if mode in RETURN_MODES:
        print(f"{mode} final owner A={owners['A']} B={owners['B']}")
    if results:
        for field in results[0]:
            values = [row[field] for row in results]
            print(f"{mode} {field} min={min(values)} median={statistics.median(values)} max={max(values)} ms")
    print(f"PASS  Nexus SRP {mode}, {seeds} seeds", flush=True)
    return results


def compare_cut(cuts, withdrawals):
    """Pair by seed before comparing the three stages of cold discovery."""
    if not cuts or len(cuts) != len(withdrawals):
        raise SystemExit("Incomplete SRP fault comparison")
    fields = ("selected", "registration_after_selection", "cold_browse", "resolved")
    samples = {key: [] for key in fields}
    for cut, planned in zip(cuts, withdrawals):
        for key in fields:
            samples[key].append(cut[key] - planned[key])
        if sum(samples[key][-1] for key in fields[:-1]) != samples["resolved"][-1]:
            raise SystemExit("Inconsistent SRP fault timing")
    for key, values in samples.items():
        print(f"paired power-cut minus withdraw {key} min={min(values)} median={statistics.median(values)} "
              f"max={max(values)} ms positive={sum(v > 0 for v in values)}/{len(values)}")


def compare_return(control, immediate, delayed):
    # run() appends one validated row per seed in ascending order.
    # Keep data in memory so stale logs cannot enter a paired comparison.
    if not control or len(control) != len(immediate) or len(control) != len(delayed):
        raise SystemExit("Incomplete SRP power-return sweep")
    for left, right, label, fields in (
            (control, immediate, "outage minus immediate", ("removed", "committed")),
            (delayed, immediate, "delayed minus immediate", ("removed", "committed", "fresh"))):
        for field in fields:
            delta = [a[field] - b[field] for a, b in zip(left, right)]
            print(f"paired {label} {field} min={min(delta)} median={statistics.median(delta)} "
                  f"max={max(delta)} ms unchanged={delta.count(0)}/{len(delta)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    variants = parser.add_mutually_exclusive_group()
    variants.add_argument("--retry", action="store_true")
    variants.add_argument("--return", dest="power_return", action="store_true")
    parser.add_argument("--seeds", type=int, default=100)
    args = parser.parse_args()
    if args.seeds < 1:
        parser.error("--seeds must be positive")
    build = args.build.resolve()
    if args.retry:
        from concurrent.futures import ThreadPoolExecutor
        modes = ("retry", "miss1", "miss2", "miss3", "no-survivor")
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = [pool.submit(run, build, mode, args.seeds) for mode in modes]
            for job in jobs:
                job.result()
    else:
        modes = ("aged",) if args.power_return else (
            "power-cut", "withdraw", "mdns-only", "warm", "aged", "wired", "split-grants",
            "cable-shared", "cable-renumber", "cable-rapid")
        results = {mode: run(build, mode, args.seeds) for mode in modes + RETURN_MODES}
        if not args.power_return:
            compare_cut(results["power-cut"], results["withdraw"])
        compare_return(results["aged"], *(results[mode] for mode in RETURN_MODES))
