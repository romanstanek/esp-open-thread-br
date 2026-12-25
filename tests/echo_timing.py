"""Replay Nexus ICMP callback ticks through the offline timeout diagnostic."""
from collections import Counter
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from echo_intervals import relative_delay


def check_callbacks(row):
    # Validate the original shared Nexus clock before simulating independent
    # clocks. A late send can otherwise look like a delayed request.
    start, request, reply = (int(row[key]) for key in ("start_ms", "req_ms", "reply_ms"))
    outbound = (request - start) % (1 << 32)
    inbound = (reply - request) % (1 << 32)
    case = row["case"]
    if (not all(0 <= tick < 1 << 32 for tick in (start, request, reply))
            or outbound + inbound > 1500
            or (case == "ok" and outbound + inbound >= 1000)
            or (case == "late_request" and outbound < 1200)
            or (case == "late_reply" and inbound < 1200)):
        raise ValueError(f"unexpected {case} callback timing")


def replay(path):
    by_node = {"A": [], "B": []}
    for line in path.read_text().splitlines():
        if not line.startswith("echo "):
            continue
        row = dict(field.split("=") for field in line.split()[1:])
        by_node[row["from"]].append(row)
    results = {"late_request": [], "late_reply": []}
    for rows in by_node.values():
        if Counter(row["case"] for row in rows) != Counter(
                ok=77, request=1, reply=1, late_request=1, late_reply=1, boundary=1):
            raise ValueError(f"incomplete fault sweep: {path}")
        for i, row in enumerate(rows):
            case = row["case"]
            if case not in results:
                continue
            group = rows[i-1:i+2]
            if len(group) != 3 or group[0]["case"] != "ok" or group[-1]["case"] != "ok":
                raise ValueError(f"missing successful anchors: {path}")
            for sample in group:
                check_callbacks(sample)
            seq = int(row["req_seq"])
            for skew in (0, -100, 100):
                # Change only the clocks exposed to the reader. The second
                # clock crosses uint32 wrap between the surrounding probes.
                request, reply = [], []
                for sample in group:
                    ms = int(sample["req_ms"])
                    # Apply skew to a signed interval even across a native tick wrap.
                    delta = int(sample["reply_ms"]) - int(row["start_ms"])
                    local = (delta + 2**31) % 2**32 - 2**31 - 500
                    request.append((int(sample["req_seq"]), (ms + 713401) & 0xffffffff))
                    reply.append((int(sample["reply_seq"]), (local + round(local * skew / 1000000)) & 0xffffffff))
                result = relative_delay(request, reply, seq, 330)
                if result is None:
                    raise ValueError(f"missing timing: {path}")
                expected = 31200 if case == "late_request" else 30000
                if abs(result["request_offset_ms"] - expected) > 50:
                    raise ValueError(f"unexpected {case} request offset: {path}")
                extra = result["return_excess_ms"]
                if abs(extra - (1200 if case == "late_reply" else 0)) > 50:
                    raise ValueError(f"unexpected {case} return excess {extra} ms: {path}")
                results[case].append(extra)
    return results


if __name__ == "__main__":
    for path in sys.argv[1:]:
        results = replay(Path(path))
        print("PASS  callback clock replay", path, {k: (min(v), max(v)) for k, v in results.items()})
