"""macOS ping6 fixtures, with no network or serial access."""
import contextlib
import io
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

arrivals = watch["arrival_gaps"]
midnight = """23:59:58.125000 reply icmp_seq=0 hlim=254 time=25 ms
23:59:59.000000 reply icmp_seq=0 hlim=254 time=900 ms (DUP!)
00:00:01.375000 reply icmp_seq=3 hlim=254 time=25 ms
00:00:01.625000 reply icmp_seq=2 hlim=254 time=1275 ms
"""
assert arrivals(midnight, 5) == [(3.25, 0, 3), (0.25, 3, 2)]
assert arrivals(sample, 3) is None
assert arrivals(timed.replace("14:23:02", "14:23:00"), 3) is not None
assert arrivals(timed.replace("14:23:02", "14:22:59"), 3) is None
summary = io.StringIO()
with contextlib.redirect_stdout(summary):
    watch["summarize_gaps"](midnight, {0, 2, 3}, 6)
assert "Longest run of missing probes: 2" in summary.getvalue()
assert "Missing 1..1, next received sequence 2" in summary.getvalue()
assert "Missing 4..5, next received sequence not observed" in summary.getvalue()
assert "3.250s (sequence 0 to 3)" in summary.getvalue()
print("PASS  reply gaps across midnight, reordering, duplicates and trailing outages")
