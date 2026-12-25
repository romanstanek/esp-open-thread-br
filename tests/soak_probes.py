"""Synthetic checks of the macOS and OpenThread soak capture formats."""
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
import sys
import tempfile

from soak_fixtures import mesh, wired

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from soak_probes import by_payload_order, latency_summary, verify_probes, wired_pair


W = (wired(0, "fd22::1", 1232) + wired(2, "fd22::2", 8)
     + wired(30, "fd22::1", 8) + wired(32, "fd22::2", 1232))
M = mesh("fd33::1", 65535) + mesh("fd33::2", 8) + mesh("fd33::1", 0) + mesh("fd33::2", 9)


def reject(w=W, m=M, rounds=2, times=None, prefix_only=False, mesh_losses=None, mesh_rtts=None,
           wired_losses=None):
    if w is None:
        (root / "wired.txt").unlink()
    else:
        (root / "wired.txt").write_text(w)
    (root / "mesh.txt").write_text(m)
    try:
        verify_probes(root, rounds, round_times=times, prefix_only=prefix_only, mesh_losses=mesh_losses,
                      mesh_rtts=mesh_rtts, wired_losses=wired_losses)
    except ValueError as error:
        assert not any(token in str(error) for token in ("PRIVATE", "fd11", "fd22", "fd33", str(root)))
        return
    raise AssertionError("accepted inconsistent probe evidence")


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / "wired.txt").write_text(W)
    (root / "mesh.txt").write_text(M)
    assert verify_probes(root, 2) == dict(rounds=2, wired_replies=8, mesh_replies=4,
                                          wired_8_replies=4, wired_1232_replies=4,
                                          wired_interim_timeouts=0)
    # The macOS footer can report nan for the spread of equal RTTs.
    # Validate the two observations and all three aggregates independently.
    original = wired(0, "fd22::1", 1232)
    same = original.replace("time=30.000", "time=426.116").replace("time=32.000", "time=426.116")
    same = same.replace("30.000/31.000/32.000/1.000", "426.116/426.116/426.116/nan")
    (root / "wired.txt").write_text(W.replace(original, same))
    result = verify_probes(root, 2, latency=True)
    assert result["wired_equal_rtt_nan_stddev"] == [dict(round=0, payload=1232, rtt_ms=426.116)]
    assert result["latency"]["wired_s3_1232"]["max_ms"] == 426.116
    with (root / "wired.txt").open() as stream:
        try:
            wired_pair(stream, 1232, set(), None, None)
        except ValueError:
            pass
        else:
            raise AssertionError("unreported nonnumeric summary")
    for invalid in (original.replace("/1.000 ms", "/nan ms"), same.replace("nan", "inf"),
                    same.replace("nan", "NaN"), same.replace("time=426.116", "time=426.115", 1),
                    same.replace("2 packets received", "1 packets received"),
                    same.replace("icmp_seq=1", "icmp_seq=0")):
        reject(W.replace(original, invalid))
    for index in range(3):
        parts = ["426.116"] * 3 + ["nan"]
        parts[index] = "426.115"
        reject(W.replace(original, same.replace("426.116/426.116/426.116/nan", "/".join(parts))))
    (root / "wired.txt").write_text(W)
    print("PASS  macOS nan spread requires equal wired RTTs and exact min/avg/max")
    routes = ("fd11::/64", "fd22::/64")
    assert verify_probes(root, 2, routes=routes)["wired_replies"] == 8
    # Preserve the address pair in every occurrence across both rounds.
    reject(W.replace("fd22::1", "fd22::"))
    reject(W.replace("fd11::1", "fd11::"))
    reject(W.replace("fd11::1", "fd22::3"))
    # Keep every command and reply consistent and all five endpoints distinct.
    for prefix in ("fd11", "fd22"):
        reject(m=M.replace("fd33::1", prefix + "::3").replace("fd33::2", prefix + "::4"))
    for target in ("fd33::1", "fd33::2"):
        reject(m=M.replace(target, "fd33::"))
    (root / "mesh.txt").write_text(M)
    print("PASS  mesh probes require nonzero identifiers on a separate mesh-local /64")
    (root / "wired.txt").write_text(W)
    try:
        verify_probes(root, 2, routes=routes[::-1])
    except ValueError:
        pass
    else:
        raise AssertionError("accepted reversed LAN and OMR")
    start = datetime(2026, 12, 23, 20, 0, 0, tzinfo=timezone.utc)
    valid = [start + timedelta(seconds=i) for i in (4, 34)]
    assert verify_probes(root, 2, round_times=valid)["rounds"] == 2
    assert verify_probes(root, 1, round_times=valid[:1], prefix_only=True)["wired_replies"] == 4
    # The last wired reply is at second 3 or 33. Both 32 ms mesh probes
    # must fit before completion, including the single 5 ms skew allowance.
    boundary = [start + timedelta(seconds=i, milliseconds=59) for i in (3, 33)]
    assert verify_probes(root, 2, round_times=boundary)["rounds"] == 2
    for index in range(2):
        short = boundary.copy()
        short[index] -= timedelta(microseconds=1)
        reject(times=short)
    # Either mesh direction may be slow even though each echo individually
    # fits the 1.3 s CLI timeout. Keep its summary consistent with its RTT.
    for peer, seq in (("fd33::1", 65535), ("fd33::2", 8)):
        fast = mesh(peer, seq)
        slow = fast.replace("time=32ms", "time=1000ms").replace("32/32.000/32", "1000/1000.000/1000")
        reject(m=M.replace(fast, slow), times=valid)
    (root / "mesh.txt").write_text(M)
    print("PASS  round completion allows both sequential mesh echoes after the last wired reply")
    def lost(peer):
        return (f"ot ping {peer} 32 1 1 64 1\n"
                "1 packets transmitted, 0 packets received. Packet loss = 100.0%.\nDone\nopen-br> ")

    m, p = "fd33::1", "fd33::2"
    missing = M.replace(mesh(m, 0), lost(m))
    reject(m=missing)
    reject(mesh_losses={1: {"m"}})
    for bad in ([], {True: {"m"}}, {-1: {"p"}}, {2: {"m"}}, {1: "m"}, {1: set()},
                {1: {"x"}}, {0: {"m"}}, {1: {"p"}}, {1: {"m", "p"}}):
        reject(m=missing, mesh_losses=bad)
    for bad in (missing[:-1], missing.replace("100.0%", "100%"), missing.replace("100.0%.", "100.0%"),
                missing.replace("0 packets received", "1 packets received"), missing.replace("Done", "Error"),
                missing.replace(lost(m), lost("fd33::3")), missing.replace(lost(m), lost(m)[:-1]),
                missing.replace("100.0%.", "100.0%.\nDone"), missing.replace(lost(m), lost(m) * 2)):
        reject(m=bad, mesh_losses={1: {"m"}})
    # Consecutive losses consume sequence numbers through wrap. Both
    # streams retain independent sequence checks on the next success.
    four = W + W.replace("12:00:", "12:01:")
    events = {1: {"m", "p"}, 2: {"m"}}
    gaps = (mesh(m, 65535) + mesh(p, 8) + lost(m) + lost(p)
            + lost(m) + mesh(p, 10) + mesh(m, 2) + mesh(p, 11))
    for bad in (gaps.replace("seq=2 ", "seq=1 "), gaps.replace("seq=2 ", "seq=3 "),
                gaps.replace("seq=10 ", "seq=9 "), gaps.replace("seq=11 ", "seq=12 ")):
        reject(w=four, m=bad, rounds=4, mesh_losses=events)
    (root / "wired.txt").write_text(four)
    (root / "mesh.txt").write_text(gaps)
    bounds = {}
    stats = verify_probes(root, 4, mesh_losses=events, latency=True, boundary=bounds)
    assert [entry["mesh_losses"] for entry in stats["by_payload_order"]] == [1, 2]
    assert stats["mesh_replies"] == 5 and stats["wired_replies"] == 16
    assert [(e["round"], e["direction"], e["other_direction_ms"]) for e in stats["mesh_losses"]] == [
        (1, "m", None), (1, "p", None), (2, "m", 32)]
    assert not stats["slowest_mesh_at_least_1s"] and not stats["mesh_at_least_1s"]
    assert all("rtt_ms" not in e for e in stats["mesh_losses"])
    assert stats["latency"]["mp10_to_p4"]["count"] == 2
    assert stats["latency"]["p4_to_mp10"]["count"] == 3
    assert bounds["first_seq"] == (65535, 8) and bounds["last_seq"] == (2, 11)
    # A failed replay must not expose a valid-looking prefix, including
    # when both streams parsed successfully but the capture has extra data.
    collected = []
    for bad in (gaps[:-1], gaps + "unexpected"):
        reject(w=four, m=bad, rounds=4, mesh_losses=events, mesh_rtts=collected)
        assert collected == []
    (root / "mesh.txt").write_text(gaps)
    assert verify_probes(root, 4, mesh_losses=events, latency=True, mesh_rtts=collected) == stats
    expected = [(32, 32), (None, None), (None, 32), (32, 32)]
    assert collected == expected
    reject(w=four, m=gaps, rounds=4, mesh_losses=events, mesh_rtts=collected)
    assert collected == expected
    # Preserve sender order and the measured RTT even without a latency summary.
    distinct = M.replace("time=32ms", "time=17ms", 1).replace("32/32.000/32", "17/17.000/17", 1)
    (root / "mesh.txt").write_text(distinct.replace(mesh(p, 9), lost(p)))
    (root / "wired.txt").write_text(W)
    collected = []
    verify_probes(root, 2, mesh_losses={1: {"p"}}, mesh_rtts=collected)
    assert collected == [(17, 32), (32, None)]
    print("PASS  ordered mesh RTTs retain timeouts and publish only after validation")
    # Both timeouts must fit, even when neither direction has any RTT.
    neither = (lost(m) + lost(p)) * 2
    events = {0: {"m", "p"}, 1: {"m", "p"}}
    ends = [t + timedelta(milliseconds=995) for t in valid]
    reject(m=neither, times=[ends[0], ends[1] - timedelta(microseconds=1)], mesh_losses=events)
    stats = verify_probes(root, 2, round_times=ends, mesh_losses=events, latency=True, boundary=bounds)
    assert stats["mesh_replies"] == 0 and len(stats["mesh_losses"]) == 4
    assert all(key.startswith("wired_") for key in stats["latency"])
    assert bounds["first_seq"] == bounds["last_seq"] == (None, None)
    edges = lost(m) + mesh(p, 8) + mesh(m, 0) + lost(p)
    (root / "mesh.txt").write_text(edges)
    verify_probes(root, 2, mesh_losses={0: {"m"}, 1: {"p"}}, boundary=bounds)
    assert bounds["first_seq"] == (None, 8) and bounds["last_seq"] == (0, None)
    (root / "mesh.txt").write_text(M)
    print("PASS  explicit diagnostic mesh losses require exact timeouts and preserve sequence continuity")
    notice = "12:00:01.005000 Request timeout for seq 0\n"
    late = "12:00:01.024000 1240 bytes from fd22::1, icmp_seq=0 hlim=254 time=1024.000 ms\n"
    second = "12:00:01.037000 1240 bytes from fd22::1, icmp_seq=1 hlim=254 time=32.000 ms\n"
    original = "".join(W.splitlines(keepends=True)[1:3])
    recovered = W.replace(original, notice + late + second, 1).replace(
        "30.000/31.000/32.000/1.000", "32.000/528.000/1024.000/496.000", 1)
    (root / "wired.txt").write_text(recovered)
    counts = verify_probes(root, 2, round_times=valid)
    assert counts["wired_interim_timeouts"] == 1 and counts["wired_replies"] == 8
    assert verify_probes(root, 1, prefix_only=True)["wired_interim_timeouts"] == 1
    # The timeout notice at 1.005 s does not restart the process clock.
    # Both RTTs fit individually, even if the last reply exceeds the limit.
    def long_pair(end_ms):
        rtt = end_ms - 1005
        stamp = f"12:00:{end_ms//1000:02}.{end_ms%1000:03}000"
        tail = second.replace("12:00:01.037000", stamp).replace("time=32.", f"time={rtt}.")
        stats = f"1024.000/{(1024+rtt)/2:.3f}/{rtt}.000/{(rtt-1024)/2:.3f}"
        text = wired(0, "fd22::1", 1232).replace(original, notice + late + tail)
        return StringIO(text.replace("30.000/31.000/32.000/1.000", stats))

    for completed in (None, start + timedelta(seconds=25)):
        assert wired_pair(long_pair(16999), 1232, set(), completed, None)[2]
        for end_ms in (17000, 17500):
            try:
                wired_pair(long_pair(end_ms), 1232, set(), completed, None)
            except ValueError:
                continue
            raise AssertionError("timeout notice extended the ping6 process window")
    # With no notice, inferred send spacing can be just under one second
    # due to output skew. The second RTT still has a strict 16 s budget.
    skewed_pair = wired(0, "fd22::1", 1232).replace("00.000000", "00.030000").replace(
        "01.000000", "16.999000").replace("30.000/31.000/32.000/1.000",
                                         "30.000/8015.500/16001.000/7985.500").replace("time=32.", "time=16001.")
    try:
        wired_pair(StringIO(skewed_pair), 1232, set(), None, None)
    except ValueError:
        pass
    else:
        raise AssertionError("send spacing skew extended the second RTT budget")
    reordered = recovered.replace(late + second, second + late.replace(".024000", ".064000"))
    reordered = reordered.replace("1024.000", "1064.000").replace("528.000", "548.000").replace("496.000", "516.000")
    (root / "wired.txt").write_text(reordered)
    assert verify_probes(root, 2, round_times=valid)["wired_interim_timeouts"] == 1
    stats = verify_probes(root, 2, round_times=valid, latency=True)
    assert stats["wired_at_least_1s"] == 1
    assert stats["slowest_wired_at_least_1s"] == [
        dict(round=0, peer="s3", payload=1232, seq=0, rtt_ms=1064.0, pair_timeout_notice=True,
             other_seq_ms=32.0, mp10_to_p4_ms=32, p4_to_mp10_ms=32)]
    (root / "mesh.txt").write_text(edges)
    stats = verify_probes(root, 2, latency=True, mesh_losses={0: {"m"}, 1: {"p"}})
    assert stats["by_payload_order"] == [
        dict(s3_payload=1232, waveshare_payload=8, rounds=1, wired_at_least_1s=1,
             wired_slow_rounds=1, mesh_at_least_1s=0, mesh_losses=1, shared_outlier_rounds=1),
        dict(s3_payload=8, waveshare_payload=1232, rounds=1, wired_at_least_1s=0,
             wired_slow_rounds=0, mesh_at_least_1s=0, mesh_losses=1, shared_outlier_rounds=0)]
    # Multiple replies in one round count once toward cross-path overlap.
    rows = by_payload_order(7, [{"round": i // 2} for i in range(14)], [{"round": 6}], [{"round": 6}])
    assert [row["rounds"] for row in rows] == [4, 3]
    assert [row["wired_at_least_1s"] for row in rows] == [8, 6]
    assert [row["wired_slow_rounds"] for row in rows] == [4, 3]
    assert [row["shared_outlier_rounds"] for row in rows] == [1, 0]
    event, = stats["slowest_wired_at_least_1s"]
    assert "mp10_to_p4_ms" not in event and event["p4_to_mp10_ms"] == 32
    (root / "mesh.txt").write_text(M)
    late_mesh = mesh(p, 8).replace("32ms", "1010ms").replace("32/32.000/32", "1010/1010.000/1010")
    (root / "mesh.txt").write_text(M.replace(mesh(p, 8), late_mesh))
    (root / "wired.txt").write_text(W)
    stats = verify_probes(root, 2, latency=True)
    assert stats["mesh_at_least_1s"] == 1 and stats["mesh_replies"] == 4
    assert stats["slowest_mesh_at_least_1s"] == [dict(round=0, direction="p", rtt_ms=1010,
        other_direction_ms=32, s3_payload=1232, waveshare_payload=8,
        s3_rtts_ms=[30, 32], waveshare_rtts_ms=[30, 32])]
    (root / "mesh.txt").write_text(M)
    # A delayed final echo need not have an interim ping6 timeout line.
    delayed = W.replace("12:00:01.000000", "12:00:01.970000", 1).replace(
        "time=32.000 ms", "time=1000.000 ms", 1).replace(
        "30.000/31.000/32.000/1.000", "30.000/515.000/1000.000/485.000", 1)
    (root / "wired.txt").write_text(delayed)
    stats = verify_probes(root, 2, round_times=valid, latency=True)
    assert stats["wired_interim_timeouts"] == 0 and stats["wired_at_least_1s"] == 1
    slow, = stats["slowest_wired_at_least_1s"]
    assert slow["seq"] == 1 and slow["other_seq_ms"] == 30 and not slow["pair_timeout_notice"]
    assert stats["latency"]["wired_s3_1232"] == dict(
        count=2, p50_ms=30, p95_ms=1000, p99_ms=1000, max_ms=1000, at_least_1s=1)
    assert latency_summary(list(range(100, 0, -1))) == dict(
        count=100, p50_ms=50, p95_ms=95, p99_ms=99, max_ms=100, at_least_1s=0)
    assert not any(address in str(stats) for address in ("fd11", "fd22", "fd33"))
    print("PASS  latency by peer and payload, reordered replies and delayed final echo")
    rollover = recovered.replace("12:00:01.005000", "23:59:59.995000")
    rollover = rollover.replace("12:00:01.024000", "00:00:00.014000").replace("12:00:01.037000", "00:00:00.027000")
    (root / "wired.txt").write_text(rollover.replace("12:00:", "00:00:"))
    assert verify_probes(root, 2)["wired_interim_timeouts"] == 1
    assert verify_probes(root, 2, round_times=[t - timedelta(hours=12) for t in valid])["wired_interim_timeouts"] == 1
    for bad in (
        recovered.replace("for seq 0", "for seq 1"), recovered.replace(notice, notice * 2),
        recovered.replace(notice, notice.split(" ", 1)[1]), recovered.replace(late, ""),
        recovered.replace(second, ""), recovered.replace(second, late), recovered.replace(late, second),
        recovered.replace(notice + late, late + notice), recovered.replace(late + second, second + late),
        recovered.replace("01.005000", "01.025000"), recovered.replace("01.005000", "00.005000"),
        recovered.replace("01.005000", "01.065000"), recovered.replace("01.037000", "01.537000"),
        recovered.replace("01.024000", "01.035000"), recovered.replace("528.000", "529.000"),
        recovered.replace("2 packets received", "1 packets received"), W.replace(original, notice + original),
    ):
        reject(w=bad, times=valid)
    reject(w=recovered.replace("01.005000", "01.025000"))
    print("PASS  recovered macOS timeouts require both timed replies and a consistent summary")
    # A missing first reply is diagnostic evidence only when declared for
    # this exact round, peer and payload. The second ping still has an RTT.
    pair = wired(32, "fd22::2", 1232)
    timeout = "12:00:33.005000 Request timeout for seq 0\n"
    last = "12:00:33.037000 1240 bytes from fd22::2, icmp_seq=1 hlim=254 time=32.000 ms\n"
    gap = pair.replace("".join(pair.splitlines(keepends=True)[1:3]), timeout + last)
    gap = gap.replace("2 packets received, 0.0%", "1 packets received, 50.0%")
    gap = gap.replace("30.000/31.000/32.000/1.000", "32.000/32.000/32.000/nan")
    declared = {1: {"w1232"}}
    for spread in ("nan", "0.000"):
        (root / "wired.txt").write_text(W.replace(pair, gap.replace("nan", spread)))
        stats = verify_probes(root, 2, round_times=valid, prefix_only=True, wired_losses=declared)
        assert stats["wired_replies"] == 7 and stats["mesh_replies"] == 4
        assert stats["wired_8_replies"] == 4 and stats["wired_1232_replies"] == 3
        assert stats["wired_interim_timeouts"] == 0
        loss, = stats["wired_losses"]
        assert (loss["round"], loss["board"], loss["payload"], loss["seq"]) == (1, "waveshare", 1232, 0)
        assert loss["other_seq_ms"] == 32
        assert not any(addr in str(stats) for addr in ("fd11", "fd22", "fd33"))
        timed = verify_probes(root, 2, round_times=valid, prefix_only=True, wired_losses=declared, latency=True)
        assert timed["latency"]["wired_waveshare_1232"] == latency_summary([32.0])
        assert timed["wired_at_least_1s"] == 0
    boundary = {}
    try:
        verify_probes(root, 2, prefix_only=True, wired_losses=declared, boundary=boundary)
    except ValueError:
        assert not boundary
    else:
        raise AssertionError("diagnostic loss published a transition boundary")
    reject(w=W.replace(pair, gap))
    reject(w=W.replace(pair, gap), wired_losses=declared)
    reject(w=W, prefix_only=True, wired_losses=declared)
    for bad in (None, {}, [], {True: {"w1232"}}, {-1: {"w1232"}}, {2: {"w1232"}},
                {1: set()}, {1: "w1232"}, {1: {"w8"}}, {1: {"s1232"}}, {0: {"w1232"}},
                {1: {"w1232", "s8"}}, {1: {"w1232", "unknown"}}):
        reject(w=W.replace(pair, gap), prefix_only=True, wired_losses=bad)
    for bad in (
        gap.replace(timeout, ""), gap.replace(timeout, timeout * 2),
        gap.replace("for seq 0", "for seq 1"), gap.replace("icmp_seq=1", "icmp_seq=0"),
        gap.replace(timeout + last, last + timeout), gap.replace("33.005000", "33.100000"),
        gap.replace("33.037000", "33.047000"),
        # The missing seq 0 must have fit after the preceding pair ended at 31 s.
        gap.replace("33.005000", "31.994999").replace("33.037000", "32.026999"),
        gap.replace(last, ""), gap.replace(last, last * 2), gap.replace("from fd22::2", "from fd22::1"),
        gap.replace("1240 bytes", "16 bytes"), gap.replace("2 packets transmitted", "1 packets transmitted"),
        gap.replace("1 packets received", "2 packets received"), gap.replace("50.0%", "0.0%"),
        gap.replace("time=32.000", "time=31.999"), gap.replace("nan", "0.001"),
        gap.replace("nan", "NaN"), gap.replace("nan", "inf"), gap[:-1],
    ):
        reject(w=W.replace(pair, bad), times=valid, prefix_only=True, wired_losses=declared)
    for index in range(3):
        fields = ["32.000"] * 3
        fields[index] = "32.001"
        bad = gap.replace("32.000/32.000/32.000", "/".join(fields))
        reject(w=W.replace(pair, bad), prefix_only=True, wired_losses=declared)
    # Include the first send interval in the 17 s ping6 process limit.
    overrun = gap.replace("33.037000", "49.005000").replace("32.000", "16000.000")
    reject(w=W.replace(pair, overrun), prefix_only=True, wired_losses=declared)
    # The 5 ms notice skew cannot extend either timing budget.
    reject(w=W.replace(pair, overrun.replace("16000.000", "15999.999")),
           prefix_only=True, wired_losses=declared)
    skewed = overrun.replace("49.005000", "49.001000")
    for ms in ("16000.000", "16001.000"):
        reject(w=W.replace(pair, skewed.replace("16000.000", ms)), prefix_only=True, wired_losses=declared)
    (root / "wired.txt").write_text(W.replace(pair, skewed.replace("16000.000", "15999.999")))
    edge = verify_probes(root, 2, prefix_only=True, wired_losses=declared)
    assert edge["wired_losses"][0]["other_seq_ms"] == 15999.999
    print("PASS  declared wired loss requires exact diagnostic timeout, remaining echo and summary")
    reject(w=W[:-1], prefix_only=True)
    reject(m=M[:-1], prefix_only=True)
    reject(rounds=1, m=M.replace("Done", "Error", 1), prefix_only=True)
    (root / "mesh.txt").write_text(M)
    midnight = W.replace("12:00:00.", "23:59:58.").replace("12:00:01.", "23:59:59.")
    midnight = midnight.replace("12:00:", "00:00:")
    (root / "wired.txt").write_text(midnight)
    assert verify_probes(root, 2, round_times=[t - timedelta(hours=12) for t in valid])["rounds"] == 2
    for times in (valid[:1], valid[::-1], [start, start], [start.replace(tzinfo=None), valid[1]],
                  [start, valid[1]], [start + timedelta(seconds=31), valid[1]]):
        reject(times=times)
    reject(w=W.replace("12:00:03", "12:00:05"), times=valid)
    # Both rounds fit their own 30-second windows, but the second capture
    # predates the first. Preserve the expected size and endpoint order.
    reversed_rounds = (wired(21, "fd22::1", 1232) + wired(23, "fd22::2", 8)
                       + wired(10, "fd22::1", 8) + wired(12, "fd22::2", 1232))
    reject(w=reversed_rounds, times=[start + timedelta(seconds=i) for i in (27, 37)])
    reject(w=W.replace("12:00:00.000000", "12:00:01.333333"), times=valid)
    # The S3 run must precede the Waveshare run even if each pair is ordered.
    reversed_boards = (wired(2, "fd22::1", 1232) + wired(0, "fd22::2", 8)
                       + wired(30, "fd22::1", 8) + wired(32, "fd22::2", 1232))
    reject(w=reversed_boards, times=valid)
    # Keep the printed summaries consistent with impossible individual RTTs.
    slow_wired = W.replace("time=30.000 ms", "time=900000.000 ms").replace(
        "time=32.000 ms", "time=900000.000 ms").replace(
        "30.000/31.000/32.000/1.000", "900000.000/900000.000/900000.000/0.000")
    reject(w=slow_wired, times=valid)
    slow_mesh = M.replace("time=32ms", "time=99999ms").replace("32/32.000/32", "99999/99999.000/99999")
    reject(m=slow_mesh, times=valid)
    print("PASS  soak probe timing across rounds, boards and replies, and impossible RTT rejection")
    for rounds in (True, 0, -1, 1, 3):
        reject(rounds=rounds)
    for bad in (
        W[:-1], W + W, W.replace("fd11::1", "fd11::2", 1),
        W.replace("fd22::1", "fd22::2"), W.replace("fd22::1", "fd22::3", 4),
        W.replace("from fd22::1", "from fd22::3", 1), W.replace("--- fd22::1", "--- fd22::2"),
        W.replace("1240 bytes", "16 bytes"), W.replace("1280=", "1279="),
        W.replace("icmp_seq=1", "icmp_seq=0"), W.replace("2 packets received", "1 packets received"),
        W.replace("31.000", "19.000"), W.replace("0.0% packet loss", "50.0% packet loss"),
        W.replace(wired(30, "fd22::1", 8), wired(30, "fd22::1", 1232)),
        W.replace("12:00:00", "PRIVATE"), None,
    ):
        reject(w=bad)
    for bad in (
        M[:-1], M + M, M.replace("Done", "Error"), M.replace("32 1 1", "40 1 1"),
        M.replace("40 bytes", "32 bytes"), M.replace("icmp_seq=9", "icmp_seq=8"),
        M.replace("icmp_seq=9", "icmp_seq=10"), M.replace("icmp_seq=65535", "icmp_seq=65536"),
        M.replace("fd33::1", "fd33::2"), M.replace("fd33::1", "fd33::3", 2),
        M.replace("fd33::1:", "fd33::3:"), M.replace("1 packets received", "0 packets received"),
        M.replace("time=32", "time=34"), M.replace("0.0%", "100.0%"), "PRIVATE" + M,
    ):
        reject(m=bad)
print("PASS  raw soak probe sizes, addresses, independent sequence streams, counts and loss rejection")
