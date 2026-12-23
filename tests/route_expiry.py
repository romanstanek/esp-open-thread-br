"""Offline Ethernet fixtures for macOS route expiry measurements."""
import contextlib
import io
import ipaddress
import json
import runpy
import struct
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

tools = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(tools))
tool = runpy.run_path(str(tools / "route-expiry.py"))
prefix = ipaddress.IPv6Network("fd12:3456::/64")
a, b = "fe80::1", "fe80::2"
table = """Internet6:
Destination        Gateway            Flags               Netif Expire
default            fe80::3%en0        UGcg                  en0
fd12:3456::/64     fe80::1%en0        UGSc                  en0
fd12:3456::/64     fe80::2%en1        UGSc                  en1
fe80::%en0/64      link#4             UCI                   en0
"""
assert tool["gateways"](table, "en0", prefix) == [a]
assert tool["gateways"](table, "en1", prefix) == [b]
assert tool["gateways"](table, "en2", prefix) == []
for malformed in (table.replace("fe80::1%en0", "fe80::1%en1"),
                  table + "fd12:3456::/64     fe80::1%en0\n"):
    try:
        tool["gateways"](malformed, "en0", prefix)
    except ValueError:
        pass
    else:
        raise AssertionError("accepted ambiguous route evidence")


def packet(hop, lifetime, vlan=False, length=2):
    addresses = ipaddress.IPv6Address(hop).packed + ipaddress.IPv6Address("ff02::1").packed
    rio = struct.pack("!BBBBI", 24, length, 64, 0, lifetime) + prefix.network_address.packed[:8]
    ra = bytes([134]) + bytes(15) + rio
    words = addresses + struct.pack("!II", len(ra), 58) + ra
    total = sum(struct.unpack("!%dH" % (len(words) // 2), words))
    while total >> 16:
        total = (total & 65535) + (total >> 16)
    ra = ra[:2] + struct.pack("!H", 65535 - total) + ra[4:]
    tag = bytes.fromhex("81000001") if vlan else b""
    return bytes(12) + tag + bytes.fromhex("86dd6000000000203aff") + addresses + ra


def pcap(records, fraction=0, minor=4, snaplen=65535):
    data = struct.pack("<IHHIIII", 0xa1b2c3d4, 2, minor, 0, 0, snaplen, 1)
    for sec, frame in records:
        data += struct.pack("<IIII", sec, fraction, len(frame), len(frame)) + frame
    return data


def capture(records, **options):
    return tool["frames"](io.BytesIO(pcap(records, **options)))


def trial(records, end=16, gone=12, switch=None, skip=()):
    samples = [dict(at=i, prefix=str(prefix), interface="en0",
                    gateways=[] if i >= gone else [b if switch and i >= switch else a])
               for i in range(end+1) if i not in skip]
    with contextlib.redirect_stdout(io.StringIO()):
        return tool["report"](samples, capture(records), 2)


normal = [(1, packet(a, 4)), (2, packet(a, 10))]
assert trial(normal) == 0
# The untagged gateway is stale. A refresh on VLAN 1 with the same
# link-local address cannot extend its deadline on the sampled interface.
assert trial(normal[:1]) == 1
try:
    trial(normal[:1] + [(2, packet(a, 10, vlan=True))])
except ValueError as error:
    assert "mixed IPv6 VLANs" in str(error)
else:
    raise AssertionError("accepted a refresh from another VLAN")
for options in (dict(minor=3), dict(snaplen=32)):
    try:
        list(capture(normal, **options))
    except ValueError:
        pass
    else:
        raise AssertionError("accepted incompatible pcap header")
try:
    list(capture(normal, fraction=1000000))
except ValueError as error:
    assert "timestamp fraction" in str(error)
else:
    raise AssertionError("accepted out-of-range microseconds")
# A refresh must not retroactively excuse stale samples before it arrived.
assert trial([(1, packet(a, 1)), (7, packet(a, 5))]) == 1
assert trial([(1, packet(a, 0)), (7, packet(a, 5))]) == 1
# A refresh at the same timestamp as the first otherwise-stale sample wins.
assert trial([(1, packet(a, 1)), (5, packet(a, 7))]) == 0
# A later refresh on a different gateway cannot cover stale use of a.
assert trial([(1, packet(a, 1)), (2, packet(b, 10)), (8, packet(a, 4))], switch=7) == 1
assert trial(normal, gone=16) == 1
assert trial(normal, gone=5) == 2
assert trial(normal, end=13) == 2
assert trial(normal + [(7, packet(a, 0))], gone=8) == 2
assert trial([(1, packet(a, 0xffffffff))]) == 2
dual = [(1, packet(a, 4)), (2, packet(b, 10))]
assert trial(dual, switch=5) == 0
assert trial(dual, switch=10) == 1
bad = bytearray(packet(a, 10))
bad[-1] ^= 1
for records, options in [([], {}), ([(2, bad)], {}), ([(2, packet(a, 10, length=0))], {}),
                         (normal, {"skip": (4, 5, 6)}), (normal, {"switch": 5})]:
    try:
        trial(records, **options)
    except ValueError:
        continue
    raise AssertionError("accepted unreliable expiry evidence")
print("PASS  route expiry, refresh, withdrawal, stale gateways, handoff and incomplete captures")


# Missing samples are different from positive observations of no route.
# Neither an unsupported handoff nor a brief outage is clean expiry evidence.
def replay(records, hops, end=16, tolerance=2):
    rows = [dict(at=i, prefix=str(prefix), interface="en0", gateways=hops(i))
            for i in range(end + 1)]
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        result = tool["report"](rows, capture(records), tolerance)
    return result, log.getvalue()


assert replay(normal, lambda i: [a] if i < 12 and i != 8 else [])[0] == 2
# The unseen longer-lived publisher cannot explain disappearance of a.
assert replay([(1, packet(a, 9)), (2, packet(b, 10))], lambda i: [a] if i < 12 else [])[0] == 2
# A future RA cannot establish eligibility at an earlier gateway switch.
assert replay([(1, packet(a, 7)), (8, packet(b, 4))],
              lambda i: [a] if i < 5 else [b] if i < 12 else [])[0] == 2
# Withdrawal followed by immediate refresh must remain distinguishable from expiry.
assert replay([(1, packet(a, 4)), (4, packet(a, 0)), (5, packet(a, 7))],
              lambda i: [a] if i < 12 else [])[0] == 2
# Report confirmed staleness even when a second, uncorrelated hop is present.
assert replay([(1, packet(a, 2))], lambda i: [a, b] if i < 12 else [])[0] == 1
print("PASS  continuous expiry evidence, causal handoffs and stale precedence")


def indexed_replay():
    records = [(1, packet(a, 1)), (6, packet(a, 6))]
    rows = [dict(sample=i, at=i, prefix=str(prefix), interface="en0", gateways=[a] if i < 12 else [])
            for i in range(17)]
    with contextlib.redirect_stdout(io.StringIO()):
        assert tool["report"](rows, capture(records), 2) == 1
        assert tool["report"](rows, capture(normal), 2) == 0
        # Removing only sample 5 would conceal the sole stale observation
        # before a refresh. Its neighbours still meet the 3 s timing rule.
        for broken in (rows[:5] + rows[6:], rows[1:], [dict(rows[0], sample=False), *rows[1:]],
                       [dict(rows[0], sample=0.0), *rows[1:]], [dict(rows[0], sample=1), *rows[1:]],
                       [{k: v for k, v in rows[0].items() if k != "sample"}, *rows[1:]]):
            try:
                tool["report"](broken, capture(records), 2)
            except ValueError as exc:
                assert "route sample" in str(exc)
            else:
                raise AssertionError("accepted incomplete indexed observations")


def single_observation():
    argv = ["route-expiry.py", "observe", str(prefix), "--interface", "en0", "--seconds", "1"]
    header = "\n".join(table.splitlines()[:2]) + "\n"
    direct = table.splitlines()[-1] + "\n"
    for second in (header, header + direct.replace("en0", "en1"), header + direct.replace("link#4", "link#8"),
                   header + direct.replace("UCI", "CI"), header + direct.replace("UCI", "UG"),
                   header + direct.replace("%en0", "%en1"), header + direct.replace("link#4", "link#0"),
                   header + direct + direct.replace("link#4", "link#5"), header + direct):
        with patch("sys.argv", argv), patch("subprocess.run") as run, \
                patch("time.monotonic", side_effect=[0, 0, 1]), patch("time.sleep"), \
                patch("time.time", side_effect=[100, 101]), contextlib.redirect_stdout(io.StringIO()) as data, \
                contextlib.redirect_stderr(io.StringIO()):
            from subprocess import CompletedProcess
            run.side_effect = [CompletedProcess([], 0, snapshot) for snapshot in (table, second)]
            good = second == header + direct
            assert tool["main"]() == (0 if good else 2)
            observed = [json.loads(row) for row in data.getvalue().splitlines()]
            assert all(row["interface_index"] == 4 for row in observed)
            assert [row["sample"] for row in observed] == ([0, 1] if good else [0])
            assert [row["gateways"] for row in observed] == ([[a], []] if good else [[a]])


indexed_replay()
single_observation()
print("PASS  indexed expiry rejects missing stale rows and requires a stable host interface route")


def paired_observation():
    other = "fd42::/64"
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory) / "second.jsonl"
        argv = ["route-expiry.py", "observe", str(prefix), "--interface", "en0",
                "--seconds", "1", "--also", other, str(output)]
        for left, right in [("fd12:3456::%en0/64", other), (str(prefix), "fd12:3456::%en0/64"),
                            (str(prefix), "fd12:3456:0::/64"), (str(prefix), "fd42::/48")]:
            invalid = argv.copy()
            invalid[2], invalid[-2] = left, right
            with patch("sys.argv", invalid), patch("subprocess.run") as run, \
                    contextlib.redirect_stderr(io.StringIO()):
                try:
                    status = tool["main"]()
                except SystemExit as exc:
                    status = exc.code
                assert status == 2 and not run.called and not output.exists()
        # A bad second route must not leave a first-only row in the evidence.
        with patch("sys.argv", argv), patch("subprocess.run") as run, \
                contextlib.redirect_stdout(io.StringIO()) as first, contextlib.redirect_stderr(io.StringIO()):
            run.return_value.stdout = table + f"{other} fe80::2%en1 UGSc en0\n"
            assert tool["main"]() == 2 and run.call_count == 1
            assert first.getvalue() == output.read_text() == ""
        output.unlink()
        first = io.StringIO()
        with patch("sys.argv", argv), patch("subprocess.run") as run, \
                patch("time.monotonic", side_effect=[0, 0, 1]), patch("time.sleep"), \
                patch("time.time", side_effect=[100, 101]), contextlib.redirect_stdout(first):
            from subprocess import CompletedProcess
            run.side_effect = [CompletedProcess([], 0, snapshot) for snapshot in
                               (table, table.replace(str(prefix), other).replace(a, b))]
            assert tool["main"]() == 0 and run.call_count == 2
            with contextlib.redirect_stderr(io.StringIO()):
                assert tool["main"]() == 2  # Never overwrite an earlier trial.
        for data, network, hops in [(first.getvalue(), str(prefix), [[a], []]),
                                    (output.read_text(), other, [[], [b]])]:
            assert [json.loads(line) for line in data.splitlines()] == [
                dict(sample=i, at=100+i, interface="en0", interface_index=4, prefix=network, gateways=active)
                for i, active in enumerate(hops)]


paired_observation()
print("PASS  paired OMR timelines share one route snapshot and timestamp per sample")


def paired_replay():
    def timeline(network, states):
        return [dict(sample=i, at=100 + i, interface="en0", prefix=network, gateways=[a] if up else [])
                for i, up in enumerate(states)]

    old = timeline(str(prefix), [1, 1, 1, 0])
    new = timeline("fd42::/64", [0, 1, 1, 1])
    with contextlib.redirect_stdout(io.StringIO()) as out:
        assert tool["paired_bounds"](old, new) == (3, 1)
        assert not out.getvalue()
    with tempfile.TemporaryDirectory() as directory:
        paths = [Path(directory) / name for name in ("old.jsonl", "new.jsonl")]

        def check(left, right, expected=2):
            for path, rows in zip(paths, (left, right)):
                path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            with patch("sys.argv", ["route-expiry.py", "paired", *map(str, paths)]), \
                    contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                assert tool["main"]() == expected
                if expected:
                    assert not out.getvalue()
                return out.getvalue()

        left = [dict(row, interface_index=4) for row in old]
        right = [dict(row, interface_index=4) for row in new]
        check(left, right, 0)
        check(left, new)
        check(left, [dict(row, interface_index=5) for row in right])
        check(left, [new[0], *right[1:]])
        for invalid in (4.0, 0, True, 5):
            check([*left[:-1], dict(left[-1], interface_index=invalid)], right)
        result = check(old, new, 0)
        assert "OLD last present 102, first absent 103" in result
        assert "NEW last absent 100, first present 101" in result
        check([old[0], old[-1]], [new[0], new[-1]])  # same rows missing from both files
        check([old[0], dict(old[-1], sample=1)], [new[0], dict(new[-1], sample=1)], 0)
        check(old, new[:-1])
        check([], [])
        check(old, [new[0], *new[2:]])
        check(old, [new[0], new[1], new[1], new[3]])
        check(old, [dict(row, at=row["at"] + 0.1) for row in new])
        check(old, [dict(row, interface="en1") for row in new])
        check(old, [dict(row, prefix="fd12:3456:0::/64") for row in new])
        check(old, [dict(row, prefix="fd42::%en0/64") for row in new])
        check(old, [new[0], dict(new[1], prefix="fd43::/64"), *new[2:]])
        check(old, [new[0], dict(new[1], gateways=[a, a]), *new[2:]])
        check(old, [new[0], dict(new[1], gateways=[""]), *new[2:]])
        check(old, [new[0], dict(new[1], gateways=["on-link"]), *new[2:]])
        check([old[0], dict(old[-1], at=104)], [new[0], dict(new[-1], at=104)])
        check(old[:-1], new[:-1])  # OLD still present
        check(old, timeline("fd42::/64", [0, 0, 0, 0]))
        check(old[1:], new[1:])  # NEW present before baseline
        check(old, timeline("fd42::/64", [0, 1, 0, 1]))
        check(timeline(str(prefix), [1, 0, 1, 0]), new)
        check(timeline(str(prefix), [1, 0, 0, 0]), timeline("fd42::/64", [0, 0, 1, 1]))


paired_replay()
print("PASS  paired route brackets require synchronized, uninterrupted OLD-to-NEW evidence")


def malformed_samples():
    old = [dict(sample=i, at=i, prefix=str(prefix), interface="en0", gateways=[a] if i < 12 else [])
           for i in range(17)]
    new = [dict(row, prefix="fd42::/64", gateways=[b] if row["sample"] >= 10 else []) for row in old]
    lines = list(map(json.dumps, old))
    # At t=16 a retained route would be stale. A second "gateways" key
    # must not turn that final sample into evidence of disappearance.
    duplicate = lines[-1].replace('"gateways": []', '"gateways": ["fe80::1"], "gateway\\u0073": []')
    with tempfile.TemporaryDirectory() as directory:
        left, right, tap = (Path(directory) / name for name in ("PRIVATE-old", "new", "tap"))
        tap.write_bytes(pcap(normal))
        right.write_text("".join(json.dumps(row) + "\n" for row in new))
        for last in (lines[-1], duplicate, lines[-1].replace('"at": 16', '"at": 15, "at": 16'),
                     "null", "true", "[]", "{}", '"PRIVATE"', "{", "", "[" * 2000 + "]" * 2000,
                     json.dumps(dict(old[-1], gateways=["PRIVATE"])), json.dumps(dict(old[-1], at=float("nan")))):
            left.write_text("\n".join([*lines[:-1], last]) + "\n")
            for command, other in (("paired", right), ("report", tap)):
                with patch("sys.argv", ["route-expiry.py", command, str(left), str(other)]), \
                        contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                    assert tool["main"]() == (0 if last == lines[-1] else 2)
                    if last != lines[-1]:
                        assert not out.getvalue() and "PRIVATE" not in err.getvalue() and "Traceback" not in err.getvalue()
    for bad in (None, [], 1, {}, "sample"):
        try:
            tool["validate_samples"]([old[0], bad])
        except ValueError:
            continue
        raise AssertionError("accepted malformed in-memory row")


malformed_samples()
print("PASS  both route replay commands reject ambiguous JSON and malformed samples without raw errors")

# A peer lookup may fail between good table samples. Never claim continuous
# reachability or RIO expiry from this timeline alone.
timeline = [dict(sample=i, at=100 + i, prefix=str(prefix), interface="en0", gateways=hops)
            for i, hops in enumerate(([a], [a, b], [b, a], [], ["on-link"], [b]))]
review = tool["continuity"](timeline, "1970-01-01T01:01:43+01:00")
assert review["diagnostic_only"] and review["distinct_gateways"] == 2
assert review["empty_samples"] == 1 and review["multiple_samples"] == 2
assert [c["sample"] for c in review["changes"]] == [0, 1, 3, 4, 5]
assert [c["gateways"] for c in review["bracket"]] == [[1, 2], [], [0]]
assert [c["offset_s"] for c in review["bracket"]] == [-1, 0, 1]
assert not any(field in json.dumps(review) for field in ("fe80", "fd12", "en0"))
review = tool["continuity"](timeline, "1970-01-01T00:01:43.500Z")
assert [c["offset_s"] for c in review["bracket"]] == [-0.5, 0.5]
assert "timeout_window" not in review
# The gateway vanished and recovered before the detection bracket.
timeout = tool["continuity"](timeline, "1970-01-01T00:01:44.500Z", timeout=True)
assert all(c["gateways"] for c in timeout["bracket"])
window = timeout["timeout_window"]
assert window["complete"] and [c["offset_s"] for c in window["samples"]] == [-2.5, -1.5, -0.5, 0.5]
assert [c["gateways"] for c in window["samples"]] == [[1, 2], [], [0], [2]]
# A tie with the start of the window is not a strict lower bound.
tied = tool["continuity"](timeline, "1970-01-01T00:01:42Z", timeout=True)["timeout_window"]
assert not tied["complete"] and [c["offset_s"] for c in tied["samples"]] == [-2, -1, 0, 1]
for rows, at in ((timeline[1:], None), (timeline, "1970-01-01T00:01:43"),
                 (timeline, "1970-01-01T00:01:45Z"), (timeline, "1970-01-01T00:01:40Z"),
                 (timeline[:-1]+[dict(timeline[-1], at=108)], None),
                 (timeline[:-1]+[dict(timeline[-1], gateways=["fd12::1"])], None)):
    try:
        tool["continuity"](rows, at)
    except ValueError:
        continue
    raise AssertionError("accepted incomplete continuity evidence")
print("PASS  anonymized prefix changes and strictly bracketed event times")
