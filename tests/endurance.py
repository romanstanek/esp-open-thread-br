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
    return first.replace("3600 uptime=0d01h00m00s", f"{t} uptime={uptime}")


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
p4 = Path(sys.argv[2]).read_text()
usb = cli(p4, 0, "--min-span-s", "1200")
assert usb["task_profile"] == "p4-usb" and usb["samples"] == 3
for task, value in (("emac_rx", 3100), ("usb_events", 2900), ("USB-CDC", 2200)):
    assert usb["minima"]["stack_" + task] == value
    item = f"{task}={value}"
    assert scan(p4.replace(item, f"{task}=inactive", 1))["issues"] == {"missing_stack": 1}
    assert scan(p4.replace(item, f"{task}=511", 1))["issues"] == {"low_stack": 1}
    cli(p4.replace(item, "", 1), 2)
cli(raw + p4, 2)
cli(p4 + raw, 2)
print("PASS  P4 USB and EMAC stack minima, inactive tasks and mixed-profile rejection")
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

gap = scan(first + last)
assert gap["longest_run_s"] == 0 and gap["largest_gap_s"] == 1200
assert gap["issues"] == {"sampling_gap": 1, "insufficient_span": 1}
assert scan(first + raw)["issues"] == {"duplicate_uptime": 1}
reset = scan(raw + raw.replace("poweron reset_code=1", "panic reset_code=4"))
assert reset["issues"] == {"boot_discontinuity": 1, "reset_needs_review": 1}
assert reset["first_issue_sample"]["boot_discontinuity"] == 4
assert [b["counter_delta"]["ip_tx_ok"] for b in reset["segments"]] == [20, 20]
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
    unavailable = "".join(lines[6:9]) + f"ot_status state=unavailable reason={reason}\n"
    report = scan(first + unavailable.replace("tcpip=1620", "tcpip=511") + last)
    assert report["issues"] == {reason: 1, "low_stack": 1}
    assert report["minima"]["stack_tcpip"] == 511
    assert all(v is None for v in report["segments"][0]["counter_delta"].values())
unknown = middle.replace("total=65 free=60 used=5", "total=unknown free=unknown used=unknown")
unknown = re.sub(r"ot_counters .*", "ot_counters ip_counters=unavailable mle_counters=unavailable", unknown)
assert scan(first + unknown + last)["issues"] == {"unknown_buffers": 1, "missing_counters": 1}
pressure = last.replace("largest=131072", "largest=16383").replace("free=184320", "free=180000")
pressure = pressure.replace("free=60 used=5 max_used=19", "free=0 used=65 max_used=65")
pressure = pressure.replace("infra=2480", "infra=inactive").replace("role=leader", "role=detached")
report = scan(first + middle + pressure)
assert report["segments"][0]["heap_free_change"] == -4320
assert report["peaks"]["used"] == 65 and report["minima"]["buffers_free"] == 0
assert report["issues"] == dict(buffers_exhausted=1, missing_stack=1, small_largest_block=1, not_routing_role=1)
assert not scan(raw.replace("infra=2480", "infra=inactive").replace(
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
for capture in (raw, p4):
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
