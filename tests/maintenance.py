"""Synthetic planned handoff replay. No devices or network."""
from itertools import permutations
import json
from pathlib import Path
import sys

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


def reject(edit):
    data = trial()
    edit(data, data["samples"])
    try:
        maintenance.check(data)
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
