"""Exercise the offline analyzer with real lab_health() mock output."""
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile

SCRIPT = Path(__file__).resolve().parents[1] / "tools/endurance.py"
summarize = runpy.run_path(str(SCRIPT))["summarize"]
raw = Path(sys.argv[1]).read_text()
lines = raw.splitlines(keepends=True)
assert len(lines) == 18
first, middle, last = ("".join(lines[i:i + 6]) for i in (0, 6, 12))


def scan(text, span=1200, gap=900):
    return summarize(text.splitlines(), span, gap)


def stamp(t):
    uptime = f"{t//86400}d{t//3600%24:02}h{t//60%60:02}m{t%60:02}s"
    return first.replace("3600 uptime=0d01h00m00s", f"{t} uptime={uptime}").replace("sample_s=3600", f"sample_s={t}")


def cli(text, code, *options):
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "capture"
        log.write_bytes(text.replace("\n", "\r\n").encode())
        p = subprocess.run([sys.executable, str(SCRIPT), str(log), *options],
                           text=True, capture_output=True)
        assert p.returncode == code, p.stderr
        assert "PRIVATE" not in p.stdout + p.stderr
        if code == 2:
            assert not p.stdout and "Traceback" not in p.stderr
            return
        assert not p.stderr
        return json.loads(p.stdout)


digest = "app_elf_sha256=" + "a" * 64 + "\n"
clean = cli(digest + "PRIVATE noise\n" + raw + digest, 0, "--min-span-s", "1200")
assert clean["queue_buffer_peaks"]["6lo_tx_mb"] == 3
assert clean["samples"] == 3 and clean["longest_run_s"] == 1200
assert clean["segments"][0]["counter_delta"]["ip_tx_ok"] == 20
assert clean["minima"]["stack_tcpip"] == 1620 and clean["roles"] == {"leader": 3}
assert clean["task_profile"] == "w5500"
mac = clean["segments"][0]["mac_delta"]
assert mac == dict(mac_tx=40, mac_rx=36, mac_ack_req=32, mac_acked=30, mac_direct_exp=0,
                   mac_indirect_exp=0, mac_cca=0, mac_abort=0, mac_busy=0, mac_dup=0, mac_fcs=0,
                   mac_unknown=0, mac_sec=0)
radio_block = " rcp_timeout=0 rcp_reset=0 rcp_restore=0 spinel_parse=0"
zeros = dict(rcp_timeout=0, rcp_reset=0, rcp_restore=0, spinel_parse=0)
assert clean["rcp_samples"] == 3 and clean["rcp_intervals_observed"] == 2
assert clean["segments"][0]["rcp_start"] == clean["segments"][0]["rcp_delta"] == zeros
def with_echo(text, req, reply):
    return text.replace(radio_block, radio_block + f" echo32_req={req} echo32_reply={reply}")


def echo_changes(text):
    changes = []
    summarize(text.splitlines(), 1200, 900, echo_intervals=changes)
    return changes


one, two, three = with_echo(first, 0, 0), with_echo(middle, 10, 9), with_echo(last, 20, 19)
assert echo_changes(Path(sys.argv[4]).read_text()) == [
    dict(echo32_req=20, echo32_reply=19), dict(echo32_req=20, echo32_reply=20)]
observed = Path(sys.argv[4]).read_text()
snapshots = runpy.run_path(str(SCRIPT))["snapshots"]
records = list(snapshots(observed.splitlines()))
assert [s["router_events"] for s in records] == [0, 1, 2]
assert records[-1]["router_log"] == ["+0a0036f268", "-0a00401a28"]
assert records[0]["echo_history"] == {"req_seq": [], "reply_seq": []}
assert records[1]["echo_history"]["req_seq"] == list(range(5, 37, 2))
assert records[1]["echo_history"]["reply_seq"] == list(range(6, 38, 2))
assert records[0]["echo_times"] == {"req_ms": [], "reply_ms": []}
for sample, first_ms in zip(records[1:], (3721000, 4321000)):
    times = [first_ms + i * 30000 for i in range(16)]
    assert sample["echo_times"] == dict(req_ms=times, reply_ms=[t + 50 for t in times])
for bad in ("", " req_seq=-", " req_seq=0000 reply_seq=-", " req_seq=- reply_seq=x", " reply_seq=- req_seq=-"):
    cli(observed.replace(" req_seq=- reply_seq=-", bad, 1), 2)

# Exercise both the sequence-only image and timed rings at their capacity.
legacy_history = re.sub(r" req_ms=\S+ reply_ms=\S+ router_events=\S+ router_log=\S+"
                        r"(?: echo32_attempts=\S+ echo32_outcomes=\S+)?", "", observed)
assert all("echo_times" not in s for s in snapshots(legacy_history.splitlines()))
assert echo_changes(observed) == echo_changes(legacy_history)
cli(observed.replace(" req_ms=- reply_ms=-", "", 1), 2)
cli(observed.replace(" req_ms=- reply_ms=-", " req_ms=00000000 reply_ms=-", 1), 2)
cli(re.sub(r"( req_ms=[0-9a-f]+)", r"\g<1>00000010", observed, count=1), 2)

# Independent request/reply counts, including a uint32 millisecond wrap.
seqs = " req_seq=fffe0000 reply_seq=ffff"
times = " req_ms=ffffffff00000000 reply_ms=000000ab"
partial = with_echo(first, 2, 1).replace(" sample_s=", seqs + times + " sample_s=")
assert next(snapshots(partial.splitlines()))["echo_times"] == dict(req_ms=[0xffffffff, 0], reply_ms=[171])
for value in (times, seqs + " req_ms=ffffffff00000000", seqs + times + times,
              seqs + " reply_ms=000000ab req_ms=ffffffff00000000", times + seqs,
              seqs + times.replace("ab", "AB"), seqs + times.replace("ab", "a"),
              seqs + times.replace("ab", "ag"), seqs + times.replace("000000ab", "-"),
              seqs + times.replace("ffffffff", ""), seqs + times.replace("000000ab", "000000ab000000cd")):
    cli(partial.replace(seqs + times, value), 2)
print("PASS  echo callback timestamps require matched sequences, widths, counts and stable format")
assert echo_changes(one + two + three) == [dict(echo32_req=10, echo32_reply=9), dict(echo32_req=10, echo32_reply=10)]
assert echo_changes(raw) == [None, None]
assert echo_changes(one + three) == [None]
assert echo_changes(two + with_echo(last, 20, 0)) == [None]
assert echo_changes(three + one) == [None]
for bad in ("", " echo32_req=0", " echo32_reply=0 echo32_req=0", " echo32_req=0 echo32_reply=4294967296"):
    cli(one + two.replace(" echo32_req=10 echo32_reply=9", bad) + three, 2)
print("PASS  local echo counts remain unknown across gaps, legacy rows, decreases and resets")
legacy = raw.replace(radio_block, "")
old = scan(legacy)
assert old["rcp_samples"] == old["rcp_intervals_observed"] == 0 and not old["issues"]
assert old["segments"][0]["rcp_delta"] is None and old["segments"][0]["mac_delta"] == mac
for key in zeros:
    changed = (middle + last).replace(key + "=0", key + "=2")
    observed = scan(first + changed)
    assert observed["first_issue_sample"] == {key + "_increased": 2}
    assert observed["segments"][0]["rcp_delta"] == dict(zeros, **{key: 2})
    for bad in ("-1", "4294967296", "PRIVATE"):
        cli(raw.replace(key + "=0", key + "=" + bad, 1), 2)
for bad in ("", radio_block * 2, radio_block.replace(" rcp_reset=0", ""),
            radio_block.replace("rcp_reset", "rcp_timeout"), radio_block.replace("rcp_timeout=0 rcp_reset=0", "rcp_reset=0 rcp_timeout=0")):
    cli(first + middle.replace(radio_block, bad) + last, 2)
cli(legacy + raw, 2)
high = raw.replace("rcp_restore=0", "rcp_restore=4294967295")
assert not scan(high)["issues"] and scan(high)["segments"][0]["rcp_start"]["rcp_restore"] == 4294967295
decreased = scan(first.replace("rcp_restore=0", "rcp_restore=4294967295") + middle + last)
assert decreased["issues"] == {"rcp_counter_decrease": 1}
assert decreased["rcp_intervals_observed"] == 1 and decreased["segments"][0]["rcp_delta"] is None
assert scan(high + raw)["issues"] == {"boot_discontinuity": 1}
print("PASS  Spinel coverage, failure deltas, boot boundaries and legacy counter formats")
mac_pattern = r" mac_tx=.*?(?= rcp_timeout=| sample_s=)"
extra = " mac_unknown=8 mac_sec=9"
assert raw.count(" mac_fcs=7" + extra) == 3
classic = raw.replace(extra, "")
classic_mac = {k: v for k, v in mac.items() if k not in ("mac_unknown", "mac_sec")}
for text, extended, expected in ((raw, True, mac), (classic, False, classic_mac)):
    changes = []
    checked = summarize(text.splitlines(), 1200, 900, expected_mac_extra=extended, mac_intervals=changes)
    assert checked["segments"][0]["mac_delta"] == expected
    assert len(changes) == 2 and all(change.keys() == expected.keys() for change in changes)
    try:
        summarize(text.splitlines(), 1200, 900, expected_mac_extra=not extended)
    except ValueError as error:
        assert "MAC counters disagree with image" in str(error)
    else:
        raise AssertionError("accepted wrong MAC layout")
changed = first + middle.replace(extra, " mac_unknown=10 mac_sec=10") + last.replace(
    extra, " mac_unknown=11 mac_sec=15")
changes = []
checked = summarize(changed.splitlines(), 1200, 900, mac_intervals=changes)
assert not checked["issues"] and checked["segments"][0]["mac_delta"] == dict(mac, mac_unknown=3, mac_sec=6)
assert [(d["mac_unknown"], d["mac_sec"]) for d in changes] == [(2, 1), (1, 5)]
for key in ("mac_unknown", "mac_sec"):
    reset = re.sub(key + r"=\d+", key + "=0", middle)
    changes = []
    checked = summarize((first + reset + last).splitlines(), 1200, 900, mac_intervals=changes)
    assert changes[0] is None and changes[1][key] > 0
    assert not checked["issues"] and checked["segments"][0]["mac_delta"] is None
for malformed in ("", " mac_unknown=8", " mac_sec=9", " mac_sec=9 mac_unknown=8", extra * 2,
                  " mac_unknown=-1 mac_sec=9", " mac_unknown=8 mac_sec=4294967296"):
    cli(raw.replace(extra, malformed, 1), 2)
missing = re.sub(mac_pattern, " mac_counters=unavailable", middle)
cli(first + missing + last.replace(extra, ""), 2)
assert summarize((missing + last).splitlines(), 600, 900, expected_mac_extra=True)["segments"][0]["mac_delta"] is None
legacy_mac = re.sub(mac_pattern, "", legacy)
assert scan(legacy_mac)["segments"][0]["mac_delta"] is None
try:
    summarize(legacy_mac.splitlines(), 1200, 900, expected_mac_extra=True)
except ValueError as error:
    assert "MAC counters disagree with image" in str(error)
else:
    raise AssertionError("accepted omitted MAC section for extended image")
assert scan(first + last)["segments"][0]["mac_delta"] is None
for change in (re.sub(mac_pattern, " mac_counters=unavailable", middle),
               middle.replace("mac_tx=240", "mac_tx=12"),
               middle.replace("mac_tx=240", "mac_tx=235"),
               middle.replace("mac_acked=185", "mac_acked=187")):
    partial = scan(first + change + last)
    assert not partial["issues"] and partial["segments"][0]["mac_delta"] is None
    assert partial["segments"][0]["complete_ot_s"] == 1200
for malformed in ("", " mac_counters=unknown", " mac_tx=1", " mac_tx=1 mac_tx=1"):
    cli(re.sub(mac_pattern, malformed, raw, count=1), 2)
for token in ("mac_tx=-1", "mac_tx=4294967296", "mac_rx=220", "mac_tx=220 mac_busy=0"):
    cli(raw.replace("mac_tx=220", token, 1), 2)
print("PASS  MAC deltas preserve legacy logs and distinguish unavailable intervals from zero")
mp10 = raw.replace("w5500_tsk", "ch390_tsk")
assert cli(mp10, 0, "--min-span-s", "1200")["task_profile"] == "ch390"
cli(raw + mp10, 2)
p4 = Path(sys.argv[2]).read_text()
usb = cli(p4, 0, "--min-span-s", "1200")
assert usb["task_profile"] == "p4-usb" and usb["samples"] == 3
p4_first, p4_mid, p4_last = ("health uptime_s=" + part for part in p4.split("health uptime_s=")[1:])
usb_counters = ("usb_disconnects usb_errors usb_overflows usb_tx_failures usb_attempts "
                "usb_reopens usb_restore_requests").split()
usb_block = " usb_ready=1 usb_fault=0 usb_halted=0" + "".join(" " + key + "=0" for key in usb_counters)
assert p4.count(usb_block) == usb["usb_samples"] == 3 and usb["usb_intervals_observed"] == 2
assert usb["segments"][0]["usb_delta"] == dict.fromkeys(usb_counters, 0)
legacy_p4 = scan(p4.replace(usb_block, ""))
assert not legacy_p4["issues"] and not legacy_p4["usb_samples"] and not legacy_p4["usb_intervals_observed"]
assert legacy_p4["segments"][0]["usb_delta"] is None
for key in usb_counters:
    changed = (p4_mid + p4_last).replace(key + "=0", key + "=1")
    detected = scan(p4_first + changed)
    assert detected["first_issue_sample"] == {key + "_increased": 2}
    assert detected["segments"][0]["usb_delta"][key] == 1
    decreased = scan(p4_first.replace(key + "=0", key + "=1") + p4_mid + p4_last)
    assert decreased["issues"] == {"usb_counter_decrease": 1}
    assert decreased["usb_intervals_observed"] == 1 and decreased["segments"][0]["usb_delta"] is None
for key, expected, issue in (("usb_ready", 1, "usb_not_ready"), ("usb_fault", 0, "usb_fault"),
                             ("usb_halted", 0, "usb_halted")):
    sample = p4_mid.replace(f"{key}={expected}", f"{key}={1-expected}")
    assert scan(p4_first + sample + p4_last)["first_issue_sample"] == {issue: 2}
for bad in ("", usb_block * 2, usb_block.replace("usb_ready=1", "usb_ready=2"),
            usb_block.replace("usb_errors=0", "usb_errors=4294967296"), usb_block.replace(" usb_fault=0", "")):
    cli(p4.replace(usb_block, bad, 1), 2)
cli(raw.replace("alloc_blocks=245", "alloc_blocks=245" + usb_block), 2)
assert scan(p4_first + p4_last)["segments"][0]["usb_delta"] is None
print("PASS  P4 USB faults, inactive link, silent recovery, counter resets and legacy coverage")
for task, value in (("emac_rx", 3100), ("usb_events", 2900), ("USB-CDC", 2200)):
    assert usb["minima"]["stack_" + task] == value
    item = f"{task}={value}"
    assert scan(p4.replace(item, f"{task}=inactive", 1))["issues"] == {"missing_stack": 1}
    assert scan(p4_first + p4_mid + p4_last.replace(item, f"{task}=511"))["issues"] == {"low_stack": 1}
    cli(p4.replace(item, "", 1), 2)
cli(raw + p4, 2)
cli(p4 + raw, 2)
print("PASS  P4 USB and EMAC stack minima, inactive tasks and mixed-profile rejection")
recovery = Path(sys.argv[3]).read_text()
watch = cli(recovery, 0, "--min-span-s", "1200")
assert watch["task_profile"] == "p4-recovery" and watch["samples"] == 3
assert watch["minima"]["stack_usb_watch"] == 1560 and "stack_usb_watch" not in usb["minima"]
assert scan(recovery.replace("usb_watch=1560", "usb_watch=inactive", 1))["issues"] == {"missing_stack": 1}
assert scan(recovery.replace("usb_watch=1560", "usb_watch=511"))["issues"] == {"low_stack": 3}
cli(recovery.replace(" esp_timer=2704 usb_watch=1560", " usb_watch=1560 esp_timer=2704"), 2)
cli(recovery.replace(" usb_watch=1560", "", 1), 2)
cli(recovery + p4, 2)
cli(p4 + recovery, 2)
print("PASS  P4 recovery supervisor stack minima, missing tasks and strict profile separation")
assert cli(raw, 1)["issues"] == {"insufficient_span": 1}
for hours in (48, 168):
    span = hours * 3600
    # Begin beyond UINT32 milliseconds and cross several day boundaries.
    series = "".join(stamp(5000000 + t) for t in range(0, span + 1, 900))
    report = scan(series, span)
    assert report["samples"] == 1 + span // 900 and not report["issues"]
    assert scan(series, span + 1)["issues"] == {"insufficient_span": 1}
    # Continuous timestamps alone are insufficient for an active traffic run.
    workload = "".join(stamp(5000000 + i * 900).replace("ip_tx_ok=120", f"ip_tx_ok={120+i}")
                       .replace("ip_rx_ok=118", f"ip_rx_ok={118+i}") for i in range(span // 900 + 1))
    options = ("--min-span-s", str(span), "--expected-elf", "a" * 64, "--require-ip-progress")
    assert cli(digest + workload + digest, 0, *options)["bidirectional_intervals"] == span // 900
    idle = cli(digest + series + digest, 1, *options)
    assert idle["issues"] == {"ip_tx_ok_no_progress": span // 900, "ip_rx_ok_no_progress": span // 900}
print("PASS  firmware snapshots, CLI privacy, 48-hour and seven-day cadence")

# Both status polls can show the same topology after a brief detachment.
# Nonzero startup counts, attach attempts and exhausted retry budgets alone
# must not be confused with new role entries in the steady-workload check.
for key in ("mle_part_chg", "mle_detached", "mle_child", "mle_router", "mle_leader",
            "mle_attach", "mac_direct_exp", "mac_indirect_exp"):
    change = re.sub(key + r"=([0-9]+)", lambda m: f"{key}={int(m[1]) + 1}", middle + last)
    assert change != middle + last
    text = first + change
    assert not scan(text)["issues"]
    steady = summarize(text.splitlines(), 1200, 900, require_stable_topology=True)
    if key in ("mle_attach", "mac_direct_exp", "mac_indirect_exp"):
        assert not steady["issues"]
        if key.startswith("mac_"):
            assert steady["segments"][0]["mac_delta"][key] == 1
    else:
        assert steady["issues"] == {key + "_increased": 1}
        assert steady["first_issue_sample"] == {key + "_increased": 2}
print("PASS  steady topology check separates role and partition changes from retry diagnostics")

gap = scan(first + last)
assert gap["longest_run_s"] == 0 and gap["largest_gap_s"] == 1200
assert gap["issues"] == {"sampling_gap": 1, "insufficient_span": 1}
assert scan(first + raw)["issues"] == {"duplicate_uptime": 1}
reset = scan(raw + raw.replace("poweron reset_code=1", "panic reset_code=4"))
assert reset["issues"] == {"boot_discontinuity": 1, "reset_needs_review": 1}
assert reset["first_issue_sample"]["boot_discontinuity"] == 4
assert [b["counter_delta"]["ip_tx_ok"] for b in reset["segments"]] == [20, 20]
# Uptime alone can look continuous if the next poll arrives well after a reset.
for code, reason in ((5, "int_wdt"), (6, "task_wdt"), (7, "wdt")):
    after = (middle + last).replace("poweron reset_code=1", f"{reason} reset_code={code}")
    report = scan(first + after, span=600)
    assert report["issues"] == {"boot_discontinuity": 1, "reset_needs_review": 1}
    assert report["longest_run_s"] == 600
    before_boot, after_boot = report["segments"]
    assert before_boot["counter_delta"] is None and after_boot["counter_delta"]["ip_tx_ok"] == 10
assert len(scan(raw + raw)["segments"]) == 2
assert len(scan(raw.replace("poweron reset_code=1", "sw reset_code=3", 1))["segments"]) == 2
assert scan(first)["segments"][0]["counter_delta"] is None

wrap = scan(first.replace("ip_tx_ok=120", "ip_tx_ok=4294967295").replace(
    "mle_attach=3", "mle_attach=65535") + middle + last)
assert wrap["issues"] == {"counter_decrease": 2}
assert wrap["segments"][0]["counter_delta"]["ip_tx_ok"] is None
assert wrap["segments"][0]["counter_delta"]["mle_attach"] is None
assert wrap["segments"][0]["counter_delta"]["ip_rx_ok"] == 20
assert scan(raw.replace("ip_tx_err=2", "ip_tx_err=1", 1))["issues"] == {"ip_errors_increased": 1}
print("PASS  resets, missing coverage, duplicate readings and ambiguous wraps")

for reason in ("lock_timeout", "no_instance"):
    unavailable = "".join(lines[6:9]) + f"ot_status state=unavailable reason={reason} sample_s=4200\n"
    report = scan(first + unavailable.replace("tcpip=1620", "tcpip=511") + last.replace("tcpip=1620", "tcpip=511"))
    assert report["issues"] == {reason: 1, "low_stack": 2}
    assert report["minima"]["stack_tcpip"] == 511
    assert all(v is None for v in report["segments"][0]["counter_delta"].values())
    assert report["rcp_intervals_observed"] == 0 and report["segments"][0]["rcp_delta"] is None
    later = scan(first + unavailable + last.replace("rcp_reset=0", "rcp_reset=1"))
    assert later["issues"]["rcp_reset_increased"] == 1
unknown = middle.replace("total=65 free=60 used=5", "total=unknown free=unknown used=unknown")
unknown = re.sub(r"ot_counters .*?(?= rcp_timeout=)", "ot_counters ip_counters=unavailable mle_counters=unavailable mac_counters=unavailable", unknown)
assert scan(first + unknown + last)["issues"] == {"unknown_buffers": 1, "missing_counters": 1}
pressure = last.replace("largest=131072", "largest=16383").replace("free=184320", "free=180000")
pressure = pressure.replace("free=60 used=5 max_used=19", "free=0 used=65 max_used=65")
pressure = pressure.replace("infra=2480", "infra=inactive").replace("role=leader", "role=detached")
report = scan(first + middle + pressure)
assert report["segments"][0]["heap_free_change"] == -4320
assert report["peaks"]["used"] == 65 and report["minima"]["buffers_free"] == 0
assert report["issues"] == dict(buffers_exhausted=1, missing_stack=1, small_largest_block=1, not_routing_role=1)
assert not scan(raw.replace("infra=2480", "infra=inactive", 1).replace(
    "tcpip=1620", "tcpip=512").replace("largest=131072", "largest=16384"))["issues"]
dip = first + middle.replace("free=184320", "free=180000") + last
assert cli(dip, 1, "--min-span-s", "1200", "--max-heap-drop", "4319")["issues"] == {"heap_drop_exceeded": 1}
assert not cli(dip, 0, "--min-span-s", "1200", "--max-heap-drop", "4320")["issues"]
after_gap = scan(first + unavailable + last + stamp(5400).replace("ip_tx_err=2", "ip_tx_err=3"))
assert after_gap["issues"]["ip_errors_increased"] == 1
assert after_gap["segments"][0]["counter_delta"]["ip_tx_err"] is None
print("PASS  unavailable OT retains system metrics, unknown counters and low headroom")

for bad in ("", first + lines[6], raw + lines[5], raw + "time " + first,
            digest + raw + digest.replace("a" * 64, "b" * 64),
            raw.replace("uptime_s=3600", "uptime_s=0"),
            raw.replace("largest=131072", "largest=123 largest=456"),
            raw.replace("used=5 ", "used=6 "), raw.replace("mle_attach=3", "mle_attach=65536"),
            raw.replace("ip_tx_ok=120", "ip_tx_ok=4294967296"), raw.replace("role=leader", "role=PRIVATE"),
            raw.replace("ip6_mb=1/2", "ip6_mb=PRIVATE"), raw.replace("tcpip=1620", "tcpip=-1")):
    try:
        scan(bad)
    except ValueError as error:
        assert "PRIVATE" not in str(error)
    else:
        raise AssertionError("accepted malformed capture")
cli(raw.replace("ip_tx_ok=120", "ip_tx_ok=PRIVATE"), 2)
cli(raw, 2, "--max-gap-s", "0")
print("PASS  truncated, malformed, out-of-range and mixed-image logs rejected")

strict = ("--min-span-s", "1200", "--expected-elf", "a" * 64, "--require-ip-progress")
for capture in (raw, p4, recovery):
    checked = cli(digest + capture + digest, 0, *strict)
    assert checked["expected_elf"] == "a" * 64 and checked["bidirectional_intervals"] == 2
    for incomplete in (capture, digest + capture, capture + digest, digest + first + digest + middle + last):
        cli(incomplete, 2, *strict)
cli(digest + raw + digest, 2, "--expected-elf", "b" * 64)
cli(digest + raw + digest, 2, "--expected-elf", "PRIVATE")
cli(digest + lines[0] + digest + "".join(lines[1:]) + digest, 2, *strict)
for field, old, new in (("ip_tx_ok", 130, 120), ("ip_rx_ok", 128, 118)):
    stalled = raw.replace(f"{field}={old}", f"{field}={new}")
    assert not scan(stalled)["issues"]
    checked = cli(digest + stalled + digest, 1, *strict)
    assert checked["bidirectional_intervals"] == 1
    assert checked["first_issue_sample"] == {field + "_no_progress": 2}
checked = cli(digest + first + unavailable + last + digest, 1, *strict)
assert checked["issues"]["ip_progress_unknown"] == 2 and not checked["bidirectional_intervals"]
assert scan(first + last)["bidirectional_intervals"] == 0
assert scan(raw + raw)["bidirectional_intervals"] == 4
print("PASS  firmware identity at both endpoints and bidirectional IP progress per interval")

# A transient loss of contiguous space can be hidden by stable total free
# heap and identical first and last readings.
for capture in (raw, p4, recovery):
    start, mid, end = capture.split("health uptime_s=")[1:]
    drift = "health uptime_s=" + start + "health uptime_s=" + mid.replace(
        "largest=131072", "largest=98304") + "health uptime_s=" + end
    options = ("--min-span-s", "1200", "--max-largest-drop")
    result = cli(drift, 1, *options, "32767")
    assert result["issues"] == {"largest_drop_exceeded": 1}
    assert result["first_issue_sample"] == {"largest_drop_exceeded": 2}
    seg = result["segments"][0]
    assert seg["largest_change"] == seg["worst_free_drop"] == 0
    assert seg["worst_largest_drop"] == 32768 and seg["worst_largest_drop_sample"] == 2
    assert seg["complete_ot_s"] == seg["sampled_s"] == 1200 and not seg["gap_s"]
    assert not cli(drift, 0, *options, "32768")["issues"]
cli(raw, 2, "--max-largest-drop", "-1")
assert scan(dip)["segments"][0]["worst_free_drop"] == 4320
# A peak reached after startup also counts. A reboot or a gap breaks the series.
peak = middle.replace("largest=131072", "largest=150000")
assert scan(first + peak + last)["segments"][0]["worst_largest_drop"] == 18928
for capture in (peak + stamp(5400), peak + first, peak + middle):
    assert all(seg["worst_largest_drop"] == 0 for seg in scan(capture)["segments"])
seg = scan(first + last + stamp(5400))["segments"][0]
assert seg["gap_s"] == 1200 and seg["sampled_s"] == seg["complete_ot_s"] == 600
assert seg["span_s"] == seg["gap_s"] + seg["sampled_s"]
for skipped in (unknown, unavailable, re.sub(r"mle_attach=.*?(?= rcp_timeout=)", "mle_counters=unavailable mac_counters=unavailable", middle)):
    seg = scan(first + skipped + last + stamp(5400))["segments"][0]
    assert seg["sampled_s"] == 1800 and seg["complete_ot_s"] == 600
raised = first.replace("max_used=19", "max_used=25")
assert scan(raised + unavailable + last)["first_issue_sample"]["buffer_watermark_reset"] == 3
assert "buffer_watermark_reset" not in scan(raised + stamp(100))["issues"]
print("PASS  contiguous heap drift, OT coverage gaps and buffer watermark resets")

for capture in (raw, p4, recovery):
    assert scan(capture)["sample_uptime_checked"]
    untagged = re.sub(r" sample_s=[0-9]+", "", capture)
    cli(untagged, 2)
    legacy = untagged.replace(radio_block, "").replace(usb_block, "")
    assert not scan(legacy)["sample_uptime_checked"]
    cli(legacy, 2, "--require-sample-uptime")
    cli(capture, 0, "--require-sample-uptime", "--min-span-s", "1200")
    cli(capture.replace(" sample_s=3600", ""), 2)
    cli(capture.replace("sample_s=4200", "sample_s=3600"), 2)
    pieces = capture.splitlines(keepends=True)
    # A matching section order can hide missing lines at every split.
    for n in range(1, 6):
        cli("".join(pieces[:n] + pieces[n+6:]), 2, "--max-gap-s", "1200")
    cli(pieces[0] + digest + "".join(pieces[1:]), 2)
    missing = scan(capture.replace("infra=2480", "infra=inactive"))
    assert missing["issues"] == {"missing_stack": 2}
    assert missing["first_issue_sample"]["missing_stack"] == 2
    for bad_max in ("2", "66"):
        cli(capture.replace("max_used=19", "max_used=" + bad_max), 2)
    assert scan(capture.replace("max_used=19", "max_used=65"))["issues"] == {"buffer_limit_reached": 1}
assert scan(first + (middle + last).replace("max_used=19", "max_used=65"))["first_issue_sample"] == {
    "buffer_limit_reached": 2}
cli(unavailable.replace("sample_s=4200", "sample_s=4800"), 2)
print("PASS  snapshot splice rejection, legacy coverage, inactive infra and buffer capacity evidence")

# Stack high-water marks are monotonic non-increasing within one boot across
# all watched board profiles and per named caller task.
for capture, checks in (
    (raw, (("w5500_tsk", 1180), ("tcpip", 1620))),
    (mp10, (("ch390_tsk", 1180),)),
    (p4, (("emac_rx", 3100), ("usb_events", 2900), ("USB-CDC", 2200))),
    (recovery, (("usb_watch", 1560),)),
):
    s1, s2, s3 = ("health uptime_s=" + part for part in capture.split("health uptime_s=")[1:])
    for task, value in checks:
        item = f"{task}={value}"
        lower = f"{task}={value - 100}"
        monotonic = s1 + s2.replace(item, lower) + s3.replace(item, lower)
        ok = scan(monotonic)
        assert not ok["issues"] and ok["minima"]["stack_" + task] == value - 100
        rebound = s1 + s2.replace(item, lower) + s3 + s3.replace(
            "4800 uptime=0d01h20m00s", "5400 uptime=0d01h30m00s").replace("sample_s=4800", "sample_s=5400")
        flagged = cli(rebound, 1, "--min-span-s", "1200")
        assert flagged["issues"] == {"stack_watermark_reset": 1}
        assert flagged["first_issue_sample"] == {"stack_watermark_reset": 3}
        assert flagged["minima"]["stack_" + task] == value - 100
# A reset is still caught across an inactive stack sample or an unavailable OT sample.
across_inactive = first + middle.replace("infra=2480", "infra=inactive") + last.replace("infra=2480", "infra=2500")
report = scan(across_inactive)
assert report["issues"] == {"missing_stack": 1, "stack_watermark_reset": 1}
assert report["first_issue_sample"] == {"missing_stack": 2, "stack_watermark_reset": 3}
assert not scan(first.replace("infra=2480", "infra=inactive") + middle + last.replace("infra=2480", "infra=2400"))["issues"]
across_unavail = first + unavailable.replace("tcpip=1620", "tcpip=1200") + last
report = scan(across_unavail)
assert report["issues"] == {"no_instance": 1, "stack_watermark_reset": 1}
assert report["first_issue_sample"]["stack_watermark_reset"] == 3
assert report["minima"]["stack_tcpip"] == 1200
# A boot discontinuity resets the stack baseline; multiple tasks in one sample count separately.
rebooted = first + middle.replace("tcpip=1620", "tcpip=1200") + stamp(100)
assert "stack_watermark_reset" not in scan(rebooted)["issues"]
multi = first + middle.replace("tcpip=1620", "tcpip=1400").replace("ot_main=4816", "ot_main=4500") + last
report = scan(multi)
assert report["issues"] == {"stack_watermark_reset": 2}
assert report["first_issue_sample"] == {"stack_watermark_reset": 3}
# Named callers are tracked independently; unknown caller names are not linked.
same_caller = first + middle.replace("caller=console_repl:1944", "caller=console_repl:1800") + last
assert scan(same_caller)["issues"] == {"stack_watermark_reset": 1}
assert scan(same_caller)["first_issue_sample"] == {"stack_watermark_reset": 3}
other_caller = first + middle.replace("caller=console_repl:1944", "caller=alt_cli:2400") + last
assert not scan(other_caller)["issues"]
return_higher = first + middle.replace("caller=console_repl:1944", "caller=alt_cli:2400") + last.replace(
    "caller=console_repl:1944", "caller=console_repl:2000")
assert scan(return_higher)["issues"] == {"stack_watermark_reset": 1}
assert scan(return_higher)["first_issue_sample"] == {"stack_watermark_reset": 3}
caller_gap = first + middle.replace("caller=console_repl:1944", "caller=console_repl:unknown") + last.replace(
    "caller=console_repl:1944", "caller=console_repl:2000")
assert scan(caller_gap)["issues"] == {"missing_stack": 1, "stack_watermark_reset": 1}
assert scan(caller_gap)["first_issue_sample"]["stack_watermark_reset"] == 3
unknown_caller = (first.replace("caller=console_repl:1944", "caller=unknown:1944")
                  + middle.replace("caller=console_repl:1944", "caller=unknown:2400")
                  + last.replace("caller=console_repl:1944", "caller=unknown:2500"))
assert not scan(unknown_caller)["issues"]
print("PASS  stack watermark monotonicity across board profiles, gaps, reboots and callers")
