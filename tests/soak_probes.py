"""Synthetic checks of the macOS and OpenThread soak capture formats."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile

from soak_fixtures import mesh, wired

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from soak_probes import verify_probes


W = (wired(0, "fd22::1", 1232) + wired(2, "fd22::2", 8)
     + wired(30, "fd22::1", 8) + wired(32, "fd22::2", 1232))
M = mesh("fd33::1", 65535) + mesh("fd33::2", 8) + mesh("fd33::1", 0) + mesh("fd33::2", 9)


def reject(w=W, m=M, rounds=2, times=None, prefix_only=False):
    if w is None:
        (root / "wired.txt").unlink()
    else:
        (root / "wired.txt").write_text(w)
    (root / "mesh.txt").write_text(m)
    try:
        verify_probes(root, rounds, round_times=times, prefix_only=prefix_only)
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
    routes = ("fd11::/64", "fd22::/64")
    assert verify_probes(root, 2, routes=routes)["wired_replies"] == 8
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
    reordered = recovered.replace(late + second, second + late.replace(".024000", ".064000"))
    reordered = reordered.replace("1024.000", "1064.000").replace("528.000", "548.000").replace("496.000", "516.000")
    (root / "wired.txt").write_text(reordered)
    assert verify_probes(root, 2, round_times=valid)["wired_interim_timeouts"] == 1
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
