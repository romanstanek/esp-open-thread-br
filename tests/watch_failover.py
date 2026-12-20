"""macOS ping6 fixtures, with no network or serial access."""
import runpy
import subprocess
from unittest.mock import patch
from pathlib import Path

watch = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/watch-failover.py"))
gaps = watch["gaps"]
replies = watch["replies"]

assert gaps(set(), 4) == [(0, 3)]
assert gaps({0, 1}, 2) == []
assert gaps({1, 4, 5}, 7) == [(0, 0), (2, 3), (6, 6)]
sample = """16 bytes from fd00::1, icmp_seq=0 hlim=254 time=30.1 ms
16 bytes from fd00::1, icmp_seq=0 hlim=254 time=31.2 ms (DUP!)
From fe80::1 icmp_seq=1 Destination unreachable
16 bytes from fd00::1, icmp_seq=2 hlim=254 time=14.5 ms
3 packets transmitted, 2 packets received, +1 duplicates
"""
assert replies(sample, 3) == {0, 2}
for incomplete in ("", sample.replace("3 packets", "13 packets")):
    try:
        replies(incomplete, 3)
    except SystemExit:
        continue
    raise AssertionError("incomplete run counted as complete")
print("PASS  ping6 duplicates, gaps, errors and incomplete runs")

with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("route", 3)):
    assert watch["gateway"]("fd00::1") == ("-", "timeout")
print("PASS  route lookup timeout keeps the probe run alive")

timed = """14:23:00.000100 16 bytes from fd00::1, icmp_seq=0 hlim=254 time=33.1 ms
14:23:01.000100 16 bytes from fd00::1, icmp_seq=0 hlim=254 time=1033.1 ms (DUP!)
14:23:02.000100 16 bytes from fd00::1, icmp_seq=1 hlim=254 time=1000.0 ms
14:23:03.000100 16 bytes from fd00::1, icmp_seq=2 hlim=254 time=1722.2 ms
"""
assert watch["slow_replies"](timed, 3) == {1: 1000.0, 2: 1722.2}
print("PASS  distinguish late replies from loss and duplicates")
