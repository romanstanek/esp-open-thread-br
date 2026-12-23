"""Synthetic automatic gateway consoles for direct-controller tests."""
from ipaddress import IPv6Network
from pathlib import Path
from runpy import run_path

from matter_grants import window

stats = run_path(str(Path(__file__).with_name("matter_stats.py")))["stats"]


class Gateways:
    def __init__(self, endpoints, port, path=("a", "b")):
        self.endpoints = endpoints
        self.path = path
        self.port = port
        self.calls = []
        self.started = {}
        self.grants = dict.fromkeys("ab", 0)
        self.requests = self.replies = 0
        self.ms = 1000

    def time_ns(self):
        self.ms += 1
        return self.ms * 10**6

    def monotonic_ns(self):
        return self.ms * 10**6

    def exchange(self, r, command):
        self.calls.append((r, command))
        if command == "lab service off":
            self.started.pop(r, None)
            return "manual_service=off\nauto_matter=0"
        if command == "lab stats":
            remaining = 300000 - (self.ms - self.started[r]) if r in self.started else 0
            text = stats(self.grants[r], remaining, 2 if remaining else 0,
                         requests=self.requests if r == self.path[0] else 0,
                         replies=self.replies if r == self.path[1] else 0)
            for net, ip in zip(("fd00:1::/64", "fd00:2::/64"), self.endpoints):
                text = text.replace(net, str(IPv6Network((ip, 64), strict=False)))
            return text
        host, awake, sleepy = self.endpoints
        assert command == f"lab service matter {host} {self.port} {awake} {sleepy}"
        self.started[r] = self.ms
        self.grants[r] += 1
        return "auto_matter=1"

    def run(self, path, rows):
        self.ms = rows[0]["started_ms"] - 30
        with window(path, self.endpoints, self.port, self.exchange, exclusive=lambda: True, clock=self):
            self.requests += sum(row["outbound"]["count"] for row in rows)
            self.replies += sum(row["inbound"]["count"] for row in rows)
            self.ms = rows[-1]["completed_ms"] + 1


def through_lwip(binary, path, events, host, port, *, gateways=("a", "b"), renumber=False):
    """Replay original IPC datagrams through one pinned firmware instance per gateway."""
    import json
    import subprocess

    rows = list(map(json.loads, path.read_text().splitlines()))
    origin = rows[0]["start"][0] // 10**6
    for gateway in "ab":
        # dual starts with an installed policy. Close it before the baseline.
        lines, expected = ["OFF"], ["OFF"]
        if renumber:
            lines.append("RENUMBER")
            expected.append("RENUMBER")
        for index, row in enumerate(rows):
            if index == 6:
                for ms, src, sport, dst, dport, payload in events:
                    if gateways[0 if src == str(host) else 1] != gateway:
                        continue
                    packet = f"{src} {sport} {dst} {dport} {payload}"
                    lines.append(f"{ms - origin} {packet}")
                    expected.append("PASS " + packet)
            if row["router"] != gateway:
                continue
            at = row["start"][0] // 10**6 - origin
            if row["command"] == "lab stats":
                lines.append(f"STATS {at}")
                expected.append(row)
            elif row["command"] == "lab service off":
                lines.append("OFF")
                expected.append("OFF")
            else:
                lines.append(f"GRANT {at} {port}")
                expected.append("GRANTED")
        result = subprocess.run([binary, "dual"], input="\n".join(lines) + "\n", capture_output=True,
                                text=True, check=True, timeout=20)
        output = iter(result.stdout.splitlines())
        for item in expected:
            if isinstance(item, str):
                if next(output) != item:
                    raise ValueError("lwIP did not preserve the expected exchange")
            else:
                # infra_status() is synthetic. lab_stats() comes directly from main/forward.c.
                prefix = item["reply"].split("lab enabled=")[0]
                fields = []
                for line in output:
                    if line == "END":
                        break
                    fields.append(line)
                else:
                    raise ValueError("incomplete firmware statistics")
                item["reply"] = prefix + "\n".join(fields)
        if next(output, None) is not None:
            raise ValueError("unexpected bridge output")
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
