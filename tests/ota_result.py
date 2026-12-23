"""Replay SDK-selected metadata with synthetic app slots and console records."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from ota_fixture import fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from ota_layout import build, LAYOUTS, MB
from ota_result import review, SECTOR


def snapshot(binary, prior, event, sector):
    lines = subprocess.check_output([binary, str(prior), event, str(sector)], text=True,
                                    env=dict(os.environ, OPENBR_METADATA_FIXTURE="1")).splitlines()
    return tuple(bytes.fromhex(next(s for s in lines if s.startswith(key + " ")).split()[1])
                 for key in ("before", "after"))


def status(slot, tag, trial, fallback):
    return (f"ota_slot=ota_{slot} version=host ota_state=valid trial={trial} "
            f"fallback={fallback} deadline_s=-1 elf={tag*64}\n").encode()


def trial(directory, board, profile, prior, fallback, outcome, before, after):
    candidate = 1 - prior
    table = build(LAYOUTS["ota"])
    (directory / "partition-table.bin").write_bytes(table)
    for tag, name, slot in (("a", "baseline", prior), ("b", "candidate", candidate)):
        report, app = fixture(tag, board, profile)
        files = report["builds"][0]["flash_files"]
        files["partition_table/partition-table.bin"] = hashlib.sha256(table).hexdigest()
        (directory / (name + ".json")).write_text(json.dumps(report))
        (directory / (name + ".bin")).write_bytes(app)
        (directory / f"ota_{slot}.bin").write_bytes(app.ljust(2 * MB, b"\xff"))
    (directory / "before.otadata").write_bytes(before)
    (directory / "after.otadata").write_bytes(after)
    (directory / "before.log").write_bytes(status(prior, "a", "none", fallback))
    ok = outcome == "confirmed"
    if ok:
        (directory / "confirmed.log").write_bytes(status(candidate, "b", "valid", 1))
    selected = candidate if ok else prior
    (directory / "after.log").write_bytes(status(selected, "b" if ok else "a", "none", int(ok)))
    result = review(directory, board, profile, outcome)
    assert result["running_slot"] == selected and result["baseline_slot"] == prior
    assert not result["saved_profile_checked"]
    if prior or fallback or board == "p4":
        return

    dataset = b"".join(bytes([tag, len(data)]) + data for tag, data in (
        (0, bytes(3)), (1, bytes(2)), (2, bytes(8)), (3, b"OpenBR-Lab"),
        (5, bytes(16)), (7, bytes(8)), (14, bytes(8))))
    saved = bytes([1, 1, 255, 2, 253]) + bytes(7) + hashlib.sha256(dataset).digest()
    for stage in ("before", "after"):
        (directory / (stage + ".tlv")).write_bytes(dataset)
        (directory / (stage + ".profile")).write_bytes(saved)
    assert review(directory, board, profile, outcome, preserve=True)["saved_profile_checked"]

    def reject(name, data):
        path = directory / name
        old = path.read_bytes() if path.exists() else None
        path.write_bytes(data)
        try:
            review(directory, board, profile, outcome, preserve=True)
        except ValueError:
            pass
        else:
            raise AssertionError(f"false pass for {name}")
        if old is None:
            path.unlink()
        else:
            path.write_bytes(old)

    reject("after.otadata", before)
    reject("after.otadata", after[:-1])
    reject("after.otadata", after[SECTOR:] + after[:SECTOR])
    for index in (100, SECTOR + 24, SECTOR + 28):
        damaged = bytearray(after)
        damaged[index] ^= 1
        reject("after.otadata", damaged)
    reject("before.otadata", after)
    reject("before.log", status(0, "a", "none", 1))
    reject("after.log", (directory / "after.log").read_bytes().replace(b"host", b"wrong-version"))
    reject("after.log", status(selected, "b" if ok else "a", "valid", 1))
    reject("after.log", (directory / "after.log").read_bytes() * 2)
    reject("confirmed.log", status(candidate, "b", "none", 1))
    reject("ota_1.bin", (directory / "ota_0.bin").read_bytes())
    reject("ota_0.bin", (directory / "baseline.bin").read_bytes())
    reject("partition-table.bin", build(LAYOUTS["factory"]))
    reject("after.tlv", dataset[:-1] + b"x")
    reject("after.profile", saved[:3] + b"\x01" + saved[4:])
    reject("before.profile", saved[:12] + bytes(32))
    (directory / "after.tlv").unlink()
    os.link(directory / "before.tlv", directory / "after.tlv")
    try:
        review(directory, board, profile, outcome, preserve=True)
    except ValueError:
        pass
    else:
        raise AssertionError("reused dataset snapshot")


if __name__ == "__main__":
    binary, variant = sys.argv[1:]
    board = "s3" if variant == "uart" else "p4"
    profile = "ota-recovery" if variant == "recovery" else "ota"
    for prior in (0, 1):
        for first in (0, 1):
            for event, expected in (("confirm", "confirmed"), ("reject", "rejected"),
                                    ("spinel-restore", "rejected"),
                                    ("timeout", "aborted"), ("interrupted", "aborted")):
                with tempfile.TemporaryDirectory() as work:
                    trial(Path(work), board, profile, prior, int(first != prior), expected,
                          *snapshot(binary, prior, event, first))
    print(f"PASS  {variant} SDK metadata replay, both slots and sector orders, 20 outcomes")
