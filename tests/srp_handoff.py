"""Run isolated OpenThread Nexus processes and summarize simulated elapsed milliseconds."""
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys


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
    if mode == "wired":
        marker = "PASS  discovered LAN UDP round trips across SRP failover and enforces grants"
    if mode == "split-grants":
        marker = "PASS  independent router grants gate both directions through expiry, revocation and SRP failover"
    results = []
    for seed in range(1, seeds + 1):
        log = directory / f"{seed}.log"
        with log.open("w") as stream:
            proc = subprocess.run(command, env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                  stdout=stream, stderr=subprocess.STDOUT, timeout=30)
        lines = log.read_text().splitlines()
        if proc.returncode or not lines or lines[-1] != marker:
            raise SystemExit(f"Nexus SRP {mode} failed for seed {seed}, see {log}")
        if mode == "mdns-only":
            continue
        rows = [re.fullmatch(r"removed=(\d+) selected=(\d+) committed=(\d+) resolved=(\d+)", line)
                for line in lines if line.startswith("removed=")]
        if len(rows) != 1 or not rows[0]:
            raise SystemExit(f"Missing handoff measurements in {log}")
        removed, selected, committed, resolved = map(int, rows[0].groups())
        if not 0 < removed == selected <= committed < resolved <= 600000:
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
        if mode in ("warm", "aged", "wired", "split-grants"):
            samples = [re.fullmatch(r"incomplete_ms=(\d+) first_update=(\d+)", line)
                       for line in lines if line.startswith("incomplete_ms=")]
            if len(samples) != 1 or not samples[0]:
                raise SystemExit(f"Missing warm observer measurements in {log}")
            missing, updated = map(int, samples[0].groups())
            if not committed < updated <= resolved or missing > resolved:
                raise SystemExit(f"Invalid warm cache observation in {log}")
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
    if results:
        for field in results[0]:
            values = [row[field] for row in results]
            print(f"{mode} {field} min={min(values)} median={statistics.median(values)} max={max(values)} ms")
    print(f"PASS  Nexus SRP {mode}, {seeds} seeds", flush=True)


if __name__ == "__main__":
    for scenario in ("power-cut", "withdraw", "mdns-only", "warm", "aged", "wired", "split-grants"):
        run(Path(sys.argv[1]).resolve(), scenario, 100)
