"""Pair automatic routing runs by seed and cut timing in isolated Nexus processes."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from statistics import median
import subprocess
import sys


def run(build, out, seed, delay, suppress, recovery, *, network_id_timeout=None):
    binary = "openbr-manager-wire" + ("-recovery" if recovery else "")
    log = out / f"{seed}-{delay}-{'drop' if suppress else 'observe'}-{'trial' if recovery else 'stock'}.log"
    command = [build / binary, "--settle-ms", str(delay)]
    if suppress:
        command.append("--suppress-ack")
    if network_id_timeout is not None:
        command.extend(["--network-id-timeout", str(network_id_timeout)])
        log = log.with_suffix(f".{network_id_timeout}s.log")
    with log.open("w") as stream:
        proc = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT,
                              env=dict(os.environ, OT_NEXUS_SEED=str(seed)), timeout=30)
    lines = log.read_text().splitlines()

    def require(test):
        if not test:
            raise RuntimeError(f"invalid manager trial: {log}")

    require(proc.returncode == 0)
    require(lines.count("PASS  automatic manager wired ingress and six Ethernet replies") == 1)
    require(lines.count("PASS  automatic manager leader loss") == 1)
    require(sum(line.startswith("manager reply=") for line in lines) == 6)
    data = {"replies": tuple(line for line in lines if line.startswith("manager reply=")),
            "release": tuple(line for line in lines if line.startswith("weighted lwip "))}
    if network_id_timeout is not None:
        require([line for line in lines if line.startswith("timeout ")] == [
            f"timeout leader_s=120 survivor_s={network_id_timeout} peer_s=120 dataset_unchanged=1"])
        initial = [line for line in lines if line.startswith("manager initial ")]
        require(len(initial) == 1)
        data["initial"] = initial[0]
    require(len(data["release"]) == 1)
    for prefix in ("cut ", "manager demote_ms=", "manager local_ms=", "attach "):
        records = [line for line in lines if line.startswith(prefix)]
        require(len(records) == 1)
        for token in records[0].split()[1:]:
            key, value = token.split("=")
            require(key not in data)
            data[key] = int(value)
    data["abort"] = sum(line.startswith("notifier aborted ") for line in lines)
    require(data["abort"] <= int(recovery))
    require(data["settle_ms"] == delay and data["suppressed"] == int(suppress))
    require(data["switch_ms"] + delay == data["demote_ms"])
    require(data["request_us"] <= data["switch_ms"] * 1000)
    require(data["observed"] == int(0 < data["ack_us"] <= data["demote_ms"] * 1000))
    if data["ack_us"]:
        require(data["request_us"] <= data["ack_us"])
    require(data["promotion_ms"] <= data["published_ms"] == data["route_ms"])
    require(data["selected_ms"] <= data["arrival_ms"])
    return data


def matched(build, out, seed):
    results = []
    for delay, suppress in ((0, False), (1, False), (10, False), (10, True)):
        old, new = [run(build, out, seed, delay, suppress, recovery) for recovery in (False, True)]
        for field in ("switch_ms", "request_us", "ack_us", "observed", "promotion_ms"):
            if old[field] != new[field]:
                raise RuntimeError(f"seed {seed} delay {delay}: unmatched {field}")
        if delay == 10 and not old["observed"]:
            raise RuntimeError(f"seed {seed}: missing ACK in settled control")
        if suppress:
            control = results[-1][0]
            if any(old[k] != control[k] for k in ("switch_ms", "request_us", "ack_us", "demote_ms")):
                raise RuntimeError(f"seed {seed}: suppression changed the pre-cut timing")
        if old["observed"] and not suppress and old != new:
            raise RuntimeError(f"seed {seed}: unexpected intervention after acknowledged update")
        if new["abort"] != int(old["published_ms"] > old["promotion_ms"]):
            raise RuntimeError(f"seed {seed}: unexpected intervention or publication timing")
        if new["first_reply"] > old["first_reply"]:
            raise RuntimeError(f"seed {seed}: intervention lost an extra probe")
        results.append((old, new))
    return results


def main(build):
    out = build / "manager-sweep"
    out.mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        trials = list(pool.map(lambda seed: matched(build, out, seed), range(1, 101)))
    for group in zip(*trials):
        example = group[0][0]
        changes = [old["arrival_ms"] - new["arrival_ms"] for old, new in group]
        faster = sum(d > 0 for d in changes)
        slower = sum(d < 0 for d in changes)
        print(f"manager settle_ms={example['settle_ms']} suppress={example['suppressed']} "
              f"ack_before_cut={sum(r['observed'] for r, _ in group)} "
              f"ack_after_cut={sum(bool(r['ack_us']) and not r['observed'] for r, _ in group)} "
              f"aborts={sum(r['abort'] for _, r in group)} "
              f"faster={faster} same={changes.count(0)} slower={slower} "
              f"saved_ms={min(changes)}/{median(changes)}/{max(changes)}")
        for seed, delta in enumerate(changes, 1):
            if delta < 0:
                old, new = group[seed - 1]
                print(f"  slower seed={seed} added_ms={-delta} "
                      f"reattachment_delta_ms={new['joined_ms'] - old['joined_ms']}")
        if example["suppressed"] and not faster:
            raise RuntimeError("suppressed ACK no longer exercises notification recovery")
    print("PASS  400 matched automatic leader-loss pairs with a fixed-time ACK control")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
