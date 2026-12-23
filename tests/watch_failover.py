"""macOS ping6 fixtures, with no network or serial access."""
import contextlib
import io
import runpy
import subprocess
import tempfile
import json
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
for incomplete in ("", sample.replace("3 packets", "13 packets"),
                   sample.replace("2 packets received", "3 packets received")):
    try:
        replies(incomplete, 3)
    except SystemExit:
        continue
    raise AssertionError("incomplete run counted as complete")
print("PASS  ping6 duplicates, gaps, errors and incomplete runs")

with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("route", 3)):
    assert watch["gateway"]("fd00::1") == ("-", "timeout")
print("PASS  route lookup timeout keeps the probe run alive")

prefix_route = """destination: fd00::
 mask: ffff:ffff:ffff:ffff::
 gateway: fe80::1%en0
 interface: en0
 flags: <UP,GATEWAY,DONE,PRCLONING>
"""
host_route = """destination: fd00::1
 gateway: fe80::1%en0
 interface: en0
 flags: <UP,GATEWAY,HOST,DONE,WASCLONED,IFSCOPE,IFREF>
"""
with patch("subprocess.run") as lookup:
    for text in (prefix_route, host_route):
        lookup.return_value = subprocess.CompletedProcess([], 0, stdout=text)
        assert watch["gateway"]("fd00::1") == ("en0", "fe80::1%en0")
    for text in (prefix_route.replace("fd00::", "default"), prefix_route.replace("ffff:", "", 1),
                 prefix_route.replace("UP,", ""), prefix_route.replace("GATEWAY", "GATEWAY,REJECT"),
                 host_route.replace("UP,", "UP,BLACKHOLE,"), host_route.replace("fd00::1", "fd00::2"),
                 host_route.replace("%en0", "%en1"), host_route + "interface: en0\n"):
        lookup.return_value = subprocess.CompletedProcess([], 0, stdout=text)
        assert watch["gateway"]("fd00::1") == ("-", "unusable")
    lookup.return_value = subprocess.CompletedProcess([], 1, stdout=host_route)
    assert watch["gateway"]("fd00::1") == ("-", "missing")
print("PASS  macOS prefix and cached host routes reject discard, fallback and wrong-scope lookups")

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


def invoke(*args):
    with patch("sys.argv", ["watch-failover.py", *args]), contextlib.redirect_stdout(io.StringIO()) as buf:
        result = watch["main"]()
        return result, buf.getvalue()


with patch("subprocess.run") as lookup, patch("subprocess.Popen", side_effect=AssertionError), patch("time.sleep"):
    args = ("fd00::1", "--observe-pair", "fd00::2", "--count", "3")
    second = host_route.replace("fd00::1", "fd00::2")
    moved = prefix_route.replace("fe80::1", "fe80::2")
    lookup.side_effect = [subprocess.CompletedProcess([], 0, stdout=text)
                          for text in (prefix_route, second, moved, second, moved, moved)]
    status, output = invoke(*args)
    review = json.loads(output)
    assert status == 0 and review["diagnostic_only"] and review["split_samples"] == 1
    assert [c["gateways"] for c in review["changes"]] == [[1, 1], [2, 1], [2, 2]]
    assert review["lookups"]["host"] == 2 and review["lookups"]["prefix"] == 4
    assert "fe80" not in output and "fd00" not in output and "en0" not in output
    assert all(call.args[0][:4] == ["route", "-n", "get", "-inet6"] for call in lookup.call_args_list)
    lookup.side_effect = [subprocess.TimeoutExpired("route", 3),
                          subprocess.CompletedProcess([], 0, stdout=second.replace("en0", "en1"))]
    with patch("time.monotonic", side_effect=[0, 0, 3.1, 3.1, 3.1, 3.1]):
        status, output = invoke(*args)
    review = json.loads(output)
    assert status == 1 and review["skipped"] == 2 and review["changes"][0]["gateways"] == [None, None]
    assert review["lookups"]["timeout"] == review["lookups"]["wrong_interface"] == 1
    for bad in ("fd00::1", "fd01::2", "fd00::2%en0"):
        with contextlib.redirect_stderr(io.StringIO()):
            try:
                invoke("fd00::1", "--observe-pair", bad)
            except SystemExit as exc:
                assert exc.code == 2
            else:
                raise AssertionError("accepted invalid route pair")
print("PASS  passive pair monitoring labels route changes and missed polls without sending probes")


with tempfile.TemporaryDirectory() as tmp:
    dest = Path(tmp) / "private" / "run"
    live = ("fd00::1", "--count", "3", "--payload", "1232", "--capture", str(dest))
    header = "PING6(1280=40+8+1232 bytes) fd11::1 --> fd00::1\n"
    with patch("subprocess.run") as lookup, patch("subprocess.Popen") as launch, patch("time.sleep"):
        lookup.return_value = subprocess.CompletedProcess([], 0, stdout=prefix_route)

        def sender(cmd, stdout, **kwargs):
            stdout.write(header + sample.replace("16 bytes", "1240 bytes"))
            child = launch.return_value
            child.__enter__.return_value.poll.side_effect = [None, 0, 0]
            return child

        launch.side_effect = sender
        status, original = invoke(*live)
        assert status == 1 and "route en0 fe80::1%en0" in original
        assert dest.stat().st_mode & 0o077 == 0
        assert json.loads((dest / "trial.json").read_text())["payload"] == 1232
        with contextlib.redirect_stderr(io.StringIO()):
            try:
                invoke(*live)
            except SystemExit as exc:
                assert exc.code == 2
            else:
                raise AssertionError("reused an existing capture")
        assert launch.call_count == 1
    with patch("subprocess.run", side_effect=AssertionError), patch("subprocess.Popen", side_effect=AssertionError):
        assert invoke("--replay", str(dest)) == (status, original)
        (dest / "ping.log").write_text(header + timed.replace("16 bytes", "1240 bytes")
                                       + "3 packets transmitted, 3 packets received\n")
        assert invoke("--replay", str(dest))[0] == 0
        clean = header + "".join(
            f"12:34:0{i}.000000 1240 bytes from FD00:0:0:0:0:0:0:1, icmp_seq={i} hlim=254 time=20 ms\n"
            for i in range(3)) + "3 packets transmitted, 3 packets received\n"
        (dest / "ping.log").write_text(clean)
        assert invoke("--replay", str(dest), "--require-timely")[0] == 0
        for bad in (clean.replace(header, ""), header + clean, clean.replace("--> fd00::1", "--> fd00::2"),
                    clean.replace("1280=40+8+1232", "56=40+8+8"), clean.replace("1240 bytes", "16 bytes", 1),
                    clean.replace("FD00:", "FD01:", 1), clean.replace("FD00:", "PRIVATE:", 1)):
            (dest / "ping.log").write_text(bad)
            try:
                invoke("--replay", str(dest), "--require-timely")
            except SystemExit as exc:
                assert "ping6 peer or payload mismatch" in str(exc) and "PRIVATE" not in str(exc)
            else:
                raise AssertionError("accepted unrelated full-size probe evidence")
        (dest / "ping.log").write_text(header + timed.replace("16 bytes", "1240 bytes"))
        for expected in ("Incomplete probe run", "Invalid trial capture"):
            try:
                invoke("--replay", str(dest))
            except SystemExit as exc:
                assert expected in str(exc)
            else:
                raise AssertionError("accepted broken capture")
            (dest / "trial.json").write_text('{"count":false}')
print("PASS  private capture, overwrite refusal, offline replay, loss and incomplete trials")

# The probe sent at promotion returns after the next probe. A later
# duplicate must not replace a missing first RTT or change the peak.
phases = """reply icmp_seq=0 hlim=63 time=14.50 ms
reply icmp_seq=1 hlim=63 time=12 ms
reply icmp_seq=4 hlim=63 time=34 ms
reply icmp_seq=6 hlim=63 time=2 ms
reply icmp_seq=5 hlim=63 time=1497 ms
reply icmp_seq=7 hlim=63
reply icmp_seq=7 hlim=63 time=2000 ms (DUP!)
reply icmp_seq=8 hlim=63 time=999.99 ms
10 packets transmitted, 7 packets received
"""
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp)
    (path / "trial.json").write_text('{"count":10}')
    (path / "routes.log").write_text("2.01s route - timeout\n4.02s route en0 fe80::2%en0\n")
    (path / "ping.log").write_text(phases)
    with patch("subprocess.run", side_effect=AssertionError), patch("subprocess.Popen", side_effect=AssertionError):
        args = ("--replay", tmp, "--windows")
        status, result = invoke(*args, "2", "4", "5", "8")
        assert status == 1
        assert "baseline seq=0..1 replies=2/2 missing=0" in result
        assert "gateway seq=2..3 replies=0/2 missing=2 late=0 untimed=0 max_rtt_ms=unknown" in result
        assert "between seq=4..4 replies=1/1" in result
        assert "election seq=5..7 replies=3/3 missing=0 late=1 untimed=1 max_rtt_ms=1497.000" in result
        assert "after seq=8..9 replies=1/2 missing=1 late=0" in result
        assert "between seq=" not in invoke(*args, "2", "4", "4", "8")[1]
        # Fast recovery between sends cannot establish zero loss or latency.
        status, result = invoke(*args, "2", "2", "5", "5")
        assert status == 1
        assert "gateway no probes sent" in result and "election no probes sent" in result
        assert "after seq=5..9 replies=4/5" in result
        for cuts in ("0 4 5 8", "3 2 5 8", "2 6 5 8", "2 4 5 4", "2 4 5 10"):
            try:
                invoke(*args, *cuts.split())
            except SystemExit as error:
                assert "Expected" in str(error)
            else:
                raise AssertionError("accepted invalid phase boundaries")
        (path / "ping.log").write_text(phases * 2)
        try:
            invoke(*args, "2", "4", "5", "8")
        except SystemExit as error:
            assert "Incomplete probe run" in str(error)
        else:
            raise AssertionError("accepted concatenated probe trials")
print("PASS  gateway and election windows, untimed duplicates, later loss and mixed runs")

with tempfile.TemporaryDirectory() as tmp, patch("subprocess.run", side_effect=AssertionError), \
        patch("subprocess.Popen", side_effect=AssertionError):
    path = Path(tmp)
    (path / "trial.json").write_text('{"count": 2}')
    (path / "routes.log").write_text("")
    clean = ("reply icmp_seq=0 hlim=63 time=999.9 ms\n"
             "reply icmp_seq=1 hlim=63 time=32 ms\n"
             "2 packets transmitted, 2 packets received\n")
    for trial in (clean, clean.replace("999.9", "1000"), clean.replace(" time=32 ms", ""),
                  clean + "reply icmp_seq=0 hlim=63 time=10 ms\n",
                  clean.replace("received", "received, +1 duplicates"),
                  clean.replace(", 2 packets received", ""),
                  clean.replace("32 ms", "32 ms (DUP!)")):
        (path / "ping.log").write_text(trial)
        assert invoke("--replay", tmp)[0] == 0
        status, out = invoke("--replay", tmp, "--require-timely")
        assert status == (0 if trial == clean else 1)
        assert ("Timely replies PASS" in out) == (trial == clean)
print("PASS  optional timely replay rejects late, untimed, duplicate and incomplete evidence")

# Gateway loss is expected. Consecutive misses are counted inside each
# observed phase, so an election run cannot hide inside the handoff gap.
election_loss = """reply icmp_seq=0 hlim=63 time=14.50 ms
reply icmp_seq=1 hlim=63 time=12 ms
reply icmp_seq=4 hlim=63 time=34 ms
reply icmp_seq=8 hlim=63 time=22 ms
reply icmp_seq=9 hlim=63 time=18 ms
10 packets transmitted, 5 packets received
"""
with tempfile.TemporaryDirectory() as tmp, patch("subprocess.run", side_effect=AssertionError), \
        patch("subprocess.Popen", side_effect=AssertionError):
    path = Path(tmp)
    (path / "trial.json").write_text('{"count":10}')
    (path / "routes.log").write_text("2.01s route - timeout\n")
    (path / "ping.log").write_text(phases)
    windows = ("--replay", tmp, "--windows", "2", "4", "5", "8")
    status, result = invoke(*windows)
    assert status == 1
    assert "consecutive_misses=" not in result
    status, result = invoke(*windows, "--max-consecutive-misses", "0", "2", "0", "0", "1")
    assert status == 0
    assert "baseline consecutive_misses=0 limit=0 PASS" in result
    assert "gateway consecutive_misses=2 limit=2 PASS" in result
    assert "between consecutive_misses=0 limit=0 PASS" in result
    assert "election consecutive_misses=0 limit=0 PASS" in result
    assert "after consecutive_misses=1 limit=1 PASS" in result
    status, result = invoke(*windows, "--max-consecutive-misses", "0", "1", "0", "0", "1")
    assert status == 1 and "gateway consecutive_misses=2 limit=1 FAIL" in result
    (path / "ping.log").write_text(election_loss)
    # Sequences 5-7 are missing together. Isolated later loss is a separate run.
    status, result = invoke(*windows, "--max-consecutive-misses", "0", "2", "0", "3", "0")
    assert status == 0 and "election consecutive_misses=3 limit=3 PASS" in result
    status, result = invoke(*windows, "--max-consecutive-misses", "0", "2", "0", "2", "0")
    assert status == 1 and "election consecutive_misses=3 limit=2 FAIL" in result
    # A miss that starts before election stays split at the explicit boundary.
    split = election_loss.replace("reply icmp_seq=4 hlim=63 time=34 ms\n", "")
    (path / "ping.log").write_text(split.replace("5 packets received", "4 packets received"))
    status, result = invoke(*windows, "--max-consecutive-misses", "0", "2", "1", "3", "0")
    assert status == 0
    assert "between consecutive_misses=1 limit=1 PASS" in result
    assert "election consecutive_misses=3 limit=3 PASS" in result
    (path / "ping.log").write_text(phases)
    try:
        invoke("--replay", tmp, "--max-consecutive-misses", "0", "2", "0", "0", "1")
    except SystemExit as error:
        assert error.code == 2
    else:
        raise AssertionError("accepted consecutive miss limits without windows")
    try:
        invoke(*windows, "--max-consecutive-misses", "0", "2", "0", "0", "-1")
    except SystemExit as error:
        assert "non-negative" in str(error)
    else:
        raise AssertionError("accepted a negative consecutive miss limit")
    try:
        invoke("--replay", tmp, "--windows", "2", "2", "5", "5",
               "--max-consecutive-misses", "0", "0", "0", "0", "0")
    except SystemExit as error:
        assert "Ambiguous phase" in str(error) and "no probes sent" in str(error)
    else:
        raise AssertionError("accepted an empty observed phase")
    try:
        invoke("fd00::1", "--max-consecutive-misses", "0", "0", "0", "0", "0")
    except SystemExit as error:
        assert error.code == 2
    else:
        raise AssertionError("accepted consecutive miss limits on a live trial")
    (path / "ping.log").write_text(phases.replace("10 packets transmitted", "20 packets transmitted"))
    try:
        invoke(*windows, "--max-consecutive-misses", "0", "2", "0", "0", "1")
    except SystemExit as error:
        assert "Incomplete probe run" in str(error)
    else:
        raise AssertionError("enforced limits on an incomplete trial")
print("PASS  optional per-phase consecutive miss limits, election runs and ambiguous inputs")
