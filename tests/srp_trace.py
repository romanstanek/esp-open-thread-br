"""Offline checks for tools/srp-trace.py. No simulation rerun, network or hardware."""
import json
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/srp-trace.py"
tool = runpy.run_path(str(TOOL))
analyze_trace = tool["analyze_trace"]
parse_trace = tool["parse_trace"]
load_source = tool["load_source"]
reconstruct_lines = tool["reconstruct_lines"]


PASSING = """\
00:00:00.000 --------------------------------------------------------------------------------------------
00:00:00.000 TestSrpAdvProxyReplacedEntries
00:00:22.000 Register a service and do not invoke the registration request callbacks
00:00:22.000 AdvanceTime for 1.200
00:00:22.111 otPlatDnssdRegisterKey(aRequestId: 1)
00:00:22.111 otPlatDnssdRegisterHost(aRequestId: 2)
00:00:22.111 otPlatDnssdRegisterService(aRequestId: 4)
00:00:23.200 AdvanceTime for 2.000
00:00:23.911 HandleSrpClientCallback() called with error ResponseTimeout
00:00:25.200 Invoke the DNS-SD API callbacks
00:00:25.300 End of TestSrpAdvProxyReplacedEntries
00:00:25.300 --------------------------------------------------------------------------------------------
00:00:25.300 TestSrpAdvProxyPendingNameConflicts
00:00:22.000 AdvanceTime for 1.000
00:00:22.495 otPlatDnssdRegisterKey(aRequestId: 1)
00:00:22.495 otPlatDnssdRegisterHost(aRequestId: 2)
00:00:22.495 otPlatDnssdRegisterService(aRequestId: 4)
00:00:23.130 End of TestSrpAdvProxyPendingNameConflicts
00:00:23.130 --------------------------------------------------------------------------------------------
00:00:23.130 TestSrpAdvProxyDelayedCallback
00:00:22.000 Register a service, invoke the registration callback after some delay
00:00:22.000 AdvanceTime for 1.000
00:00:22.145 otPlatDnssdRegisterKey(aRequestId: 1)
00:00:23.120 End of TestSrpAdvProxyDelayedCallback
All tests passed
"""

RETRY_MISS = """\
00:00:00.000 TestSrpAdvProxyReplacedEntries
00:00:22.000 Register a service and do not invoke the registration request callbacks
00:00:22.000 AdvanceTime for 1.200
00:00:23.187 otPlatDnssdRegisterKey(aRequestId: 1)
00:00:23.187 otPlatDnssdRegisterHost(aRequestId: 2)
00:00:23.187 otPlatDnssdRegisterService(aRequestId: 4)
00:00:23.200 AdvanceTime for 2.000
00:00:24.987 HandleSrpClientCallback() called with error ResponseTimeout
FAILED TestSrpAdvProxyReplacedEntries:1865 - VerifyOrQuit(advProxy->GetCounters().mAdvTotal == 2)
"""

FIRST_MISS = """\
00:00:00.000 TestSrpAdvProxyPendingNameConflicts
00:00:20.000 AdvanceTime for 2.000
00:00:22.000 AdvanceTime for 1.000
   00:00:22.604 [C] BorderRouting-: Failed to send RS 1/3 - Failed
FAILED TestSrpAdvProxyPendingNameConflicts:2989 - VerifyOrQuit(advProxy->GetCounters().mAdvTotal == 1)
"""

TRUNCATED = """\
00:00:00.000 TestSrpAdvProxyReplacedEntries
00:00:22.000 Register a service and do not invoke the registration request callbacks
00:00:22.000 AdvanceTime for 1.200
   00:00:22.639 [C] BorderRouting-: Failed to send RS 1/3 - Failed
"""

SPLIT = """\
00:00:00.000 TestSrpAdvProxyDelayedCallback
00:00:31.320 otPlatDnssdUnregisterHost(aRequestId: 0)
00:00:31.320    ho
FAILED TestSrpAdvProxyReplacedEntries:1865 - VerifyOrQuit(advProxy->GetCounters().mAdvTotal == 2)
stName       : awesomehost
00:00:31.420 End of TestSrpAdvProxyDelayedCallback
00:00:31.420 TestSrpAdvProxyReplacedEntries
00:00:22.000 Register a service and do not invoke the registration request callbacks
00:00:22.000 AdvanceTime for 1.200
00:00:23.187 otPlatDnssdRegisterKey(aRequestId: 1)
00:00:23.200 AdvanceTime for 2.000
00:00:24.987 HandleSrpClientCallback() called with error ResponseTimeout
"""


def scenario(report, name):
    matches = [item for item in report["scenarios"] if item["name"] == name]
    assert matches, name
    return matches[0]


report = analyze_trace(PASSING)
assert report["passed"] and report["complete"] and not report["jitter_measured"]
replaced = scenario(report, "TestSrpAdvProxyReplacedEntries")
assert replaced["first_delay_ms"] == 111
assert replaced["first_margin_ms"] == 1089
assert replaced["timeout_after_first_ms"] == 1800
assert replaced["timeout_matches_min_retry"]
assert replaced["remaining_after_timeout_ms"] == 1289
pending = scenario(report, "TestSrpAdvProxyPendingNameConflicts")
assert pending["first_delay_ms"] == 495 and pending["first_margin_ms"] == 505
delayed = scenario(report, "TestSrpAdvProxyDelayedCallback")
assert delayed["first_delay_ms"] == 145 and delayed["first_within_wait"]
print("PASS  passing waits, first-advertisement margins and 1800 ms client timeout")

report = analyze_trace(RETRY_MISS)
assert not report["passed"]
assert report["assertions"][0]["test"] == "TestSrpAdvProxyReplacedEntries"
assert report["assertions"][0]["line"] == 1865
replaced = scenario(report, "TestSrpAdvProxyReplacedEntries")
assert replaced["first_delay_ms"] == 1187
assert replaced["first_margin_ms"] == 13
assert replaced["first_within_wait"]
assert replaced["exceeds_default_jitter_max"] and replaced["exceeds_reboot_jitter_max"]
assert replaced["timeout_after_first_ms"] == 1800
assert replaced["remaining_after_timeout_ms"] == 213
assert replaced["jitter_evidence"] == "absent"
assert not report["jitter_measured"]
kinds = {item["kind"] for item in report["findings"]}
assert "retry_window_shorter_than_default_jitter_max" in kinds
assert "retry_count_mismatch" in kinds
print("PASS  late first advertisement leaves 213 ms before the retry count check")

report = analyze_trace(FIRST_MISS)
pending = scenario(report, "TestSrpAdvProxyPendingNameConflicts")
assert pending["first_key_ms"] is None
assert pending["first_delay_lower_bound_ms"] == 1000
assert pending["first_check_ms"] == 23000
assert pending["wait_finished_in_trace"] is True
assert pending["exceeds_default_jitter_max"] and pending["exceeds_reboot_jitter_max"]
assert any(item["kind"] == "first_advertisement_missing" for item in report["findings"])
print("PASS  missing first advertisement is bounded by the last captured event")

report = analyze_trace(TRUNCATED)
assert not report["passed"] and not report["complete"]
replaced = scenario(report, "TestSrpAdvProxyReplacedEntries")
assert replaced["first_key_ms"] is None
assert replaced["last_ms"] == 22639
assert replaced["first_delay_lower_bound_ms"] == 639
print("PASS  truncated traces stay incomplete and do not invent a finish time")

lines, failed = reconstruct_lines(SPLIT)
assert failed == [
    "FAILED TestSrpAdvProxyReplacedEntries:1865 - VerifyOrQuit(advProxy->GetCounters().mAdvTotal == 2)"]
assert any(line.endswith("hostName       : awesomehost") for line in lines)
parsed = parse_trace(SPLIT)
assert parsed["assertions"][0]["test"] == "TestSrpAdvProxyReplacedEntries"
assert parsed["tests"][0]["ended"]
report = analyze_trace(SPLIT)
replaced = scenario(report, "TestSrpAdvProxyReplacedEntries")
assert replaced["first_delay_ms"] == 1187
assert replaced["remaining_after_timeout_ms"] == 213
print("PASS  unbuffered assertion lines do not hide later ReplacedEntries timing")

with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "trace.log"
    path.write_text(RETRY_MISS)
    json_run = subprocess.run(
        [sys.executable, str(TOOL), "--json", str(path)], text=True,
        capture_output=True, check=False)
    assert json_run.returncode == 1
    payload = json.loads(json_run.stdout)
    assert payload["scenarios"][0]["remaining_after_timeout_ms"] == 213
    text_run = subprocess.run(
        [sys.executable, str(TOOL), str(path)], text=True,
        capture_output=True, check=False)
    assert text_run.returncode == 1
    assert "jitter_measured no" in text_run.stdout
    assert "remaining_after_timeout_ms=213" in text_run.stdout
print("PASS  CLI reports quantified retry timing and keeps the failure status")

unnamed = analyze_trace(
    "FAILED VerifyDnnsdRequests:414 - VerifyOrQuit(sDnssdRegKeyRequests.GetLength() == aRequestCounts.mKeyReg)\n")
assert not unnamed["passed"] and unnamed["complete"]
assert unnamed["assertions"][0]["line"] == 414
assert unnamed["assertions"][0]["test"] is None
assert unnamed["assertions"][0]["helper"] == "VerifyDnnsdRequests"
assert unnamed["scenarios"] == []
assert not unnamed["jitter_measured"]
print("PASS  assertion-only captures keep the check and do not invent a scenario timeline")

source = load_source()
if source:
    client = source["client"]
    assert client["min_tx_jitter_ms"] == 10
    assert client["max_tx_jitter_default_ms"] == 500
    assert client["max_tx_jitter_reboot_ms"] == 700
    assert client["max_tx_jitter_server_start_ms"] == 10000
    assert client["min_retry_wait_ms"] == 1800
    assert source["waits"]["TestSrpAdvProxyDelayedCallback"]["first_wait_ms"] == 1000
    assert source["waits"]["TestSrpAdvProxyReplacedEntries"]["first_wait_ms"] == 1200
    assert source["waits"]["TestSrpAdvProxyReplacedEntries"]["retry_wait_ms"] == 2000
    assert source["waits"]["TestSrpAdvProxyPendingNameConflicts"]["first_wait_ms"] == 1000
    report = analyze_trace(RETRY_MISS, source)
    assert report["source"]["client"]["max_tx_jitter_default_ms"] == 500
    print("PASS  OpenThread waits and client timers match the lab sources")

for invalid in ("All tests passed\n", PASSING.replace("All tests passed", "All tests passed?"),
                PASSING.replace("End of TestSrpAdvProxyReplacedEntries", "Skipped"),
                PASSING + TRUNCATED):
    assert not analyze_trace(invalid)["passed"]
for wrong in ("FAILED VerifyDnnsdRequests:414 - VerifyOrQuit(false)",
              "FAILED TestSrpAdvProxyReplacedEntries:1866 - VerifyOrQuit(other)"):
    trace = RETRY_MISS.split("FAILED ")[0] + wrong + "\n"
    assert not any(f["kind"] == "retry_count_mismatch" for f in analyze_trace(trace)["findings"])
assert not analyze_trace(TRUNCATED)["findings"]
print("PASS  ambiguous assertions, truncated traces and missing scenario endings fail closed")

request = "00:00:22.004 Requesting max tx jitter 10000 (server start)\n"
draw = "00:00:22.005 Use random tx jitter 111 from [10, 10000]\n"
for logs, expected in [(request, []), (request + draw, [111])]:
    report = analyze_trace(PASSING.replace("00:00:22.111 otPlatDnssdRegisterKey",
                                           logs + "00:00:22.111 otPlatDnssdRegisterKey"))
    assert report["jitter_measured"] == bool(expected)
    assert scenario(report, "TestSrpAdvProxyReplacedEntries")["jitter_draws_ms"] == expected
    assert scenario(report, "TestSrpAdvProxyDelayedCallback")["jitter_draws_ms"] == []
print("PASS  requested jitter limits are distinct from logged client delays")

# DelayedCallback can fail in a shared assertion helper before a key is logged.
# Keep the client's timer separate from observed DNS-SD registration times.
delayed_trace = """\
00:00:00.000 TestSrpAdvProxyDelayedCallback
00:00:22.000 Register a service, invoke the registration callback after some delay
00:00:22.000 [I] SrpClient-----: Use random tx jitter 1157 from [10, 1215]
00:00:22.000 AdvanceTime for 1.000
00:00:22.775 [C] BorderRouting-: Failed to send RS 1/3 - Failed
FAILED VerifyDnnsdRequests:414 - VerifyOrQuit(sDnssdRegKeyRequests.GetLength() == aRequestCounts.mKeyReg)
"""
late = analyze_trace(delayed_trace)
assert tool["initial_overrun"](late) is None  # Unattributed helper assertion.
recorded = FIRST_MISS.replace("00:00:22.000 AdvanceTime",
                              "00:00:22.000 [I] SrpClient-----: Use random tx jitter 1110 from [10, 1172]\n"
                              "00:00:22.000 AdvanceTime")
named = analyze_trace(recorded)
assert tool["initial_overrun"](named) == 1110
with patch.object(subprocess, "run") as run:
    tool["replay_initial"](late, Path("unused"))
    run.assert_not_called()
    run.return_value = subprocess.CompletedProcess([], 0, stdout="controlled send=1110 ms deadline=1000 ms late=1\n")
    try:
        tool["replay_initial"](named, Path("boundary"))
    except ValueError as error:
        assert "controlled startup failed" in str(error)
    else:
        raise AssertionError("accepted incomplete controlled replay")
    run.assert_called_once_with([Path("boundary"), "--first-ms", "1110"], stdout=subprocess.PIPE, text=True)
assert tool["initial_overrun"](dict(named, passed=True)) is None
assert tool["initial_overrun"](dict(named, assertions=named["assertions"] * 2)) is None
assert tool["initial_overrun"](dict(named, scenarios=named["scenarios"] * 2)) is None
for changed in (FIRST_MISS, recorded.replace("1110", "1000"), recorded.replace("1110", "1173"),
                recorded.replace("mAdvTotal", "mOther"), recorded.replace("== 1)", "== 11)")):
    assert tool["initial_overrun"](analyze_trace(changed)) is None
assert not late["passed"] and late["scenarios"][0]["first_key_ms"] is None
assert late["scenarios"][0]["first_jitter_margin_ms"] == -157
assert late["scenarios"][0]["first_delay_lower_bound_ms"] == 775
assert any(f["kind"] == "initial_jitter_exceeds_wait" and f["overrun_ms"] == 157
           for f in late["findings"])
line = delayed_trace.splitlines(keepends=True)[2]
for replacement in ("", line * 2, line.replace("1215", "1156"), line.replace("22.000", "21.999"),
                    line.replace("SrpClient", "Other"), line.replace("1157", "1000")):
    result = analyze_trace(delayed_trace.replace(line, replacement))
    assert tool["initial_overrun"](result) is None
    assert not any(f["kind"] == "initial_jitter_exceeds_wait" for f in result["findings"])
    if "jitter 1000" in replacement:
        assert result["scenarios"][0]["first_jitter_margin_ms"] == 0
    else:
        assert "first_jitter_margin_ms" not in result["scenarios"][0]
pending_trace = FIRST_MISS.replace("00:00:22.000 AdvanceTime", line + "00:00:22.000 AdvanceTime")
assert analyze_trace(pending_trace)["scenarios"][0]["first_jitter_margin_ms"] == -157
assert "first_jitter_margin_ms" not in analyze_trace(delayed_trace.replace("1.000\n", "2.000\n"))["scenarios"][0]
print("PASS  initial SRP jitter compared only with its matching simulated wait")

# The callback comes after the retry draw, at the same simulated timestamp.
timeout_line = "00:00:24.987 HandleSrpClientCallback() called with error ResponseTimeout"
transition = """00:00:24.987 [I] SrpClient-----: Timed out, no response
00:00:24.987 [I] SrpClient-----: State Updating -> ToUpdate
"""
retry_draw = "00:00:24.987 [I] SrpClient-----: Use random tx jitter 263 from [10, 500]\n"
retry_trace = RETRY_MISS.replace(timeout_line, transition + retry_draw + timeout_line)
for delay in (212, 213, 263):
    report = analyze_trace(retry_trace.replace("jitter 263", f"jitter {delay}"))
    info = scenario(report, "TestSrpAdvProxyReplacedEntries")
    assert info["retry_jitter_ms"] == delay and info["retry_jitter_margin_ms"] == 213 - delay
    assert not report["passed"]
    findings = [f for f in report["findings"] if f["kind"] == "retry_jitter_exceeds_wait"]
    assert [f["overrun_ms"] for f in findings] == ([50] if delay > 213 else [])
for changed in (retry_trace.replace(transition, ""), retry_trace.replace(retry_draw, retry_draw * 2),
                retry_trace.replace(retry_draw, retry_draw.replace("24.987", "24.986")),
                retry_trace.replace("jitter 263", "jitter 501"), retry_trace.replace("2.000\n", "2.001\n"),
                retry_trace.replace("24.987", "24.988"), retry_trace.replace("Updating ->", "Pending ->"),
                retry_trace.replace(retry_draw + timeout_line, timeout_line + "\n" + retry_draw)):
    info = scenario(analyze_trace(changed), "TestSrpAdvProxyReplacedEntries")
    assert "retry_jitter_ms" not in info
print("PASS  only a matching logged timeout retry establishes the scheduled retry margin")
