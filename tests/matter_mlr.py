"""Exercise the group path with fixed synthetic payloads, independently of Matter.js."""
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys


def trial(build, seed):
    directory = build / "matter-polls"
    directory.mkdir(exist_ok=True)
    log = directory / f"{seed}.log"
    masks = (1, 3, 0, 3, 2)
    packets = [(mask, bytes([i]).hex() * 64) for i, mask in enumerate(masks, 1)]
    with log.open("w") as stream:
        proc = subprocess.run([build / "openbr-mlr", "--matter", "ff35:40:fd00::100:1234"],
                              input="".join(f"{mask} {data}\n" for mask, data in packets),
                              text=True, stdout=stream, stderr=subprocess.STDOUT,
                              env=dict(os.environ, OT_NEXUS_SEED=str(seed)), timeout=30)
    lines = log.read_text().splitlines()

    def check(ok):
        if not ok:
            raise SystemExit(f"Invalid simulated multicast recovery in {log}")

    check(proc.returncode == 0 and lines[-1:] == ["PASS  multicast payloads crossed MPL and sleepy polling"])
    evidence = [line for line in lines if line.startswith(("MATTER ", "takeover ", "restored ", "permission "))]
    check(len(evidence) == 9)
    delivery = []
    for (mask, data), index in zip(packets, (0, 1, 2, 5, 8)):
        receipt = re.fullmatch(r"MATTER (\d) (\S+) (\S+) (\d+) (\d+)", evidence[index])
        check(receipt and int(receipt[1]) == mask and receipt[2] == (data if mask & 1 else "-")
              and receipt[3] == (data if mask & 2 else "-") and int(receipt[4]) > 0)
        ms = int(receipt[5])
        check(0 < ms <= 20000 if mask else ms == 0)
        delivery.append(ms)
    takeover = re.fullmatch(r"takeover ms=(\d+)", evidence[3])
    reboot = re.fullmatch(r"restored ms=(\d+)", evidence[6])
    check(takeover and reboot)
    ready, restored = int(takeover[1]), int(reboot[1])
    check(20000 <= ready <= 421000 and 0 < restored <= 200000)
    # Standby was armed 2 s before power loss. Step 4 follows a 20 s
    # observation, the reboot and a further 10 s of membership convergence.
    initial = ready >= 298000
    later = ready + restored + 30000
    renewal = not initial and later >= 298000
    check(evidence[4] == f"permission step=3 elapsed={ready} rearm={int(initial)}")
    check(evidence[7] == f"permission step=4 elapsed={later} rearm={int(renewal)}")
    return ready, restored, delivery[1], delivery[3], delivery[4], initial, renewal


if __name__ == "__main__":
    build = Path(sys.argv[1]).resolve()
    results = [trial(build, seed) for seed in range(1, 101)]
    for name, values in zip(("takeover", "reboot", "before", "after", "sleepy_only"), zip(*results)):
        print(f"{name} ms min={min(values)} median={statistics.median(values)} max={max(values)}")
    print("Explicit grants at takeover", sum(row[5] for row in results))
    renewals = sum(row[6] for row in results)
    if renewals in (0, len(results)):
        raise SystemExit("Restoration trials must cover both retained and renewed grants")
    print("Additional grants after reboot", renewals)
    print("PASS  100 Nexus power cuts with synthetic multicast payloads")
