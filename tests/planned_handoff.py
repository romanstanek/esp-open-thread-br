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


def ping(lost=()):
    return "".join(f"12:00:0{i}.025 16 bytes from fd00::1, icmp_seq={i} hlim=254 time=25 ms\n"
                   for i in range(6) if i not in lost) + f"6 packets transmitted, {6-len(lost)} packets received\n"


result = analyze(STAGED.splitlines(), ping())
assert result["gateway_vs_withdrawal"] == "before" and result["prewithdraw_paired_tail"] == 2
assert result["survivor_total"] == dict(requests=3, replies=5, denied=0)
assert result["survivor_to_last_prewithdraw_poll"] == dict(requests=2, replies=4, denied=0)
assert result["sent"] == result["received"] == 6 and result["max_reply_gap_s"] == 1
assert result["last_old_poll_s"] == 1.2 and result["first_new_poll_s"] == 2.2
assert analyze(STRADDLE.splitlines(), ping())["gateway_vs_withdrawal"] == "straddles"
result = analyze(IMMEDIATE.splitlines(), ping((1,)))
assert result["steer_s"] is None and result["gateway_vs_withdrawal"] == "after"
assert result["missing_ranges"] == [(1, 1)] and result["max_reply_gap_s"] == 2
assert result["prewithdraw_paired_tail"] == 0
assert analyze(STAGED.splitlines(), ping().replace("25 ms", "1000 ms", 1))["late_1hz"] == 1
assert analyze(STAGED.replace("10 13", "10 12").splitlines(), ping())["prewithdraw_paired_tail"] == 0


def reject(log=STAGED, output=ping()):
    try:
        analyze(log.splitlines(), output)
    except ValueError:
        return
    raise AssertionError("ambiguous evidence accepted")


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
