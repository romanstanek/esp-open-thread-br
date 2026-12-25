"""Mutate simulated equal-preference restoration taps without changing trial counts."""
import argparse
from pathlib import Path

from paired_mtu import capture, parse


def field(line, index, value):
    words = line.split()
    words[index] = str(value)
    return " ".join(words)


def controls(build, delay, order):
    lines = capture(build, 1, order, delay, "stop")
    parse(lines, delay, "stop")
    taps = {}
    for i, line in enumerate(lines):
        if line.startswith("tap "):
            ip = bytes.fromhex(line.split()[-1])
            if ip[40] in (128, 129):
                taps[ip[40], int.from_bytes(ip[46:48], "big")] = i
    _, _, a, b = next(line.split() for line in lines if line.startswith("nodes "))
    row = next(i for i, line in enumerate(lines) if line.startswith("mtu phase=restored seq=0 "))
    req = taps[128, 25]
    first = taps[129, 25]
    second = taps[129, 28 if delay == 3000 else 26]
    # Give the first restored pair distinct, legal return paths, then swap
    # the tap sources alone. Aggregate gateway totals cannot detect this.
    lines[first] = field(lines[first], 2, a)
    lines[second] = field(lines[second], 2, b)
    lines[row] = field(lines[row], -1, "returns=AB")
    parse(lines, delay, "stop")

    def reject(name, edits):
        changed = lines.copy()
        for i, line in edits.items():
            changed[i] = line
        try:
            parse(changed, delay, "stop")
        except ValueError:
            return
        raise AssertionError(f"accepted {name} at delay {delay} for {order}")

    reject("swapped exits", {first: field(lines[first], 2, b), second: field(lines[second], 2, a)})
    reject("wrong summary", {row: field(lines[row], -1, "returns=BA")})
    reject("wrong ingress", {req: field(lines[req], 3, b)})
    reject("wrong reply destination", {first: field(lines[first], 3, b)})
    reject("wrong RTT", {first: field(lines[first], 1, int(lines[first].split()[1]) + 1)})
    reject("wrong launch", {req: field(lines[req], 1, int(lines[req].split()[1]) + 1)})
    reject("missing reply", {first: ""})
    reject("missing request", {req: ""})
    reject("duplicated reply", {second: lines[first]})
    reject("corrupt payload", {first: lines[first][:-1] + ("0" if lines[first][-1] != "0" else "1")})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    args = parser.parse_args()
    for offset in (5, 68, 3000):
        for peer_order in ("x-first", "y-first"):
            controls(args.build, offset, peer_order)
    print("PASS  paired MTU tap controls, both peer orders and three offsets")
