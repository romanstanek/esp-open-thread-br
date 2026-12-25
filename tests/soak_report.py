"""Exercise the actual collector's clock, topology and split forwarding model."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from pathlib import Path
import subprocess
import sys
import tempfile

from soak_fixtures import TASKS, add_echo_history, mesh, record, wired

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from soak_boot import inspect as inspect_boot
from soak_activity import analyze as activity
from soak_gaps import analyze as gaps
from soak_probes import verify_probes
from endurance import ip_delta
from fleet_endurance import fleet
from soak_report import (MODES, board_trace, check_handoff, forwarding, mesh_sequences_continuous,
                         mesh_observations, report, timeline, transition)


echo = {"mp10": [None, dict(echo32_req=10, echo32_reply=8)],
        "p4": [None, dict(echo32_req=9, echo32_reply=10)]}
observed = mesh_observations(echo, 1, 10, {9: {"m"}, 10: {"m", "p"}, 19: {"m"}, 20: {"p"}})
assert observed["mp10_to_p4"] == dict(cli_sent=10, cli_received=8, requests_observed=9, replies_observed=8)
assert observed["p4_to_mp10"] == dict(cli_sent=10, cli_received=9, requests_observed=10, replies_observed=10)


def reject(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("inconsistent evidence accepted")


def events(mode, offset=0, final_delay=3):
    base = datetime(2026, 12, 22, 23, 59, 45, tzinfo=timezone.utc)

    def line(t, **fields):
        return json.dumps(dict(utc=(base + timedelta(seconds=t + offset)).isoformat(), **fields))

    span, interval = MODES[mode]
    yield line(0, mode=mode, span=span, interval=interval)
    for t in range(0, span, 30):
        if not t % interval:
            yield line(t + 4, sample=t // interval)
        sizes = {"s8": True, "w1232": True} if t % 60 else {"s1232": True, "w8": True}
        yield line(t + 10, probes=t // 30, results=dict(m=True, p=True, **sizes))
    yield line(span + 4 + final_delay, sample=span // interval)
    yield line(span + 5 + final_delay, completed=True, probe_anomalies=0)


for mode, (span, interval) in MODES.items():
    result = timeline(events(mode), mode)
    assert len(result[2]) == span // interval + 1

raw = list(events("smoke"))
ongoing = [line + "\n" for line in raw[:5]] + ['{"utc":']
_, _, observed, probes = timeline(ongoing, "smoke", progress=True)
assert observed == [4, 34] and len(probes) == 1
reject(timeline, ongoing, "smoke")
reject(timeline, raw, "soak")
reject(timeline, raw[:-1], "smoke")
reject(timeline, raw + raw[-1:], "smoke")
reject(timeline, raw[:2] + raw[3:], "smoke")
for i, key, value in [(0, "interval", 15), (0, "utc", "2026-12-22T23:59:45"),
                      (1, "sample", False), (2, "probes", 1), (2, "utc", "2026-12-23T00:00:16Z"),
                      (3, "sample", 2), (4, "results", json.loads(raw[2])["results"]),
                      (4, "results", {"m": False, "p": True, "s8": True, "w1232": True}),
                      (5, "utc", "2026-12-23T00:00:46Z"), (6, "probe_anomalies", 1)]:
    changed = raw.copy()
    changed[i] = json.dumps(dict(json.loads(raw[i]), **{key: value}))
    reject(timeline, changed, "smoke")
reject(timeline, [raw[0].replace("{", '{"span": 60,', 1)] + raw[1:], "smoke")


def wired_timeline_cases():
    # Include both halves of the alternating schedule and the closing sample.
    def capture(**results):
        lines = [line + "\n" for line in raw]
        odd = json.loads(lines[4])
        assert odd["probes"] == 1
        odd["results"].update(results)
        lines[4] = json.dumps(odd) + "\n"
        return lines

    for failed, expected in (({}, {}), ({"w1232": False}, {1: {"w1232"}})):
        mesh, wired = {}, {}
        _, _, samples, rounds = timeline(capture(**failed), "smoke", progress=True,
                                         mesh_losses=mesh, wired_losses=wired)
        assert samples == [4, 34, 67] and len(rounds) == 2
        assert mesh == {} and wired == expected

    both = capture(m=False, s8=False, w1232=False)
    even = json.loads(both[2])
    even["results"].update(p=False, s1232=False, w8=False)
    both[2] = json.dumps(even) + "\n"
    mesh, wired = {}, {}
    timeline(both, "smoke", progress=True, mesh_losses=mesh, wired_losses=wired)
    assert mesh == {0: {"p"}, 1: {"m"}}
    assert wired == {0: {"s1232", "w8"}, 1: {"s8", "w1232"}}
    # No attribution for an unfinished interval, even with a complete probe row.
    mesh, wired = {}, {}
    timeline(both[:5], "smoke", progress=True, mesh_losses=mesh, wired_losses=wired)
    assert mesh == {0: {"p"}} and wired == {0: {"s1232", "w8"}}

    lines = capture(w1232=False)
    reject(timeline, lines, "smoke")
    reject(lambda: timeline(lines, "smoke", progress=True))
    reject(lambda: timeline(lines, "smoke", progress=True, mesh_losses={}))
    reject(lambda: timeline(capture(), "smoke", wired_losses={}))
    reject(lambda: timeline(capture(), "smoke", progress=True, wired_losses={}))
    reject(lambda: timeline(capture(), "smoke", progress=True, mesh_losses={}, wired_losses={1: {"w1232"}}))
    closed = list(events("soak"))
    closed[2] = closed[2].replace('"m": true', '"m": false')
    closed[-1] = closed[-1].replace('"probe_anomalies": 0', '"probe_anomalies": 1')
    reject(lambda: timeline(closed, "soak", closed_loss=True, mesh_losses={}, wired_losses={}))
    # The collector can close after four failed rounds, but aborts on five.
    closed[2] = closed[2].replace('"s1232": true', '"s1232": false')
    for i in range(3, 6):
        closed[i] = closed[i].replace('"m": true', '"m": false')
    closed[-1] = closed[-1].replace('"probe_anomalies": 1', '"probe_anomalies": 4')
    timeline(closed, "soak", closed_loss=True, mesh_losses={}, wired_losses={})
    closed[6] = closed[6].replace('"m": true', '"m": false')
    closed[-1] = closed[-1].replace('"probe_anomalies": 4', '"probe_anomalies": 5')
    reject(lambda: timeline(closed, "soak", closed_loss=True, mesh_losses={}, wired_losses={}))
    omitted = capture()
    omitted[4] = omitted[4].replace(', "w1232": true', '')
    for invalid in (omitted, capture(w1232=0), capture(w1232=None), capture(w1232="false"),
                    capture(w8=False), capture(s1232=False), capture(unknown=False)):
        reject(lambda: timeline(invalid, "smoke", progress=True, mesh_losses={}, wired_losses={}))


wired_timeline_cases()


def transport(board):
    if board == "p4":
        return "esp32p4 usb_cdc=303a:831a baud=460800"
    pins = "rx=18 tx=17" if board == "mp10" else "rx=17 tx=18"
    return f"esp32s3 uart=1 {pins} baud=460800"


def status(board, i, n):
    gateway = board in ("mp10", "p4")
    role = "leader" if board == "waveshare" else "router"
    routes = "routes ready ethernet=fd11::/64 thread=fd22::/64\n" if gateway else ""
    requests = n * 4 if board == "p4" else 0
    replies = n * 4 if board == "mp10" else 0
    return f"""app_elf_sha256={'0' * 64}
host={transport(board)} role={role} channel=20 rcp=fixture
thread_router rloc16={i << 10:04x} partition=123
{routes}Route update failures=0
lab enabled={int(gateway)} requests={requests} replies={replies} denied=0
"""


samples = [4, 34, 67]
traces = {}
for i, board in enumerate(("s3", "waveshare", "mp10", "p4"), 1):
    text = "".join(status(board, i, n) + f"health uptime_s={t+100}\n" + status(board, i, n)
                   for n, t in enumerate(samples))
    traces[board] = board_trace(text.splitlines(), board, samples)
    for other in ("s3", "mp10", "p4"):
        if transport(other) != transport(board):
            reject(board_trace, text.replace(transport(board), transport(other)).splitlines(), board, samples)
    reject(board_trace, text.replace("baud=460800", "baud=115200").splitlines(), board, samples)
    # Keep both full status records and every value, but move the health
    # header ahead of part or all of the first opening poll.
    opening = status(board, i, 0).splitlines()
    for position in (1, len(opening) - 1):
        shifted = text.splitlines()
        shifted.insert(position, shifted.pop(len(opening)))
        reject(board_trace, shifted, board, samples)
    reject(board_trace, text.splitlines(), board, samples[:-1])
    for old, new in ((f"rloc16={i << 10:04x}", "rloc16=0401"),
                     (f"rloc16={i << 10:04x}", "rloc16=fc00"),
                     ("partition=123", "partition=4294967296"),
                     ("rcp=fixture", "rcp=unknown")):
        reject(board_trace, text.replace(old, new).splitlines(), board, samples)
    reject(board_trace, text.replace("rcp=fixture", "rcp=changed", 1).splitlines(), board, samples)
    for old, new in (("partition=123", "partition=333"), ("role=router", "role=leader"),
                     ("failures=0", "failures=1"), ("uptime_s=134", "uptime_s=146"),
                     ("denied=0", "denied=1"), ("channel=20", "channel=25")):
        if old in text:
            reject(board_trace, text.replace(old, new, 1).splitlines(), board, samples)
assert forwarding(traces, 30)["p4"] == dict(requests=8, replies=0, denied=0)
# A reset during the first interval can be hidden by the clock tolerance
# when the baseline uptime is only a few seconds. Keep the measured clock
# and counters plausible so the console evidence alone catches the fault.
peer = status("s3", 1, 0)
first = peer + "health uptime_s=3\n" + peer
second = peer + "health uptime_s=28\n" + peer
uart_faults = (
    "UART RCP reset failed. Forwarding disabled. Waiting 30 seconds.",
    "UART RCP incompatible. Forwarding disabled. Waiting 30 seconds.",
    "UART OpenThread startup failed. Forwarding disabled. Waiting 30 seconds.",
    "uart_restart start_us=12345 elapsed_us=30001234",
    "UART restart withheld. No confirmed running slot.",
)
for fault in uart_faults:
    # The last poll can precede a fatal radio failure by seconds. The
    # recording may end during the 30-second delay before any ROM banner.
    for prompt in ("", "open-br> "):
        marker = prompt + fault + "\n"
        reject(board_trace, (first + second + marker).splitlines(), "s3", [0, 30])
        board_trace((marker + first + second).splitlines(), "s3", [0, 30])
        board_trace((first + "note: " + marker + second).splitlines(), "s3", [0, 30])
print("PASS  UART failure or restart after the closing poll disqualifies the run")
for marker in ("ESP-ROM:esp32s3-20210327", "ESP-ROM:esp32p4-eco2-20240710",
               "rst:0x1 (POWERON),boot:0x8 (SPI_FAST_FLASH_BOOT)",
               "open-br> ESP-ROM:esp32s3-20210327",
               "Guru Meditation Error: Core  1 panic'ed (LoadProhibited). Exception was unhandled."):
    reject(board_trace, (first + marker + "\n" + second).splitlines(), "s3", [0, 30])
    # The operator may start recording before the first status poll.
    board_trace((marker + "\n" + first + second).splitlines(), "s3", [0, 30])
board_trace((first + "note: ESP-ROM:esp32s3-20210327\n" + second).splitlines(), "s3", [0, 30])
print("PASS  in-run ROM reset and panic evidence defeats apparently continuous status polls")
rio = {}
board_trace(text.splitlines(), "p4", samples, rio_out=rio)
assert rio == {"p4": None}
def ra(n):
    return f"RA rio64_positive={n} rio64_zero=1 rejected={n//3} failed={n//4}\n"


observed = "".join(status("p4", 4, n) + ra(2*n) + f"health uptime_s={t+100}\n" +
                   status("p4", 4, n) + ra(2*n+1) for n, t in enumerate(samples))
board_trace(observed.splitlines(), "p4", samples, rio_out=rio)
assert rio["p4"] == dict(positive=5, zero=0, rejected=1, failed=1)
for replacement in ("", ra(3)*2, ra(1), ra(2**32), ra(3).replace("failed=0", "failed=?")):
    reject(board_trace, observed.replace(ra(3), replacement).splitlines(), "p4", samples)
print("PASS  local RIO observations span both sides of each poll, legacy coverage unknown")
nd, bounds = {}, {}
board_trace(observed.splitlines(), "p4", samples, nd_out=nd)
assert nd["p4"] is None
def nd_line(n):
    return f"ND sent={n//4} received={n} dropped={n//5}\n"


with_nd = observed
for n in range(6):
    with_nd = with_nd.replace(ra(n), nd_line(n) + ra(n))
board_trace(with_nd.splitlines(), "p4", samples, nd_out=nd, control_bounds=bounds)
for n, t in enumerate(samples):
    # A delayed optional counter cannot silently extend an opening poll,
    # including the first sample that establishes which counters exist.
    header = f"health uptime_s={t+100}\n"
    for counter in (ra(2*n), nd_line(2*n)):
        shifted = with_nd.replace(counter, "", 1).replace(header, header + counter, 1)
        reject(board_trace, shifted.splitlines(), "p4", samples)
print("PASS  opening status is complete before each health header, including optional counters")
assert nd["p4"] == dict(sent=1, received=5, dropped=1, sent_quiet_intervals=1, received_quiet_intervals=0)
assert bounds["p4"] == dict(nd=((0, 0, 0), (1, 5, 1)), rio=((0, 1, 0, 0), (5, 1, 1, 1)))
for replacement in ("", nd_line(3)*2, nd_line(1), nd_line(2**32), nd_line(3).replace("received=3", "received=?")):
    reject(board_trace, with_nd.replace(nd_line(3), replacement).splitlines(), "p4", samples)
print("PASS  ND counters include snapshot traffic and report quiet closing-poll intervals")
reject(forwarding, dict(traces, s3=traces["waveshare"]), 30)
reject(forwarding, traces, 300)
for key in range(3):
    traces["p4"][1][1][key] += 1
    reject(forwarding, traces, 30)
    traces["p4"][1][1][key] -= 1
print("PASS  mixed-traffic UTC windows, status brackets and split gateway counter reconciliation")


def mark_mesh_losses(updated, commands, losses):
    for n, direction in losses:
        index = 2 + n + n // 10
        row = json.loads(updated[index])
        assert row["probes"] == n
        row["results"][direction] = False
        updated[index] = json.dumps(row) + "\n"
        slot = 2 * n + (direction == "p")
        commands[slot] = (commands[slot].splitlines()[0] + "\n"
                          "1 packets transmitted, 0 packets received. Packet loss = 100.0%.\nDone\n")


def exercise_completed_loss(root):
    # Reuse the complete 48 h run. Test the offline inputs to a retry
    # decision independently of any live queue, lock or wall-clock checks.
    timeline_path, radio = root / "timeline.jsonl", root / "mesh.txt"
    lines = timeline_path.read_text().splitlines(keepends=True)
    prompt = "open-br> "
    clean = radio.read_text()
    commands = clean.split(prompt)
    closed = lambda **options: report(root, root, "soak", closed_loss=True, **options)
    reject(closed)
    mark_mesh_losses(lines, commands, [(981, "m")])
    lines[-1] = json.dumps(dict(json.loads(lines[-1]), probe_anomalies=1)) + "\n"
    timeline_path.write_text("".join(lines))
    radio.write_text(prompt.join(commands))

    final = json.loads(lines[-1])
    assert final["completed"] is True and final["probe_anomalies"] == 1
    health = fleet({board: root / (board + ".log") for board in TASKS}, root, 172800, 330)
    assert health["health_checks_passed"] is True
    tool = Path(__file__).resolve().parents[1] / "tools/soak_report.py"
    cli = [sys.executable, str(tool), "soak", str(root), "--build-root", str(root)]
    for options in ([], ["--progress"]):
        failed = subprocess.run(cli + options, capture_output=True, text=True)
        assert failed.returncode == 2 and not failed.stdout
        assert "unexpected timeline event or unsuccessful probe" in failed.stderr
    result = subprocess.run(cli + ["--progress", "--diagnose-loss"], capture_output=True, text=True)
    assert result.returncode == 1 and not result.stderr
    diag = json.loads(result.stdout)
    assert diag["diagnostic_only"] is True and diag["passed"] is False and not diag["health_issues"]
    assert diag["samples"] == 577 and diag["observed_span_s"] >= 172800
    probes = diag["probes"]
    assert [(e["round"], e["direction"]) for e in probes["mesh_losses"]] == [(981, "m")]
    assert probes["mesh_losses"][0]["sample_bounds"] == [98, 99]
    assert not activity(root, root, "soak", limit=98)["loss_intervals"]
    comparison = activity(root, root, "soak")
    event, = comparison["loss_intervals"]
    assert comparison["diagnostic_only"] and comparison["intervals"] == 576
    assert event["sample_bounds"] == [98, 99] and event["losses"] == 1
    for board, row in probes["mesh_losses"][0]["interval_ip"].items():
        if row is not None:
            assert {k: v["value"] for k, v in event["boards"][board].items()} == row
    directions = probes["mesh_losses"][0]["interval_mesh"]
    assert directions["mp10_to_p4"] == dict(cli_sent=10, cli_received=9, requests_observed=None, replies_observed=None)
    assert directions["p4_to_mp10"]["cli_received"] == 10
    assert probes["mesh_replies"] == 11519 and probes["wired_replies"] == 23040
    complete = closed()
    assert complete["diagnostic_only"] and not complete["passed"] and not complete["health_issues"]
    assert complete["probes"] == probes and complete["end"] == final["utc"]
    reject(lambda: closed(boundary={}))
    for flags in (["--progress"], ["--followed-by", str(root)], ["--diagnose-loss"]):
        failed = subprocess.run(cli + ["--closed-loss", *flags], capture_output=True)
        assert failed.returncode == 2 and not failed.stdout

    def inconsistent(path, *versions):
        original = path.read_text()
        try:
            for text in versions:
                path.write_text(text)
                reject(closed)
        finally:
            path.write_text(original)

    extra = lines.copy()
    mark_mesh_losses(extra, commands.copy(), [(981, "p")])
    inconsistent(timeline_path, "".join(lines[:-1]), "".join(lines + lines[-1:]),
                 "".join(lines[:-1]) + json.dumps(dict(final, probe_anomalies=0)) + "\n", "".join(extra))
    inconsistent(radio, clean, radio.read_text() + mesh("fd33::1", 0), radio.read_text()[:-2])
    lan = root / "wired.txt"
    inconsistent(lan, lan.read_text() + wired(0, "fd22::1", 8))

    # Keep the mesh failure at 981 and lose the first Waveshare echo in
    # the last pair. The closing sample brackets both MP10 status polls.
    gateway = root / "mp10.log"
    saved = {path: path.read_text() for path in (timeline_path, lan, gateway, radio)}
    mixed = lines.copy()
    last = json.loads(mixed[-3])
    assert last["probes"] == 5759 and last["results"]["w1232"] is True
    last["results"]["w1232"] = False
    mixed[-3] = json.dumps(last) + "\n"
    mixed[-1] = json.dumps(dict(final, probe_anomalies=2)) + "\n"
    def lost_first(raw, size):
        pair = raw.splitlines(keepends=True)
        assert pair[0].startswith(f"{size+48}=") and "icmp_seq=1" in pair[2]
        pair[1] = pair[2].split()[0] + " Request timeout for seq 0\n"
        pair[2] = pair[2].replace(".005759 ", ".037759 ")
        pair[5] = pair[5].replace("2 packets received, 0.0%", "1 packets received, 50.0%")
        pair[6] = pair[6].replace("30.000/31.000/32.000/1.000", "32.000/32.000/32.000/nan")
        return "PING6(" + "".join(pair)

    prefix, small, large = saved[lan].rsplit("PING6(", 2)
    wire = prefix + "PING6(" + small + lost_first(large, 1232)
    assert saved[gateway].count(" replies=23040 denied=") == 2
    diagnose = lambda: closed(diagnose_wired=True)
    options = ["--closed-loss", "--diagnose-wired"]
    try:
        timeline_path.write_text("".join(mixed))
        lan.write_text(wire)
        reject(diagnose)  # No shortfall in the closing interval.
        for replies in (23038, 23039):
            gateway.write_text(saved[gateway].replace(" replies=23040 denied=", f" replies={replies} denied="))
            if replies == 23038:
                reject(diagnose)
        reject(report, root, root, "soak")
        reject(closed)
        reject(lambda: closed(diagnose_wired=True, boundary={}))
        for flags in (["--progress"], ["--followed-by", str(root)]):
            failed = subprocess.run(cli + options + flags, capture_output=True)
            assert failed.returncode == 2 and not failed.stdout
        result = subprocess.run(cli + options, capture_output=True, text=True)
        assert result.returncode == 1 and not result.stderr, result.stderr
        combined = json.loads(result.stdout)
        assert combined["diagnostic_only"] and not combined["passed"] and not combined["health_issues"]
        assert combined["samples"] == 577 and combined["end"] == final["utc"]
        observed = combined["probes"]
        assert observed["mesh_losses"] == probes["mesh_losses"] and observed["mesh_replies"] == 11519
        assert observed["wired_replies"] == 23039 and observed["wired_1232_replies"] == 11519
        loss, = observed["wired_losses"]
        assert (loss["round"], loss["board"], loss["payload"], loss["seq"]) == (5759, "waveshare", 1232, 0)
        assert loss["sample_bounds"] == [575, 576]
        assert loss["interval_forwarding"]["mp10"]["replies"] == 39
        lan.write_text(wire + wired(0, "fd22::1", 8))
        reject(diagnose)

        # Count distinct failed rounds, even if multiple probes fail together.
        overlap = mixed.copy()
        last["results"]["s8"] = False
        overlap[-3] = json.dumps(last) + "\n"
        simultaneous = commands.copy()
        mark_mesh_losses(overlap, simultaneous, [(5759, "p")])
        timeline_path.write_text("".join(overlap))
        radio.write_text(prompt.join(simultaneous))
        lan.write_text(prefix + lost_first(small, 8) + lost_first(large, 1232))
        # Two wired misses need two missing replies, not one per failed
        # round. The simultaneous mesh loss does not affect forwarding.
        reject(diagnose)
        gateway.write_text(saved[gateway].replace(" replies=23040 denied=", " replies=23038 denied="))
        multiple = diagnose()
        assert multiple["diagnostic_only"] and not multiple["passed"]
        obs = multiple["probes"]
        assert obs["mesh_replies"] == 11518 and obs["wired_replies"] == 23038
        assert obs["wired_8_replies"] == obs["wired_1232_replies"] == 11519
        assert [(e["board"], e["payload"]) for e in obs["wired_losses"]] == [("s3", 8), ("waveshare", 1232)]
        earlier, concurrent = obs["mesh_losses"]
        assert earlier == probes["mesh_losses"][0] and concurrent["direction"] == "p"
        for event in [concurrent, *obs["wired_losses"]]:
            assert event["round"] == 5759 and event["sample_bounds"] == [575, 576]
            assert event["interval_forwarding"]["mp10"]["replies"] == 38
            assert event["interval_mesh"]["p4_to_mp10"]["cli_received"] == 9
            assert event["interval_mesh"]["mp10_to_p4"]["cli_received"] == 10
        overlap[-1] = json.dumps(dict(final, probe_anomalies=3)) + "\n"
        reject(lambda: timeline(overlap, "soak", closed_loss=True, mesh_losses={}, wired_losses={}))
    finally:
        for path, contents in saved.items():
            path.write_text(contents)
    print("PASS  closed mixed loss reconciles both streams, failed rounds and closing gateway counters")

    # The closing UTC sample is 3 s late. Seven seconds short is at the
    # permitted clock offset limit, but still fails the full uptime check.
    p4 = root / "p4.log"
    original = p4.read_text()
    def short(seconds):
        return original.replace("uptime_s=172800 uptime=2d00h00m00s",
                                f"uptime_s={172800-seconds} uptime=1d23h59m{60-seconds:02d}s").replace(
                                    "sample_s=172800", f"sample_s={172800-seconds}")
    inconsistent(p4, short(8))
    p4.write_text(short(7))
    result = subprocess.run(cli + ["--closed-loss"], capture_output=True, text=True)
    assert result.returncode == 1 and not result.stderr, result.stderr
    final_report = json.loads(result.stdout)
    assert final_report["diagnostic_only"] and not final_report["passed"]
    assert final_report["clocks"]["p4"]["span_margin_s"] == -7
    assert final_report["health_issues"] == ["p4"] and final_report["probes"] == probes
    p4.write_text(original)
    assert not (root / "validated.json").exists()
    print("PASS  closed loss requires one corroborated timeout and exact tails, retains P4 shortfall")
    print("PASS  single mesh loss at round 981 of 5760 is diagnostic only, strict replay rejected")


# Exercise both full durations across local midnights. In the seven-day
# case slow the second reply of the first pair every thousand rounds.
def exercise_capture(root, mode, *, paired=False, offset=0, padded=False):
    span, interval = MODES[mode]
    btmf = mode == "endurance" and not paired
    prior = MODES["soak"][0] // interval if paired and mode == "endurance" else 0
    rounds = span // 30
    # Independent mesh senders. One wraps exactly between the two runs.
    starts = (65536 - MODES["soak"][0] // 30, 123) if paired else (0, 0)
    prior_rounds = prior * interval // 30
    lines = list(events(mode, (prior + 1) * interval if prior else offset, 12 if padded else 3))
    (root / "timeline.jsonl").write_text("\n".join(lines) + "\n")
    for i, board in enumerate(TASKS, 1):
        if btmf:
            build = root / ("build-p4-btmf" if board == "p4" else "build-btmf-" + board)
        else:
            build = root / ("build-p4-router" if board == "p4" else "build-" + board)
        build.mkdir()
        extended = btmf and board == "s3"
        image = board.encode() + (b" mac_unknown=%lu mac_sec=%lu" if extended else b"")
        (build / "open_br_ping.elf").write_bytes(image)
        digest = hashlib.sha256(image).hexdigest()
        with (root / (board + ".log")).open("w") as log:
            for n in range(span // interval + 1):
                bracket = status(board, i, (n + prior) * 10).replace("0" * 64, digest)
                tick = n + prior + int(bool(prior))
                uptime = tick * interval
                if padded:
                    # Model the entire permitted negative offset on P4.
                    # Carry the original stage's drift across the handoff.
                    if board == "p4":
                        uptime -= (10 if prior else 0) + 10 * n * interval // span
                    if n * interval == span:
                        uptime += 12
                health = record(board, tick, uptime_s=uptime)
                if paired and board == "p4":
                    health = health.replace("alloc_blocks=20", "alloc_blocks=20 usb_ready=1 usb_fault=0 usb_halted=0"
                                            " usb_disconnects=0 usb_errors=0 usb_overflows=0 usb_tx_failures=0"
                                            " usb_attempts=0 usb_reopens=0 usb_restore_requests=0")
                if btmf and board in ("mp10", "s3"):
                    # One lost MP10 read makes both surrounding deltas unknown.
                    block = (f"mac_tx={n*60} mac_rx={n*70} mac_ack_req={n*51} mac_acked={n*49} "
                             f"mac_direct_exp={n*2} mac_indirect_exp=0 mac_cca=0 mac_abort=0 "
                             f"mac_busy=0 mac_dup={n} mac_fcs=0")
                    if extended:
                        block += f" mac_unknown={int(n > 100)} mac_sec={2 * int(n > 100)}"
                    if board == "mp10" and n == 100:
                        block = "mac_counters=unavailable"
                    block += " rcp_timeout=0 rcp_reset=0 rcp_restore=0 spinel_parse=0"
                    block += f" echo32_req={n*10} echo32_reply={n*9}"
                    health = health.replace(" sample_s=", f" {block} sample_s=")
                if board == "waveshare":
                    health = health.replace("role=router", "role=leader")
                log.write(bracket + health + bracket)
    with (root / "wired.txt").open("w") as lan, (root / "mesh.txt").open("w") as radio:
        for row in map(json.loads, lines):
            if "probes" not in row:
                continue
            n = row["probes"]
            when = datetime.fromisoformat(row["utc"]) - timedelta(hours=8, seconds=5)
            for j, size in enumerate((8, 1232) if n % 2 else (1232, 8)):
                text = wired(0, f"fd22::{j+1}", size)
                delayed = mode == "endurance" and j == 0 and n % 1000 == 0
                if delayed:
                    text = text.replace("time=32.000 ms", "time=1000.000 ms").replace(
                        "30.000/31.000/32.000/1.000", "30.000/515.000/1000.000/485.000")
                for seq in range(2):
                    stamp = when + timedelta(seconds=j*2 + seq, microseconds=n)
                    if delayed and seq == 1:
                        stamp += timedelta(milliseconds=970)
                    text = text.replace(f"12:00:0{seq}.000000", stamp.strftime("%H:%M:%S.%f"))
                lan.write(text)
                radio.write(mesh(f"fd33::{j+1}", (starts[j] + prior_rounds + n) % 65536))
    if paired:
        return
    if btmf:
        reject(report, root, root, mode)
        tool = Path(__file__).resolve().parents[1] / "tools/soak_report.py"
        output = subprocess.check_output([sys.executable, str(tool), mode, str(root),
                                          "--build-root", str(root), "--btmf"], text=True)
        result = json.loads(output)
        assert result["build_profile"] == "btmf"
    else:
        result = report(root, root, mode)
        assert result["build_profile"] == "baseline"
        legacy = inspect_boot(root, root, mode)
        assert legacy["diagnostic_only"] and not legacy["passed"] and not any(legacy["boot_id_coverage"].values())
    probes = result["probes"]
    assert result["p4_usb_intervals_observed"] == 0 and result["p4_usb_delta"] is None
    assert result["passed"] and probes["wired_replies"] == 4 * rounds
    assert result["forwarding"]["mp10"]["replies"] == 4 * rounds
    latency = probes["latency"]
    assert len(latency) == 6 and all(stream["count"] == rounds for stream in latency.values())
    assert probes["wired_interim_timeouts"] == 0
    if mode == "endurance":
        assert probes["wired_at_least_1s"] == latency["wired_s3_1232"]["at_least_1s"] == 21
        assert [e["round"] for e in probes["slowest_wired_at_least_1s"]] == list(range(0, 10000, 1000))
        event = probes["slowest_wired_at_least_1s"][1]
        assert event["sample_bounds"] == [100, 101]
        assert result["echo32_intervals_observed"] == dict(s3=2016, waveshare=0, mp10=2016, p4=0)
        assert event["interval_echo32"]["mp10"] == dict(echo32_req=10, echo32_reply=9)
        assert event["interval_echo32"]["p4"] is None
        assert event["interval_mesh"]["mp10_to_p4"] == dict(
            cli_sent=10, cli_received=10, requests_observed=None, replies_observed=9)
        assert event["interval_mesh"]["p4_to_mp10"]["requests_observed"] == 10
        assert result["mac_intervals_observed"] == dict(s3=2016, waveshare=0, mp10=2014, p4=0)
        assert not result["rcp_coverage_complete"]
        assert result["rcp_intervals_observed"] == dict(s3=2016, waveshare=0, mp10=2016, p4=0)
        assert result["rcp_delta"]["p4"] is None and event["interval_rcp"]["waveshare"] is None
        assert event["interval_rcp"]["mp10"] == result["rcp_delta"]["mp10"] == dict(
            rcp_timeout=0, rcp_reset=0, rcp_restore=0, spinel_parse=0)
        assert event["interval_mac"]["s3"]["mac_direct_exp"] == 2
        assert event["interval_mac"]["s3"]["mac_unknown"] == 1
        assert event["interval_mac"]["s3"]["mac_sec"] == 2
        assert "mac_sec" not in probes["slowest_wired_at_least_1s"][2]["interval_mac"]["mp10"]
        assert all(event["interval_mac"][k] is None for k in ("mp10", "p4", "waveshare"))
        assert probes["slowest_wired_at_least_1s"][2]["interval_mac"]["mp10"]["mac_dup"] == 1
        assert event["interval_forwarding"] == {"mp10": dict(requests=0, replies=40),
                                                "p4": dict(requests=40, replies=0)}
        return
    assert not any(result["mac_intervals_observed"].values())
    assert not any(result["rcp_intervals_observed"].values()) and not result["rcp_coverage_complete"]
    path = root / "s3.log"
    original = path.read_text()
    block = " mac_counters=unavailable rcp_timeout=1 rcp_reset=0 rcp_restore=0 spinel_parse=0"
    path.write_text(original.replace(" sample_s=", block + " sample_s=").replace("rcp_timeout=1", "rcp_timeout=0", 1))
    failed = report(root, root, mode)
    assert not failed["passed"] and failed["health_issues"] == ["s3"]
    assert failed["rcp_delta"]["s3"]["rcp_timeout"] == 1
    path.write_text(original)
    assert probes["wired_at_least_1s"] == 0
    assert probes["slowest_wired_at_least_1s"] == []
    # These replies fit the 30 s window but the first predates the health sample.
    path = root / "wired.txt"
    raw = path.read_text()
    path.write_text(raw.replace("15:59:50.000000", "15:59:48.000000", 1))
    reject(report, root, root, "soak")
    path.write_text(raw)
    assert not report(root, root, "soak", progress=True)["passed"]
    reject(report, root, root, "endurance")
    mesh_path = root / "mesh.txt"
    original = mesh_path.read_text()
    with mesh_path.open("a") as radio:
        radio.write("unexpected extra traffic")
    reject(report, root, root, "soak")
    mesh_path.write_text(original)


for mode in ("soak", "endurance"):
    with tempfile.TemporaryDirectory() as tmp:
        exercise_capture(Path(tmp), mode)
    print(f"PASS  full synthetic {mode} replay checks health, timing, traffic and latency")


def probe_boundary(root, seq, *, host="fd11::1", peers=("fd22::1", "fd22::2"), targets=("fd33::1", "fd33::2")):
    # Each variant passes as a standalone round. Only the ordered comparison
    # at the handoff can detect swapping or replacing one of these endpoints.
    lan = wired(0, peers[0], 1232) + wired(2, peers[1], 8)
    (root / "wired.txt").write_text(lan.replace("fd11::1", host))
    (root / "mesh.txt").write_text(mesh(targets[0], seq[0]) + mesh(targets[1], seq[1]))
    edge = {}
    verify_probes(root, 1, routes=("fd11::/64", "fd22::/64"), boundary=edge)
    return edge


a = dict(t=10, code=1, counters=dict(ip_tx_ok=30, ip_rx_ok=32, ip_tx_err=2, ip_rx_err=1))
b = dict(t=310, code=1, counters=dict(ip_tx_ok=33, ip_rx_ok=36, ip_tx_err=2, ip_rx_err=2))
assert ip_delta(a, b, 300) == dict(ip_tx_ok=3, ip_rx_ok=4, ip_tx_err=0, ip_rx_err=1)
for bad in (dict(b, t=311), dict(b, t=10), dict(b, code=2), dict(b, counters={}),
            dict(b, counters=dict(b["counters"], ip_tx_err=1))):
    assert ip_delta(a, bad, 300) is None


def exercise_mesh_loss(root, follow):
    # Two closed intervals, with losses immediately on either side of a poll.
    root.mkdir()
    for board in TASKS:
        name = board + ".log"
        blocks = (follow / name).read_text().split("app_elf_sha256=", 7)
        (root / name).write_text("app_elf_sha256=".join(blocks[:7]))
    timeline_path, radio = root / "timeline.jsonl", root / "mesh.txt"
    lines = (follow / timeline_path.name).read_text().splitlines(keepends=True)[:24]
    (root / "wired.txt").write_bytes((follow / "wired.txt").read_bytes())
    prompt = "open-br> "
    raw = (follow / radio.name).read_text().split(prompt, 40)[:40]

    def capture(losses, *, timeline_only=False):
        updated, commands = lines.copy(), raw.copy()
        mark_mesh_losses(updated, commands, losses)
        timeline_path.write_text("".join(updated))
        if not timeline_only:
            radio.write_text("".join(command + prompt for command in commands))

    def replay(diagnose=True):
        return report(root, follow, "endurance", progress=True, diagnose_loss=diagnose)

    losses = [(9, "m"), (10, "p")]
    capture(losses)
    reject(replay, False)
    result = replay()
    assert result["passed"] is False and result["diagnostic_only"] is True
    probes = result["probes"]
    assert probes["mesh_replies"] == 38 and probes["wired_replies"] == 80
    assert probes["latency"]["mp10_to_p4"]["count"] == probes["latency"]["p4_to_mp10"]["count"] == 19
    assert [(e["round"], e["direction"], e["sample_bounds"]) for e in probes["mesh_losses"]] == [
        (9, "m", [0, 1]), (10, "p", [1, 2])]
    for event in probes["mesh_losses"]:
        assert event["other_direction_ms"] == 32
        assert event["interval_ip"] == {
            board: dict(ip_tx_ok=1, ip_rx_ok=1, ip_tx_err=0, ip_rx_err=0) for board in TASKS}
        assert event["interval_forwarding"] == {"mp10": dict(requests=0, replies=40),
                                                "p4": dict(requests=40, replies=0)}
    # The remaining second fits two fast successes, but not a 1 s timeout
    # followed by the other sender's 32 ms success.
    early = timeline_path.read_text().splitlines(keepends=True)
    row = json.loads(early[11])
    assert row["probes"] == 9
    row["utc"] = (datetime.fromisoformat(row["utc"]) - timedelta(seconds=1)).isoformat()
    early[11] = json.dumps(row) + "\n"
    timeline_path.write_text("".join(early))
    reject(replay)
    for changed in ([], [(9, "p"), (10, "m")], [(8, "m"), (10, "p")]):
        capture(changed, timeline_only=True)
        reject(replay)
    capture([])
    capture(losses, timeline_only=True)
    reject(replay)
    print("PASS  mesh losses require matching timeline and raw commands and cannot qualify a run")

    # Round 19 closes the second interval. Keep both mesh losses.
    capture(losses)
    rows = timeline_path.read_text().splitlines(keepends=True)
    assert json.loads(rows[-2])["probes"] == 19
    rows[-2] = rows[-2].replace('"w1232": true', '"w1232": false')
    timeline_path.write_text("".join(rows))
    lan = root / "wired.txt"
    pairs = lan.read_text().split("PING6(", 41)
    pair = pairs[40].splitlines(keepends=True)
    pair[1] = pair[2].split()[0] + " Request timeout for seq 0\n"
    pair[2] = pair[2].replace(".000019 ", ".032019 ")
    pair[5] = pair[5].replace("2 packets received, 0.0%", "1 packets received, 50.0%")
    pair[6] = pair[6].replace("30.000/31.000/32.000/1.000", "32.000/32.000/32.000/nan")
    pairs[40] = "".join(pair)
    lan.write_text("PING6(".join(pairs))

    def diagnostic():
        return report(root, follow, "endurance", progress=True, diagnose_loss=True, diagnose_wired=True)

    reject(diagnostic)  # full reply counters still present
    reject(lambda: gaps(root, follow, "endurance"))
    gateway = root / "mp10.log"
    before = gateway.read_text()
    last = re.findall(r" replies=(\d+) denied=", before)[-1]
    for deficit in (2, 1):
        gateway.write_text(before.replace(f" replies={last} denied=", f" replies={int(last)-deficit} denied="))
        if deficit == 2:
            reject(diagnostic)
    reject(replay)
    result = diagnostic()
    assert result["diagnostic_only"] and not result["passed"]
    assert result["probes"]["wired_replies"] == 79 and result["probes"]["mesh_replies"] == 38
    loss, = result["probes"]["wired_losses"]
    assert loss["sample_bounds"] == [1, 2] and loss["interval_forwarding"]["mp10"]["replies"] == 39
    assert not any(result["frag_intervals_observed"].values())
    assert all(window is None for window in loss["interval_frag_timeouts"].values())
    # Add one peer timeout to the second closed interval. An empty
    # report on the first two polls establishes a retained baseline.
    elf = follow / "build-waveshare/open_br_ping.elf"
    peer = root / "waveshare.log"
    original_image, original_log = elf.read_bytes(), peer.read_text()
    image = original_image + b"\0fragtimeouts\0frag_timeouts total=%lu entries=%s\n\0"
    empty = "frag_timeouts total=0 entries=-"
    clocks = [int(t) for t in re.findall(r"health uptime_s=(\d+)", original_log)]
    tick = (clocks[2] - 5) * 1000
    timeout = f"frag_timeouts total=1 entries=r{tick:08x}beef0000abcd0070"
    try:
        reports = iter([empty, empty, timeout])
        def append_history(match):
            line = match[0]
            entry = next(reports)
            if entry == timeout:
                line = line.replace("ip_rx_err=0", "ip_rx_err=1")
            return line + "\n" + entry
        rows = re.sub(r"ot_counters [^\n]+", append_history, original_log)
        peer.write_text(rows)
        reject(diagnostic)
        elf.write_bytes(image)
        rows = rows.replace(hashlib.sha256(original_image).hexdigest(), hashlib.sha256(image).hexdigest())
        peer.write_text(rows)
        replayed = diagnostic()
        assert replayed["health_issues"] == ["waveshare"] and not replayed["passed"]
        timing = gaps(root, follow, "endurance")
        assert timing["diagnostic_only"] and not timing["passed"] and timing["health_issues"] == ["waveshare"]
        event, = [e for e in timing["events"] if e["wired_loss"]]
        assert event["wired_loss"] and event["round"] == 19 and event["board"] == "waveshare"
        assert timing["unavailable_gaps"] == [dict(round=19, board="s3")]
        prior = gaps(root, follow, "endurance", limit=19)
        assert all(e["round"] < 19 and not e["wired_loss"] for e in prior["events"])
        assert replayed["frag_intervals_observed"] == dict(waveshare=2, mp10=0, p4=0, s3=0)
        loss, = replayed["probes"]["wired_losses"]
        assert loss["interval_frag_timeouts"]["waveshare"] == dict(request=1, reply=0)
        assert loss["interval_ip"]["waveshare"]["ip_rx_err"] == 1
        assert replayed["probes"]["mesh_losses"][0]["interval_frag_timeouts"]["waveshare"] == dict(request=0, reply=0)
        assert "beef0000abcd" not in json.dumps(replayed)
        peer.write_text(rows.replace(empty + "\n", "", 1))
        reject(diagnostic)
    finally:
        elf.write_bytes(original_image)
        peer.write_text(original_log)
    print("PASS  wired loss requires matching raw ping, timeline and gateway reply deficit")
    print("PASS  fragment histories require matching firmware and complete polls and preserve IP failure")


with tempfile.TemporaryDirectory() as tmp:
    soak, follow = Path(tmp) / "first", Path(tmp) / "next"
    for directory, mode in ((soak, "soak"), (follow, "endurance")):
        directory.mkdir()
        exercise_capture(directory, mode, paired=True)
    tool = Path(__file__).resolve().parents[1] / "tools/soak_report.py"
    output = subprocess.check_output([sys.executable, str(tool), "soak", str(soak),
                                      "--build-root", str(soak), "--followed-by", str(follow)], text=True)
    result = json.loads(output)
    assert result["passed"] and result["unobserved_gap_s"] == 297
    assert result["mesh_sequences_continuous"] is True
    assert not result["diagnostic_only"]
    assert result["handoff_frag_timeouts"] == dict.fromkeys(TASKS)
    assert result["handoff_queue_events"] == dict.fromkeys(TASKS)
    # Both stages can pass alone while disagreeing across the idle interval.
    elf = soak / "build-mp10/open_br_ping.elf"
    old = elf.read_bytes()
    new = old + b"\0echoqueue\0echo_queue total=%lu entries=%s\n\0" + b"\0fragtimeouts\0frag_timeouts total=%lu entries=%s\n\0"
    logs = [directory / "mp10.log" for directory in (soak, follow)]
    originals = [path.read_text() for path in logs]
    queue = "echo_queue total=1 entries=beef00000000w"
    def with_history(text, entry, queued=queue):
        text = text.replace(hashlib.sha256(old).hexdigest(), hashlib.sha256(new).hexdigest())
        return re.sub(r"ot_counters [^\n]+", lambda m: m[0] + "\n" + queued + "\n" + entry, text)
    initial = "r00000000beef0000abcd0070"
    added = f"p{172900000:08x}beef0001abce0070"
    try:
        elf.write_bytes(new)
        logs[0].write_text(with_history(originals[0], "frag_timeouts total=1 entries=" + initial))
        logs[1].write_text(with_history(originals[1], "frag_timeouts total=2 entries=" + initial + added))
        paired = transition(soak, follow, soak)
        assert paired["handoff_frag_timeouts"]["mp10"] == 1
        assert paired["handoff_queue_events"]["mp10"] == 0
        assert "beef" not in json.dumps(paired)
        # Retain a queue-only second stage. The fragment gap is unknown.
        extended = queue.replace("total=1", "total=2") + f"beef{172900000:08x}q"
        logs[1].write_text(with_history(originals[1], "", extended))
        queued = transition(soak, follow, soak)
        assert queued["handoff_queue_events"]["mp10"] == 1
        assert queued["handoff_frag_timeouts"]["mp10"] is None
        logs[1].write_text(with_history(originals[1], "", "echo_queue total=0 entries=-"))
        try:
            transition(soak, follow, soak)
        except ValueError as exc:
            assert "echo_queue total decreased" in str(exc), exc
        else:
            raise AssertionError("queue counter reset accepted between stages")
        logs[1].write_text(with_history(originals[1], "frag_timeouts total=0 entries=-"))
        try:
            transition(soak, follow, soak)
        except ValueError as exc:
            assert "fragment timeout total decreased" in str(exc), exc
        else:
            raise AssertionError("fragment counter reset accepted between stages")
    finally:
        elf.write_bytes(old)
        for path, original_log in zip(logs, originals):
            path.write_text(original_log)
    print("PASS  paired replay counts idle queue events and fragment timeouts and rejects hidden resets")
    # Counters and clocks remain continuous. A reset or panic between
    # streams is still disqualifying before the first follow-up poll.
    peer = follow / "mp10.log"
    original = peer.read_text()
    for marker in ("open-br> ESP-ROM:esp32s3-20210327", "Guru Meditation Error: Core 0 panic",
                   *uart_faults, *("open-br> " + fault for fault in uart_faults)):
        peer.write_text("open-br>\n" + marker + "\n" + original)
        for progress_only in (True, False):
            try:
                transition(soak, follow, soak, progress=progress_only)
            except ValueError as exc:
                assert "mp10: boot, panic or UART fault at handoff" in str(exc), exc
            else:
                raise AssertionError("follow-up fault before first poll accepted")
    peer.write_text(original)
    print("PASS  boot, panic or UART fault before the first follow-up poll disqualifies paired replay")
    for stage in ("soak", "endurance"):
        assert result[stage]["utc_span_margin_s"] == 3
        assert result[stage]["p4_usb_intervals_observed"] == MODES[stage][0] // 300
        assert result[stage]["p4_usb_delta"]["usb_reopens"] == 0
        for timing in result[stage]["clocks"].values():
            assert timing["uptime_span_s"] == MODES[stage][0] and timing["span_margin_s"] == 0
            assert timing["uptime_minus_utc_s"] == timing["min_offset_s"] == -3
            assert timing["max_offset_s"] == 0
    # Run the real file observer against all three complete synthetic
    # captures. Only the fresh 48-hour + seven-day pair may qualify.
    failed = Path(tmp) / "failed"
    failed.mkdir()
    exercise_capture(failed, "soak", paired=True, offset=-172860)
    exercise_completed_loss(failed)
    output_dir = Path(tmp) / "observer"
    observer = tool.with_name("watch_soak.py")
    subprocess.run([sys.executable, str(observer), str(soak), str(follow), str(output_dir),
                    "--after-loss", str(failed), "--build-root", str(soak)], check=True, timeout=120)
    for name in ("prior-checkpoint", "prior-failed", "checkpoint", "handoff"):
        state = json.loads((output_dir / (name + ".json")).read_text())
        assert state["diagnostic_only"] and not state["passed"]
    assert json.loads((output_dir / "soak.json").read_text()) == result["soak"]
    assert json.loads((output_dir / "final.json").read_text()) == result
    print("PASS  observer isolated the failed run and verified the full fresh soak and week")
    exercise_mesh_loss(Path(tmp) / "loss", follow)
    # A completed soak and only the first closed five-minute follow-up
    # interval can diagnose the boundary. Never report a seven-day pass.
    partial = Path(tmp) / "partial"
    partial.mkdir()
    for name in ("wired.txt", "mesh.txt"):
        (partial / name).write_bytes((follow / name).read_bytes())
    lines = (follow / "timeline.jsonl").read_text().splitlines(keepends=True)
    (partial / "timeline.jsonl").write_text("".join(lines[:13]))
    for board in TASKS:
        name = board + ".log"
        blocks = (follow / name).read_text().split("app_elf_sha256=", 5)
        (partial / name).write_text("app_elf_sha256=".join(blocks[:5]))
    cmd = [sys.executable, str(tool), "soak", str(soak), "--build-root", str(soak),
           "--followed-by", str(partial)]
    refused = subprocess.run(cmd + ["--wait-sample"], capture_output=True, text=True)
    assert refused.returncode == 2 and "--wait-sample requires --progress" in refused.stderr
    early = subprocess.run(cmd + ["--progress", "--wait-sample"], capture_output=True, text=True)
    assert early.returncode == 1, early.stderr
    progress = json.loads(early.stdout)
    assert progress["diagnostic_only"] and not progress["passed"] and progress["soak"]["passed"]
    assert progress["unobserved_gap_s"] == 297 and progress["mesh_sequences_continuous"]
    assert progress["endurance"]["samples"] == 2 and not progress["endurance"]["passed"]
    assert progress["endurance"]["clocks"]["p4"]["span_margin_s"] == 300 - MODES["endurance"][0]
    reject(transition, soak, partial, soak)
    for board in TASKS:
        changed = partial / (board + ".log")
        changed.write_text(changed.read_text().replace("partition=123", "partition=456"))
    bad = subprocess.run(cmd + ["--progress"], capture_output=True, text=True)
    assert bad.returncode == 2 and not bad.stdout and "changed between runs" in bad.stderr
    print("PASS  early handoff diagnostics cannot qualify a partial follow-up")
    assert not any(value in output for value in ("fd11", "fd22", "fd33", "first_seq", "last_seq", "endpoints"))
    # Both stages can look healthy individually even after a complete
    # USB disconnect and recovery between the last and first samples.
    path = follow / "p4.log"
    unchanged = path.read_text()
    recovered = unchanged
    for key in ("usb_disconnects", "usb_attempts", "usb_reopens"):
        recovered = recovered.replace(key + "=0", key + "=1")
    path.write_text(recovered)
    try:
        transition(soak, follow, soak)
    except ValueError as exc:
        assert "p4: discontinuous health at handoff" in str(exc), exc
    else:
        raise AssertionError("USB recovery between stages accepted")
    path.write_text(unchanged)
    print("PASS  paired replay catches P4 USB recovery between two clean stages")
    # Each stage has a constant reading, with one recovery only in the gap.
    for directory, restores in ((soak, 0), (follow, 1)):
        path = directory / "s3.log"
        block = f" mac_counters=unavailable rcp_timeout=0 rcp_reset=0 rcp_restore={restores} spinel_parse=0"
        path.write_text(path.read_text().replace(" sample_s=", block + " sample_s="))
    try:
        transition(soak, follow, soak)
    except ValueError as exc:
        assert "s3: discontinuous health at handoff" in str(exc), exc
    else:
        raise AssertionError("Spinel recovery between runs accepted")
    path.write_text(path.read_text().replace("rcp_restore=1", "rcp_restore=0"))
    # Same role, locator and partition at both endpoints. The installed
    # legacy counter format still reveals a detach and return in the gap.
    peer = follow / "mp10.log"
    unchanged = peer.read_text()
    peer.write_text(unchanged.replace("mle_detached=0", "mle_detached=1")
                    .replace("mle_router=1", "mle_router=2").replace("mle_part_chg=0", "mle_part_chg=2"))
    try:
        transition(soak, follow, soak)
    except ValueError as exc:
        assert "mp10: discontinuous health at handoff" in str(exc), exc
    else:
        raise AssertionError("transient topology change accepted between runs")
    peer.write_text(unchanged)
    print("PASS  paired replay detects a transient detach and return between stable stages")
    # Exercise the boundary independently of the expensive packet replays.
    first, second = result["soak"], result["endurance"]
    end = datetime.fromisoformat(first["end"])
    before = dict(last=end - timedelta(seconds=1))
    after = dict(first=end + timedelta(seconds=296))
    before.update(probe_boundary(Path(tmp), (65535, 41)))
    after.update(probe_boundary(Path(tmp), (0, 42)))
    for invalid in (dict(second, passed=False), dict(second, start=before["last"].isoformat())):
        reject(check_handoff, first, invalid, before, after)
    reject(check_handoff, first, second, before, dict(after, first=end + timedelta(seconds=330)))
    for edge, start, sampled in ((before, 0, 172800), (after, 173100, 604800)):
        edge["control"] = {board: {} for board in TASKS}
        edge["traces"] = {board: (123, [[0, 0, 0]]) for board in TASKS}
        edge["boards"] = {board: dict(expected_elf="a" * 64, segments=[dict(start_s=start, sampled_s=sampled)])
                          for board in TASKS}
    assert check_handoff(first, second, before, after) == 297
    for name, width in (("nd", 3), ("rio", 4)):
        before["control"]["p4"] = {name: ((1,) * width, (5,) * width)}
        reject(check_handoff, first, second, before, after)
        for i in range(width):
            start = [6] * width
            start[i] = 4
            after["control"]["p4"] = {name: (tuple(start), (7,) * width)}
            reject(check_handoff, first, second, before, after)
        after["control"]["p4"] = {name: ((5,) * width, (8,) * width)}
        assert check_handoff(first, second, before, after) == 297
        before["control"]["p4"] = {}
        reject(check_handoff, first, second, before, after)
        after["control"]["p4"] = {}
    assert mesh_sequences_continuous(before, after)
    for change in (dict(host="fd11::2"), dict(peers=("fd22::2", "fd22::1")),
                   dict(peers=("fd22::1", "fd22::3")), dict(targets=("fd33::2", "fd33::1")),
                   dict(targets=("fd33::3", "fd33::2"))):
        changed = dict(after, **probe_boundary(Path(tmp), (0, 42), **change))
        reject(check_handoff, first, second, before, changed)
    for seq in ((1, 42), (0, 43), (0, 0), (65535, 41), (42, 0)):
        changed = dict(after, **probe_boundary(Path(tmp), seq))
        assert not mesh_sequences_continuous(before, changed)
        assert check_handoff(first, second, before, changed) == 297
    after["boards"]["s3"]["expected_elf"] = "b" * 64
    reject(check_handoff, first, second, before, after)
    after["boards"]["s3"]["expected_elf"] = "a" * 64
    after["boards"]["s3"]["segments"][0]["start_s"] = 0
    reject(check_handoff, first, second, before, after)
    # A different partition can be steady in each stage separately.
    for board in TASKS:
        path = follow / (board + ".log")
        path.write_text(path.read_text().replace("partition=123", "partition=456"))
    try:
        transition(soak, follow, soak)
    except ValueError as exc:
        assert "topology or forwarding changed" in str(exc), exc
    else:
        raise AssertionError("changed partition accepted between runs")
    print("PASS  paired replay checks the gap, ordered endpoints, mesh sequence continuity and partition")

# The terminal poll is planned before starting either stage. No extra
# sample or completion record can be appended to repair a short run.
with tempfile.TemporaryDirectory() as tmp:
    soak, week = Path(tmp) / "soak", Path(tmp) / "week"
    retained = f"+03{MODES['soak'][0] * 1000:08x}"
    for directory, mode in ((soak, "soak"), (week, "endurance")):
        directory.mkdir()
        exercise_capture(directory, mode, paired=True, padded=True)
        for i, board in enumerate(TASKS, 1):
            elf = directory / ("build-p4-router" if board == "p4" else "build-" + board) / "open_br_ping.elf"
            old = hashlib.sha256(elf.read_bytes()).hexdigest()
            tag = "p4_boot_id" if board == "p4" else "uart_boot_id"
            image = board.encode() + tag.encode() + b"=%016llx\n\0"
            if board == "s3":
                image += b"req_seq\0reply_seq\0req_ms\0reply_ms\0 router_events=%lu router_log=\0"
            elf.write_bytes(image)
            path = directory / (board + ".log")
            text = path.read_text().replace(old, hashlib.sha256(image).hexdigest()).replace(
                "partition=123\n", f"partition=123\n{tag}={i:016x}\n")
            if board == "s3":
                fields = add_echo_history(" mac_counters=unavailable rcp_timeout=0 rcp_reset=0"
                                          " rcp_restore=0 spinel_parse=0 sample_s=", elf.parent)
                text = text.replace(" sample_s=", fields)
                # A router addition in the final soak interval remains in the ring all week.
                empty = " router_events=0 router_log=-"
                present = f" router_events=1 router_log={retained}"
                if directory == soak:
                    left, sep, right = text.rpartition(empty)
                    assert sep
                    text = left + present + right
                else:
                    text = text.replace(empty, present)
            path.write_text(text)
    strict = [sys.executable, str(tool.with_name("watch_soak.py")), str(soak), str(week),
              "--build-root", str(soak), "--require-boot-ids"]
    valid = Path(tmp) / "strict"
    subprocess.run([*strict, str(valid)], check=True)
    for stage in ("checkpoint", "soak", "handoff"):
        assert json.loads((valid / f"{stage}.json").read_text())["boot_id_coverage"] == dict.fromkeys(TASKS, True)
    result = json.loads((valid / "final.json").read_text())
    assert all(result["boot_id_coverage"].values())
    assert "0000000000000004" not in json.dumps(result)
    assert result["passed"] and result["unobserved_gap_s"] == 288
    for mode in ("soak", "endurance"):
        stage = result[mode]
        assert stage["utc_span_margin_s"] == 12
        assert stage["clocks"]["p4"]["span_margin_s"] == 2
        assert stage["probes"]["rounds"] == MODES[mode][0] // 30
    print("PASS  planned 12-second terminal delay covers a 10-second P4 offset in both full stages")

    path = week / "s3.log"
    original = path.read_text()
    path.write_text(original.replace(retained, retained.replace("+03", "+04")))
    assert inspect_boot(week, soak, "endurance")["passed"]
    changed = Path(tmp) / "changed-history"
    failed = subprocess.run([*strict, str(changed)], capture_output=True, text=True)
    assert failed.returncode == 2 and "router event history changed" in failed.stderr, failed.stderr
    assert (changed / "soak.json").exists()
    assert not (changed / "handoff.json").exists() and not (changed / "final.json").exists()
    path.write_text(original)
    print("PASS  paired replay rejects altered router history retained across two clean stages")

    # Every single stage is internally stable. Only the paired replay can
    # detect a boot change exactly at the transition.
    path = week / "p4.log"
    path.write_text(path.read_text().replace("p4_boot_id=0000000000000004", "p4_boot_id=0000000000000005"))
    changed = Path(tmp) / "changed"
    failed = subprocess.run([*strict, str(changed)], capture_output=True, text=True)
    assert failed.returncode == 2 and "p4: boot ID changed at handoff" in failed.stderr, failed.stderr
    assert (changed / "soak.json").exists()
    assert not (changed / "handoff.json").exists() and not (changed / "final.json").exists()
    print("PASS  paired boot evidence rejects a new P4 boot with continuous counters and clocks")
