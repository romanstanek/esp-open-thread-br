"""Offline fixtures for tools/election-delta.py without devices, network or SDK."""
import contextlib
import io
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/election-delta.py"
tool = runpy.run_path(str(SCRIPT))
parse_snapshots = tool["parse_snapshots"]
compare = tool["compare"]
format_report = tool["format_report"]
main = tool["main"]
FIELDS = tool["FIELDS"]
COUNTERS = tool["COUNTERS"]
UINT32_MAX = tool["UINT32_MAX"]


def line(**overrides):
    values = {name: 0 for name in FIELDS}
    values.update(overrides)
    return "election " + " ".join(f"{name}={values[name]}" for name in FIELDS)


def run_cli(raw_bytes):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "capture.log"
        path.write_bytes(raw_bytes)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([str(path)])
        return code, out.getvalue(), err.getvalue()


# 1. Raw serial capture with unrelated noise, private data, CRLF, non-UTF8 bytes and balanced deltas.
secret_noise = (
    b"> lab stats\r\n"
    b"I (1200) lab: leader election grace window armed for fd12:3456:beef::1\r\n"
    b"SECRET_DATASET_KEY_DO_NOT_ECHO_12345\r\n"
    b"elections=9 election_mode=auto\r\n"
    b"\xff\xfe binary serial garbage \x80\r\n"
    b"lab enabled=1 requests=100 replies=100 denied=0\r\n"
    + (line(promotions=1, enqueued=2, reinjected=2, max_wait_ms=150) + "\r\n").encode()
    + b"I (4500) ot: neighbor returned\r\n"
    b"ANOTHER_PRIVATE_ADDRESS_fd99:8877::2\r\n"
    + (line(promotions=2, enqueued=6, reinjected=4, expired=1, cancelled=1,
            full=2, no_memory=1, max_wait_ms=420) + "\r\n").encode()
    + b"Done\r\n"
)
code, out, err = run_cli(secret_noise)
assert code == 0 and err == "", (code, out, err)
assert "SECRET_DATASET_KEY_DO_NOT_ECHO_12345" not in out
assert "ANOTHER_PRIVATE_ADDRESS_fd99:8877::2" not in out
assert "fd12:3456:beef::1" not in out
assert "promotions: +1 (1 -> 2)" in out
assert "enqueued:   +4 (2 -> 6)" in out
assert "reinjected: +2 (2 -> 4)" in out
assert "expired:    +1 (0 -> 1)" in out
assert "cancelled:  +1 (0 -> 1)" in out
assert "full:       +2 (0 -> 2)" in out
assert "no_memory:  +1 (0 -> 1)" in out
assert "pre-enqueue refusals (full + no_memory): +3" in out
assert "queue outcomes (reinjected + expired + cancelled): +4 (balanced with enqueued +4)" in out
# max_wait_ms is a lifetime high-water mark, never a delta (must not report 420 - 150 = 270).
assert "max_wait_ms (lifetime max since boot, not a delta): 150 -> 420 ms (new lifetime max; interval peak 420 ms)" in out
assert "+270" not in out and " 270 " not in out
# Must never infer forwarding or end-to-end delivery from reinjected counts.
assert "not confirmed forwarding or end-to-end delivery" in out
assert "excludes address resolution and radio delivery" in out
assert "missing sequences before ingress cannot be attributed to this queue" in out
print("PASS  noisy raw log parsing, privacy non-echo, deltas, lifetime max and non-delivery notes")

# 2. Lifetime max_wait_ms states and separate-sampling / unsettled queue accounting.
# 2a. Unchanged lifetime max with reinjections: interval peak is unknown (<= lifetime max), not 0.
before, after = parse_snapshots([
    line(promotions=1, enqueued=1, reinjected=1, max_wait_ms=800),
    line(promotions=2, enqueued=4, reinjected=4, max_wait_ms=800),
])
res = compare(before, after)
assert "max_wait_ms" not in res["deltas"]
assert res["max_wait_ms"] == {"before": 800, "after": 800, "state": "unchanged_with_reinjections"}
report = format_report(res)
assert "800 -> 800 ms (unchanged; interval peak unknown, <= 800 ms)" in report
assert "not confirmed forwarding or end-to-end delivery" in report

# 2b. Zero-change snapshots (no reinjections).
before, after = parse_snapshots([
    line(promotions=1, enqueued=2, reinjected=2, max_wait_ms=250),
    line(promotions=1, enqueued=2, reinjected=2, max_wait_ms=250),
])
res = compare(before, after)
assert all(delta == 0 for delta in res["deltas"].values())
assert res["max_wait_ms"]["state"] == "unchanged_no_reinjections"
assert "250 -> 250 ms (unchanged; no reinjections observed)" in format_report(res)

# 2c. max_wait_ms increases while reinjected delta is 0 (concurrent counter read during reinjection).
before, after = parse_snapshots([
    line(promotions=1, enqueued=1, reinjected=0, max_wait_ms=0),
    line(promotions=1, enqueued=1, reinjected=0, max_wait_ms=310),
])
res = compare(before, after)
assert res["max_wait_ms"]["state"] == "increased_without_reinjected_delta"
assert "increased while reinjected delta is +0; counters are sampled separately" in format_report(res)

# 2d. Unsettled queue: enqueued delta exceeds outcomes delta (still queued).
before, after = parse_snapshots([
    line(promotions=0, enqueued=0),
    line(promotions=1, enqueued=3, reinjected=1, max_wait_ms=120),
])
res = compare(before, after)
assert res["balance"] == 2
assert "enqueued +3 exceeds outcomes by 2; packets may still be queued" in format_report(res)

# 2e. Previously queued packets drain during the interval: outcomes delta exceeds enqueued delta.
before, after = parse_snapshots([
    line(promotions=1, enqueued=2, reinjected=0),
    line(promotions=1, enqueued=2, reinjected=2, max_wait_ms=95),
])
res = compare(before, after)
assert res["balance"] == -2
assert "exceeds enqueued +0 by 2; packets queued before snapshot 1 may have drained" in format_report(res)

# 2f. Matching deltas while both snapshots retain pending packets.
before, after = parse_snapshots([
    line(promotions=1, enqueued=2, reinjected=1, max_wait_ms=50),
    line(promotions=1, enqueued=3, reinjected=2, max_wait_ms=50),
])
res = compare(before, after)
assert res["balance"] == 0 and res["before_pending"] == 1 and res["after_pending"] == 1
assert "snapshot enqueued-minus-outcomes +1 -> +1" in format_report(res)

# 2g. Upper uint32 boundary is valid.
before, after = parse_snapshots([
    line(promotions=UINT32_MAX, enqueued=UINT32_MAX, reinjected=UINT32_MAX, max_wait_ms=UINT32_MAX),
    line(promotions=UINT32_MAX, enqueued=UINT32_MAX, reinjected=UINT32_MAX, max_wait_ms=UINT32_MAX),
])
assert compare(before, after)["deltas"]["promotions"] == 0
print("PASS  lifetime max states, unsettled queues, separate sampling and uint32 bounds")

# 3. Reject every single-field decrease (including max_wait_ms) and reversed/rebooted snapshots.
base = {name: 10 for name in FIELDS}
for field in FIELDS:
    dropped = dict(base, **{field: 9})
    try:
        compare(base, dropped)
    except ValueError as exc:
        assert field in str(exc) and "Non-monotonic" in str(exc)
    else:
        raise AssertionError(f"accepted decreased {field}")

reboot_log = (line(promotions=3, enqueued=5, reinjected=5, max_wait_ms=500) + "\n"
              + line(promotions=0, enqueued=0, reinjected=0, max_wait_ms=0) + "\n").encode()
code, out, err = run_cli(reboot_log)
assert code == 2 and out == "" and "Non-monotonic" in err
print("PASS  decreases across all 8 fields and rebooted/reversed snapshots rejected")

# 4. Reject wrong snapshot counts and malformed election lines without echoing secrets.
for label, payload in [
    ("empty", b""),
    ("noise_only", b"SECRET_ONLY_NOISE\nlab enabled=1 requests=1 replies=1 denied=0\n"),
    ("one_snapshot", (line() + "\nSECRET_ONE\n").encode()),
    ("three_snapshots", (line() + "\n" + line(promotions=1) + "\n" + line(promotions=2) + "\n").encode()),
]:
    code, out, err = run_cli(payload)
    assert code == 2 and out == "" and "Expected exactly 2 election snapshots" in err, (label, code, err)
    assert "SECRET_" not in err

malformed_lines = [
    "election",
    "election: SECRET_COLON",
    "election=1 SECRET_EQ",
    "election foo=1 SECRET_UNKNOWN",
    "election promotions=0 enqueued=0 SECRET_TRUNCATED",
    line() + " extra=1 SECRET_EXTRA",
    line() + " trailing SECRET_TRAIL",
    "election enqueued=0 promotions=0 reinjected=0 expired=0 cancelled=0 full=0 no_memory=0 max_wait_ms=0",
    "election promotions=0 promotions=0 reinjected=0 expired=0 cancelled=0 full=0 no_memory=0 max_wait_ms=0",
    "election promotions=-1 enqueued=0 reinjected=0 expired=0 cancelled=0 full=0 no_memory=0 max_wait_ms=0",
    "election promotions=+1 enqueued=0 reinjected=0 expired=0 cancelled=0 full=0 no_memory=0 max_wait_ms=0",
    "election promotions=01 enqueued=0 reinjected=0 expired=0 cancelled=0 full=0 no_memory=0 max_wait_ms=0",
    "election promotions=1.5 enqueued=0 reinjected=0 expired=0 cancelled=0 full=0 no_memory=0 max_wait_ms=0",
    "election promotions=0x1 enqueued=0 reinjected=0 expired=0 cancelled=0 full=0 no_memory=0 max_wait_ms=0",
    "election promotions=\u0661 enqueued=0 reinjected=0 expired=0 cancelled=0 full=0 no_memory=0 max_wait_ms=0",
    f"election promotions={UINT32_MAX + 1} enqueued=0 reinjected=0 expired=0 cancelled=0 full=0 no_memory=0 max_wait_ms=0",
    "election  promotions=0 enqueued=0 reinjected=0 expired=0 cancelled=0 full=0 no_memory=0 max_wait_ms=0",
    "> " + line() + " SECRET_PREFIX",
    "denied=0" + line() + " SECRET_GLUED",
    "prefix election enqueued=1 SECRET_INNER",
]
for bad in malformed_lines:
    payload = (line() + "\n" + bad + "\n" + line(promotions=1) + "\n").encode()
    code, out, err = run_cli(payload)
    assert code == 2 and out == "", (bad, code, out, err)
    assert "SECRET_" not in err and "line 2" in err, (bad, err)
print("PASS  wrong counts, malformed lines, overflows and secret non-echoing on errors")

# 5. Direct compare() defensive checks and real subprocess CLI execution (missing file & success).
for bad_snapshot in (
    {name: 0 for name in COUNTERS},
    {**base, "promotions": True},
    {**base, "promotions": -1},
    {**base, "max_wait_ms": UINT32_MAX + 1},
):
    try:
        compare(bad_snapshot, base)
    except ValueError:
        continue
    raise AssertionError(f"compare accepted invalid dict: {bad_snapshot}")

with tempfile.TemporaryDirectory() as tmp:
    missing = Path(tmp) / "does-not-exist.log"
    proc = subprocess.run([sys.executable, str(SCRIPT), str(missing)], text=True, capture_output=True)
    assert proc.returncode == 2 and proc.stdout == "" and "Invalid election log" in proc.stderr

    good = Path(tmp) / "valid.log"
    good.write_text(
        "lab enabled=1 requests=10 replies=10 denied=0\n"
        + line(promotions=0, enqueued=0, reinjected=0, max_wait_ms=0) + "\n"
        + line(promotions=1, enqueued=2, reinjected=2, max_wait_ms=75) + "\n"
    )
    proc = subprocess.run([sys.executable, str(SCRIPT), str(good)], text=True, capture_output=True)
    assert proc.returncode == 0 and proc.stderr == ""
    assert "promotions: +1 (0 -> 1)" in proc.stdout
    assert "0 -> 75 ms (new lifetime max; interval peak 75 ms)" in proc.stdout
print("PASS  defensive compare validation and standalone CLI execution")
