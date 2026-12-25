"""Synthetic offline replay of staged and immediate withdrawals."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from planned_handoff import analyze

STAGED = """0.2 m 8 9 1
1 steer m
1.2 m 8 10 1
2.2 p 8 11 1
3.2 p 9 12 1
4.2 p 10 13 1
5 withdraw m
5.2 p 11 14 1
"""
IMMEDIATE = STAGED.replace("1 steer m", "1 withdraw m").replace("5 withdraw m\n", "")
STRADDLE = STAGED.replace("1 steer m\n", "").replace("5 withdraw m\n", "").replace("2.2 p", "2 withdraw m\n2.2 p")


def ping(lost=(), *, count=6):
    return "".join(f"12:00:{i:02d}.025 16 bytes from fd00::1, icmp_seq={i} hlim=254 time=25 ms\n"
                   for i in range(count) if i not in lost) + f"{count} packets transmitted, {count-len(lost)} packets received\n"


result = analyze(STAGED.splitlines(), ping())
assert result["gateway_vs_withdrawal"] == "before" and result["prewithdraw_paired_tail"] == 2
assert result["counter_streak"] == dict(first_poll_index=None, breaks=0,
                                         after_steer_s=None, before_withdrawal_s=None)
# The switch interval and the interval containing withdrawal cannot
# complete a streak, even if both carry exactly one request and reply.
crossing = STAGED.replace("1.2 m 8 10", "1.2 m 7 10").replace("0.2 m 8", "0.2 m 7")
assert analyze(crossing.splitlines(), ping())["counter_streak"] == result["counter_streak"]


def streak(steps):
    rows = ["0.2 m 0 0 0", "1 steer m", "1.2 p 0 0 0"]
    requests = replies = denied = 0
    for i, step in enumerate(steps, 2):
        requests += 2 if step == "batch" else 1
        replies += 0 if step == "oneway" else 2 if step == "batch" else 1
        denied += step == "deny"
        rows.append(f"{i}.2 p {requests} {replies} {denied}")
    cut = len(steps) + 2
    rows.extend([f"{cut} withdraw m", f"{cut}.2 p {requests} {replies} {denied}"])
    return analyze(rows, ping(count=cut + 1))


clean = streak(["ok"] * 5)
assert clean["prewithdraw_paired_tail"] == 5
assert clean["counter_streak"] == dict(first_poll_index=4, breaks=0, after_steer_s=3.2, before_withdrawal_s=2.8)
broken = streak(["ok"] * 4 + ["batch", "oneway"] + ["ok"] * 3 + ["deny"] + ["ok"] * 3)
assert broken["prewithdraw_paired_tail"] == 3
assert broken["counter_streak"] == dict(first_poll_index=4, breaks=2, after_steer_s=3.2, before_withdrawal_s=10.8)
assert streak(["ok"] * 2 + ["deny"] + ["ok"] * 3)["counter_streak"] == dict(
    first_poll_index=7, breaks=0, after_steer_s=6.2, before_withdrawal_s=0.8)
assert result["survivor_total"] == dict(requests=3, replies=5, denied=0)
assert result["survivor_windows"] == dict(
    after_switch_and_withdrawal=None,
    through_first_new_poll=dict(requests=0, replies=2, denied=0),
    after_first_new_poll=dict(requests=3, replies=3, denied=0),
    across_withdrawal=dict(requests=1, replies=1, denied=0),
    withdrawal_poll_span_s=1, first_traffic_poll_index=1, first_traffic_minus_withdrawal_s=-3.8)
batched = STAGED.replace("5.2 p 11 14 1", "7.7 p 14 17 1")
windows = analyze(batched.splitlines(), ping())["survivor_windows"]
assert windows["withdrawal_poll_span_s"] == 3.5
assert windows["across_withdrawal"] == dict(requests=4, replies=4, denied=0)
assert result["survivor_to_last_prewithdraw_poll"] == dict(requests=2, replies=4, denied=0)
assert result["sent"] == result["received"] == 6 and result["max_reply_gap_s"] == 1
assert result["last_old_poll_s"] == 1.2 and result["first_new_poll_s"] == 2.2
# A steering marker before the last old lookup tightens the lower bound.
assert (result["switch_lower_s"], result["switch_upper_s"]) == (0, 1.2)
# Only one old observation means the lookup could have occurred at launch.
assert (clean["switch_lower_s"], clean["switch_upper_s"]) == (-1, 0.2)
# A slow serial read can complete well after the gateway lookup. Use the
# preceding poll, not the timestamp printed on the last old row.
slow = IMMEDIATE.replace("2.2 p", "3.199999 m").replace("1.2 m", "1.123456 m")
changed = analyze(slow.splitlines(), ping())
assert (changed["switch_lower_s"], changed["switch_upper_s"]) == (0.123456, 2.2)
# A staged switch after a withdrawal still uses steering as its origin.
late = STAGED.replace("5 withdraw m\n", "").replace("2.2 p", "2 withdraw m\n2.2 m")
changed = analyze(late.splitlines(), ping())
assert (changed["switch_lower_s"], changed["switch_upper_s"]) == (1, 2.2)
assert result["counter_timing"] == dict(
    baseline_s=0.2, before_marker=dict(requests=0, replies=0, denied=0),
    order="reply_first", request_poll_s=3.2, request_previous_poll_s=2.2,
    reply_poll_s=1.2, reply_previous_poll_s=0.2, request_minus_gateway_s=1,
    request_minus_reply_s=2, request_minus_reply_min_s=1, request_minus_reply_max_s=3,
    replies_before_request=2, requests_before_reply=0)
early = STAGED.replace("1 steer m", "0.8 m 8 10 1\n1 steer m").replace("1.2 m 8 10 1\n", "")
timing = analyze(early.splitlines(), ping())["counter_timing"]
assert timing["before_marker"] == dict(requests=0, replies=1, denied=0)
assert timing["baseline_s"] == 0.8 and timing["replies_before_request"] == 1
assert timing["reply_poll_s"] == 2.2 and timing["reply_previous_poll_s"] == 0.8
reversed_log = IMMEDIATE.replace("8 10", "9 9").replace("8 11", "9 9")
timing = analyze(reversed_log.splitlines(), ping())["counter_timing"]
assert timing["order"] == "request_first" and timing["requests_before_reply"] == 1
assert timing["request_minus_gateway_s"] == -1 and timing["replies_before_request"] == 0
assert timing["request_minus_reply_s"] == -2 and timing["request_minus_reply_min_s"] == -3
assert timing["request_minus_reply_max_s"] == -1
same = IMMEDIATE.replace("1.2 m 8 10", "1.51 m 9 10").replace("8 11", "9 11")
timing = analyze(same.splitlines(), ping())["counter_timing"]
assert timing["order"] == "same_poll" and timing["request_minus_reply_s"] == 0
assert timing["request_minus_reply_min_s"] == -1.31 and timing["request_minus_reply_max_s"] == 1.31
assert timing["requests_before_reply"] == timing["replies_before_request"] == 0
missing = IMMEDIATE.replace("9 12", "8 12").replace("10 13", "8 13").replace("11 14", "8 14")
timing = analyze(missing.splitlines(), ping())["counter_timing"]
assert timing["order"] == "incomplete" and timing["request_poll_s"] is None and timing["reply_poll_s"] == 1.2
assert timing["request_minus_reply_s"] is timing["request_minus_gateway_s"] is None
assert timing["requests_before_reply"] is timing["replies_before_request"] is None
straddle = analyze(STRADDLE.splitlines(), ping())
assert straddle["gateway_vs_withdrawal"] == "straddles"
assert (straddle["switch_lower_s"], straddle["switch_upper_s"]) == (-1.8, 0.2)
result = analyze(IMMEDIATE.splitlines(), ping((1,)))
assert result["steer_s"] is None and result["gateway_vs_withdrawal"] == "after"
assert "counter_streak" not in result
assert result["missing_ranges"] == [(1, 1)] and result["max_reply_gap_s"] == 2
assert result["prewithdraw_paired_tail"] == 0
# A gateway poll can precede all survivor traffic. A denial alone does not
# establish that the survivor handled a request or reply.
quiet = """0.2 m 8 9 1
1 withdraw m
1.8 m 8 9 2
2.2 p 8 9 2
3.2 p 9 10 2
4.2 p 10 11 2
5.2 p 11 12 2"""
windows = analyze(quiet.splitlines(), ping((1,)))["survivor_windows"]
assert windows == dict(after_switch_and_withdrawal=dict(intervals=3, paired=3, requests=3, replies=3, denied=0),
                       through_first_new_poll=dict(requests=0, replies=0, denied=1),
                       after_first_new_poll=dict(requests=3, replies=3, denied=0),
                       across_withdrawal=dict(requests=0, replies=0, denied=1),
                       withdrawal_poll_span_s=1.6, first_traffic_poll_index=3,
                       first_traffic_minus_withdrawal_s=2.2)
# A batch spanning the stop must not be credited to the later intervals.
later = batched.splitlines() + ["8.2 p 15 18 1", "9.2 p 16 18 1", "10.2 p 16 19 2"]
assert analyze(later, ping(count=9))["survivor_windows"]["after_switch_and_withdrawal"] == dict(
    intervals=3, paired=1, requests=2, replies=2, denied=1)
assert analyze(STRADDLE.splitlines(), ping())["survivor_windows"]["after_switch_and_withdrawal"] == dict(
    intervals=3, paired=3, requests=3, replies=3, denied=0)
# The gateway changes after withdrawal. Exclude its first poll's traffic.
# A batch, idle interval and denial give balanced totals but no clean pairs.
balanced = quiet.splitlines()[:3] + [
    "2.2 p 9 10 2", "3.2 p 11 12 2", "4.2 p 11 12 2", "5.2 p 12 13 3"]
assert analyze(balanced, ping())["survivor_windows"]["after_switch_and_withdrawal"] == dict(
    intervals=3, paired=0, requests=3, replies=3, denied=1)
no_traffic = quiet.splitlines()[:4] + ["3.2 p 8 9 2", "4.2 p 8 9 2", "5.2 p 8 9 2"]
windows = analyze(no_traffic, ping())["survivor_windows"]
assert windows["first_traffic_poll_index"] is windows["first_traffic_minus_withdrawal_s"] is None
assert analyze(STAGED.splitlines(), ping().replace("25 ms", "1000 ms", 1))["late_1hz"] == 1
assert analyze(STAGED.replace("10 13", "10 12").splitlines(), ping())["prewithdraw_paired_tail"] == 0


def reject(log=STAGED, output=ping()):
    try:
        analyze(log.splitlines(), output)
    except ValueError:
        return
    raise AssertionError("ambiguous evidence accepted")


# Interim timeouts are not final losses. A reply 25 ms after the warning
# needs an RTT of at least 1025 ms, even across midnight.
warning = "12:00:05.000000 Request timeout for seq 4\n"
late = ping().replace("12:00:05.025", "12:00:05.050").replace("12:00:04.025", warning + "12:00:05.025")
late = late.replace("icmp_seq=4 hlim=254 time=25 ms", "icmp_seq=4 hlim=254 time=1025 ms")
midnight = late.replace("12:00:05.000000", "23:59:59.999999").replace("12:00:05.025", "00:00:00.024999")
midnight = midnight.replace("12:00:05.050", "00:00:00.049999")
for i in range(4):
    midnight = midnight.replace(f"12:00:0{i}.025", f"23:59:{55+i}.024999")
for text in (late, midnight):
    summary = analyze(STAGED.splitlines(), text)
    assert summary["late_1hz"] == 1 and summary["received"] == 6
    assert summary["warned_late"] == [4] and summary["warned_missing"] == []
    reject(output=text.replace("1025 ms", "1024.999 ms"))
missing = ping((4,)).replace("12:00:05.025", warning + "12:00:05.025")
assert analyze(STAGED.splitlines(), missing)["missing_ranges"] == [(4, 4)]
assert analyze(STAGED.splitlines(), missing)["warned_missing"] == [4]
reject(output=ping().replace("12:00:04.025", "12:00:04.010 Request timeout for seq 4\n12:00:04.025"))
reject(output=late.replace(warning, warning * 2))
reject(output=late.replace(warning, "Request timeout for seq 4\n"))
reject(output=late.replace("timeout for seq 4", "timeout for seq 6"))
reject(output=late.replace("timeout for seq 4", "timeout for seq 3"))
print("PASS  historical handoff timeouts distinguish late replies from inconsistent RTTs")


for bad in (
    STAGED.replace("1.2", "1.0"), STAGED.replace("4.2", "3.1"),
    STAGED.replace("9 12", "9 10"), STAGED.replace("8 9", "4294967296 9"),
    STAGED.replace("5 withdraw m\n", ""), STAGED.replace("withdraw m", "withdraw p"),
    STAGED.replace("1 steer m\n", ""), STAGED.replace("1 steer m", "1 steer m\n1.1 steer m"),
    STAGED.replace("3.2 p", "3.2 m"), STAGED.replace("3.2 p", "3.2 w"),
    STAGED.replace("5.2 p 11 14 1\n", ""), STAGED.replace(" p ", " m "),
    STAGED.replace("5 withdraw m", "5 steering incomplete, no withdrawal"),
):
    reject(log=bad)
for bad in (
    ping() + ping(), ping().replace("6 packets transmitted", "5 packets transmitted"),
    ping().replace("6 packets received", "5 packets received"), ping() + ping().splitlines()[0],
    ping().replace("time=25 ms", "", 1), ping().replace("12:00:00.025", "", 1),
    ping().replace("12:00:02", "12:00:00"), ping().replace("6 packets received", ""),
):
    reject(output=bad)
print("PASS  planned handoff replay distinguishes early, late and uncertain gateway changes")
