"""Synthetic planned handoff replay. No devices or network."""
from itertools import permutations
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import maintenance


def trial(old="s3", new="waveshare"):
    samples = []
    for i in range(4):
        count = max(0, i - 1)
        row = dict(at_ms=i * 1000, elections=0, gateway=new if i else old,
                   nodes={old: ["leader", "a000", 11], new: ["router", "9000", 11],
                          "peer": ["router", "8000", 11]},
                   routes={"a000": "low" if i else "med", "9000": "med"},
                   selected="9000" if i else "a000", requests=8 + count,
                   replies=6 + count, denied=1, expiries=4)
        if i >= 2:
            row["probe"] = dict(seq=i, reply_seq=i, sent_ms=i * 1000 - 500, received_ms=i * 1000 - 490)
        samples.append(row)
    return dict(departing=old, survivor=new, deadline_ms=3500, samples=samples)


for a, b in permutations(("s3", "waveshare", "mp10", "p4"), 2):
    evidence = json.loads(json.dumps(trial(a, b)), object_pairs_hook=maintenance.unique)
    assert maintenance.check(evidence) == dict(departing=a, survivor=b, verified_intervals=2, elapsed_ms=3000)


def reject(edit, *, cancelled=False):
    data = cancellation() if cancelled else trial()
    edit(data, data["samples"])
    try:
        maintenance.check(data, cancelled=cancelled)
    except ValueError:
        return
    raise AssertionError("ambiguous maintenance evidence accepted")


def traffic_before_probes(rows, requests, replies):
    for row in rows[1:]:
        row["requests"] += requests
        row["replies"] += replies


for edit in (
    lambda d, s: traffic_before_probes(s, 15, 3),
    lambda d, s: traffic_before_probes(s, 1, 1),
    lambda d, s: traffic_before_probes(s, 0, 1),
    lambda d, s: d.update(survivor="s3"),
    lambda d, s: d.update(departing="unknown"),
    lambda d, s: d.update(deadline_ms=3000),
    lambda d, s: s.pop(),
    lambda d, s: s[1]["nodes"].update(peer=["router", "8000", 12]),
    lambda d, s: s[1]["nodes"].update(peer=["router", "8001", 11]),
    lambda d, s: s[2]["nodes"].update(peer=["router", "9000", 11]),
    lambda d, s: s[3]["nodes"].update(waveshare=["router", "9400", 11]),
    lambda d, s: s[2]["nodes"].update(waveshare=["leader", "9000", 11]),
    lambda d, s: s[2]["nodes"].update(s3=["router", "a000", 11]),
    lambda d, s: s[2].update(elections=1),
    lambda d, s: s[2].update(at_ms=1000),
    lambda d, s: s[2].update(gateway="s3"),
    lambda d, s: s[1].update(selected="a000"),
    lambda d, s: s[1]["routes"].update(a000="med"),
    lambda d, s: s[2]["routes"].update(b000="med"),
    lambda d, s: s[2].update(requests=8),
    lambda d, s: s[3].update(replies=7),
    lambda d, s: s[3].update(denied=2),
    lambda d, s: s[1].update(expiries=5),
    lambda d, s: s[2].pop("probe"),
    lambda d, s: s[2]["probe"].update(reply_seq=1),
    lambda d, s: s[3]["probe"].update(seq=2, reply_seq=2),
    lambda d, s: s[3]["probe"].update(seq=4, reply_seq=4),
    lambda d, s: s[2]["probe"].update(sent_ms=1000),
    lambda d, s: s[2]["probe"].update(received_ms=2001),
    lambda d, s: s[2].update(denied=True),
):
    reject(edit)

try:
    json.loads('{"a000":"low","a000":"med"}', object_pairs_hook=maintenance.unique)
except ValueError:
    pass
else:
    raise AssertionError("accepted duplicate route")
print("PASS  offline maintenance replay verifies independent probes and stable identities for 12 directed pairs")


def cancellation(old="s3", new="waveshare"):
    data = trial(old, new)
    data.update(deadline_ms=5200, automatic=dict(routeprf=True, rioprf=True), commands=[])
    for name, start in (("routeprf low", 200), ("rioprf low", 300),
                        ("rioprf clear", 5400), ("routeprf clear", 5500)):
        data["commands"].append(dict(board=old, command="ot br " + name, start_ms=start,
                                     done_ms=start + 50, result="Done"))
    samples = data["samples"]
    samples.insert(1, json.loads(json.dumps(samples[0])))
    for i, row in enumerate(samples):
        now = (100, 5300, 6000, 7000, 8000)[i]
        pref = "low" if i == 1 else "med"
        version = (255, 0, 1, 1, 1)[i]  # The 8-bit Network Data version wraps.
        row.update(at_ms=now, peer_ms=now - 80, gateway_ms=now - 40, rioprf=pref,
                   views={old: [version, pref], new: [version, pref], "peer": [255 if i == 1 else version, "med"]})
        row["routes"]["a000"] = "med"
        if "probe" in row:
            row["probe"].update(sent_ms=now - 500, received_ms=now - 490)
    return data


for a, b in permutations(sorted(maintenance.BOARDS), 2):
    data = cancellation(a, b)
    data["samples"][1]["peer_ms"] = data["deadline_ms"]
    for gateway in (a, b):
        data["samples"][1]["gateway"] = gateway
        assert maintenance.check(data, cancelled=True) == dict(
            departing=a, survivor=b, verified_intervals=2, elapsed_ms=7900, cancelled=True,
            timeout_observed_ms=5300, cleared_ms=5550, recovered_ms=6000)


def stale_leader(data, samples):
    for row in samples:
        row["nodes"][data["departing"]][0] = "router"
        row["nodes"]["peer"][0] = "leader"


def versions(data, demoted, restored):
    samples = data["samples"]
    for board in (data["departing"], data["survivor"]):
        samples[1]["views"][board][0] = demoted
    for row in samples[2:]:
        for view in row["views"].values():
            view[0] = restored


# With an unsampled leader the peer can still miss a demotion. Allow
# a 127-step peer advance across wrap, even with a 126-step first hop.
boundary = cancellation()
for row in boundary["samples"]:
    row["nodes"]["s3"][0] = "router"
versions(boundary, 125, 126)
assert maintenance.check(boundary, cancelled=True)["verified_intervals"] == 2

for edit in (
    stale_leader,
    lambda d, s: versions(d, 126, 127),  # peer 255 -> 127 is exactly half the range
    lambda d, s: versions(d, 126, 253),  # two +127 gateway updates look like -2 at the peer
    lambda d, s: d.pop("automatic"),
    lambda d, s: d["automatic"].update(routeprf=False),
    lambda d, s: d["automatic"].update(rioprf=1),
    lambda d, s: d.update(deadline_ms=350),
    lambda d, s: d.update(deadline_ms=5221),
    lambda d, s: d["commands"].pop(),
    lambda d, s: d["commands"].append(dict(d["commands"][0])),
    lambda d, s: d["commands"][0].update(start_ms=100),
    lambda d, s: d["commands"][1].update(command="ot br routeprf low"),
    lambda d, s: d["commands"][2].update(start_ms=5100),
    lambda d, s: d["commands"][2].update(start_ms=5300),
    lambda d, s: d["commands"][2].update(command="ot br routeprf clear"),
    lambda d, s: d["commands"][2].update(command="lab stop"),
    lambda d, s: d["commands"][3].update(command="ot br routeprf med"),
    lambda d, s: d["commands"][3].update(start_ms=5450),
    lambda d, s: d["commands"][3].update(result="Error"),
    lambda d, s: d["commands"][3].update(board="waveshare"),
    lambda d, s: s[1].update(selected="9000"),
    lambda d, s: s[1].update(gateway="mp10"),
    lambda d, s: s[1]["routes"].update(a000="low"),
    lambda d, s: s[1]["views"].update(peer=[0, "low"]),
    lambda d, s: s[1]["views"].update(waveshare=[0, "med"]),
    lambda d, s: s[1]["views"].update(s3=[255, "low"], waveshare=[255, "low"]),
    lambda d, s: s[1].update(rioprf="med"),
    lambda d, s: s[1].update(peer_ms=5199),
    lambda d, s: s[2].update(peer_ms=5550),
    lambda d, s: s[2].update(gateway_ms=5501),
    lambda d, s: s[2].update(rioprf="low"),
    lambda d, s: s[2]["views"].update(peer=[255, "med"]),
    lambda d, s: s[2]["views"].update(peer=[256, "med"]),
    lambda d, s: s[2]["views"].update(peer=[0, "med"], s3=[0, "med"], waveshare=[0, "med"]),
    lambda d, s: s[2]["views"].update(peer=[255, "med"], s3=[255, "med"], waveshare=[255, "med"]),
    lambda d, s: s[2]["nodes"].update(s3=["router", "a000", 11]),
    lambda d, s: s[2].update(elections=1),
    lambda d, s: s[2].update(gateway="s3"),
    lambda d, s: s[2].update(selected="a000"),
    lambda d, s: s[2].update(requests=9, replies=7),
    lambda d, s: s[3].update(gateway_ms=6000),
    lambda d, s: s[3].update(gateway_ms=6509),
    lambda d, s: s[3].update(peer_ms=7001),
    lambda d, s: s[3]["views"].update(peer=[2, "med"], s3=[2, "med"], waveshare=[2, "med"]),
    lambda d, s: s[3]["probe"].update(sent_ms=5551),
    lambda d, s: s[3]["probe"].update(reply_seq=1),
    lambda d, s: s[4].pop("probe"),
    lambda d, s: s[4]["probe"].update(seq=2, reply_seq=2),
    lambda d, s: s[4].update(denied=2),
    lambda d, s: s[4].update(requests=9),
    lambda d, s: s[4].update(replies=7),
    lambda d, s: s[4].update(expiries=5),
    lambda d, s: s.pop(),
):
    reject(edit, cancelled=True)

with tempfile.TemporaryDirectory() as directory:
    path = Path(directory) / "cancelled.json"
    command = [sys.executable, maintenance.__file__, str(path)]
    path.write_text(json.dumps(cancellation()))
    assert json.loads(subprocess.check_output(command + ["--cancelled"])) == maintenance.check(
        cancellation(), cancelled=True)
    # A cancellation must never qualify as a completed handoff, or vice versa.
    assert subprocess.run(command, capture_output=True).returncode == 2
    path.write_text(json.dumps(trial()))
    assert subprocess.run(command + ["--cancelled"], capture_output=True).returncode == 2
    path.write_text(json.dumps(cancellation()).replace('"peer_ms": 5920', '"peer_ms": 5, "peer_ms": 5920'))
    assert subprocess.run(command + ["--cancelled"], capture_output=True).returncode == 2
print("PASS  cancelled maintenance requires ordered clears, fresh convergence and survivor probes for 12 pairs")
