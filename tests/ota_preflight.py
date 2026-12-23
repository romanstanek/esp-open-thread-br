"""Exercise app-only candidate selection without devices or an SDK."""
import copy
from functools import reduce
import hashlib
from operator import xor
from pathlib import Path
import subprocess
import sys
import tempfile
import json

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from ota_preflight import check


def fixture(tag, board="s3", profile="ota"):
    body = bytearray(304)
    body[1] = 2
    body[0], body[3], body[12], body[23] = 0xe9, 0x30, 9, 1  # S3, 8 MB, appended SHA
    if board == "mp10":
        body[3] = 0x40  # S3, 16 MB
    elif board == "p4":
        body[2:4] = bytes([2, 0x40])  # DIO, 16 MB
        body[12] = 18
        body[17:19] = (199).to_bytes(2, "little")  # P4 revision 0.00 to 1.99
    body[28:32] = (256).to_bytes(4, "little")
    body[32:36] = (0xabcd5432).to_bytes(4, "little")
    body[176:208] = bytes.fromhex(tag * 64)
    body[292:296] = (4).to_bytes(4, "little")
    body[296:300] = b"data"
    body[-1] = reduce(xor, body[32:288] + body[296:300], 0xef)
    image = bytes(body) + hashlib.sha256(body).digest()
    row = {"board": board, "profile": profile, "layout": "ota", "app_elf_sha256": tag * 64,
           "flash_files": {"bootloader/bootloader.bin": "d" * 64,
                           "open_br_ping.bin": hashlib.sha256(image).hexdigest(),
                           "partition_table/partition-table.bin": "e" * 64}}
    return {"sdk": {"esp-idf": "a" * 40, "openthread": "b" * 40, "lwip": "c" * 40},
            "idf_patch_sha256": "b" * 64,
            "checkout": {"commit": tag * 40, "dirty": False}, "builds": [row]}, image


old, original = fixture("a")
new, image = fixture("b")
del old["builds"][0]["profile"]  # Older W5500 reports predate explicit profiles.
log = "ota_slot=ota_0 version=v1 ota_state=valid trial=none fallback=0 deadline_s=-1 elf=" + "a" * 64 + "\n"
assert check("s3", old, new, log, image) == "ota_1"
assert check("s3", old, new, log.replace("ota_0", "ota_1").replace("none", "valid"), image) == "ota_0"


def reject(candidate=new, capture=log, data=image, baseline=old, *, board="s3", profile="ota"):
    try:
        check(board, baseline, candidate, capture, data, profile=profile)
    except ValueError:
        return
    raise AssertionError("accepted invalid update")


for bad in ("", log * 2, log + "open-br> " + log.replace("ota_0", "ota_1"),
            log.replace("valid", "pending_verify"), log.replace("valid", "untracked"), log.replace("none", "failed"),
            log.replace("ota_0", "factory"), log.replace("a" * 64, "b" * 64)):
    reject(capture=bad)
for bad in (original, image[:-1], image + b"x", bytes(2097153)):
    reject(data=bad)
reject(candidate=old, data=original)
reject(candidate=dict(new, sdk=dict(new["sdk"], lwip="d" * 40)))
reject(candidate=dict(new, idf_patch_sha256="c" * 64))
for fields in ({"sdk": True}, {"sdk": {"esp-idf": "a" * 40}},
               {"sdk": dict(new["sdk"], lwip="g" * 40)}, {"sdk": dict(new["sdk"], extra="a" * 40)},
               {"idf_patch_sha256": "junk"}):
    reject(baseline=dict(old, **fields), candidate=dict(new, **fields))


# Keep the report hash consistent and recalculate the appended hash after header edits.
def altered(report, image, offset, replacement):
    body = bytearray(image[:-32])
    if offset is None:
        data = bytes(body) + bytes(32)  # Bad appended digest.
    else:
        body[offset:offset + len(replacement)] = replacement
        if offset in (32, 176, 208):  # Isolate descriptor and fast-NUD checks.
            body[-1] = reduce(xor, body[32:288] + body[296:300], 0xef)
        data = bytes(body) + hashlib.sha256(body).digest()
    bad = copy.deepcopy(report)
    bad["builds"][0]["flash_files"]["open_br_ping.bin"] = hashlib.sha256(data).hexdigest()
    return bad, data


for offset, replacement in ((0, b"\x00"), (3, b"\x40"), (12, b"\x05"), (32, b"\x00"),
                            (176, b"\x00"), (208, b"Experimental RA reachable_time_ms="), (None, None)):
    bad, data = altered(new, image, offset, replacement)
    reject(candidate=bad, data=data)

# Matching appended and report hashes do not prove the ESP segment table,
# checksum or padding boundary. Include a corrupt non-descriptor segment.
for offset, replacement in ((1, b"\x00"), (1, b"\x11"), (1, b"\x03"),
                            (28, (4096).to_bytes(4, "little")),
                            (292, (8).to_bytes(4, "little")),
                            (292, (5).to_bytes(4, "little")),
                            (296, b"X"), (303, bytes([image[303] ^ 1])),
                            (304, bytes(15) + image[303:304])):
    bad, data = altered(new, image, offset, replacement)
    reject(candidate=bad, data=data)
changed = copy.deepcopy(new)
changed["builds"][0]["flash_files"]["open_br_ping.bin"] = "1" * 64
reject(candidate=changed)
changed = copy.deepcopy(new)
changed["builds"][0]["flash_files"]["bootloader/bootloader.bin"] = "1" * 64
reject(candidate=changed)
if len(sys.argv) == 2:
    actual = subprocess.check_output([sys.argv[1], "valid"], text=True).splitlines()
    assert check("s3", old, new, actual[-1], image) == "ota_0"
for key, value in (("board", "waveshare"), ("profile", "srp"), ("layout", "factory")):
    bad = copy.deepcopy(new)
    bad["builds"][0][key] = value
    reject(candidate=bad)
bad = copy.deepcopy(new)
bad["builds"][0]["flash_files"]["partition_table/partition-table.bin"] = "c" * 64
reject(candidate=bad)
reject(candidate=dict(new, builds=new["builds"] * 2))
reject(candidate=dict(new, checkout=dict(new["checkout"], dirty=True)))


def board_checks(board, profile):
    baseline, _ = fixture("a", board, profile)
    candidate, data = fixture("b", board, profile)
    assert check(board, baseline, candidate, log, data, profile=profile) == "ota_1"
    assert check(board, baseline, candidate, log.replace("ota_0", "ota_1"), data, profile=profile) == "ota_0"

    def refused(old_report=baseline, new_report=candidate, app=data, selected=profile):
        reject(candidate=new_report, data=app, baseline=old_report, board=board, profile=selected)

    # MP10 and Waveshare have identical chip/flash headers. Require the board
    # and profile in both trusted reports, even when image hashes still match.
    other = "ota-recovery" if profile == "ota" else "ota"
    refused(selected=other)
    for source in (baseline, candidate):
        for change in ("missing", "wrong", "ambiguous", "board"):
            bad = copy.deepcopy(source)
            row = bad["builds"][0]
            if change == "missing":
                del row["profile"]
            elif change == "wrong":
                row["profile"] = other
            elif change == "ambiguous":
                bad["builds"].append(dict(row, profile=other))
            else:
                row["board"] = "waveshare" if board == "mp10" else "mp10"
            if source is baseline:
                refused(old_report=bad)
            else:
                refused(new_report=bad)

    if board == "mp10":
        # Matching labels cannot grant the P4-only recovery profile.
        unsupported_old, _ = fixture("a", board, "ota-recovery")
        unsupported_new, _ = fixture("b", board, "ota-recovery")
        refused(unsupported_old, unsupported_new, selected="ota-recovery")

    edits = [(3, b"\x30"), (12, b"\x09" if board == "p4" else b"\x12"), (13, b"\x01")]
    if board == "p4":
        edits += [(2, b"\x00"), (15, b"\x01"), (17, b"\xc8")]
    for offset, value in edits:
        bad, app = altered(candidate, data, offset, value)
        refused(new_report=bad, app=app)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "old").write_text(json.dumps(baseline))
        (root / "new").write_text(json.dumps(candidate))
        (root / "app").write_bytes(data)
        (root / "log").write_text(log)
        cmd = [sys.executable, "-B", Path(sys.path[0]) / "ota_preflight.py", board, "old", "new", "log", "app"]
        args = [] if profile == "ota" else ["--profile", profile]
        assert "ota_1" in subprocess.check_output(cmd + args, cwd=root, text=True)
        wrong = [] if profile == "ota-recovery" else ["--profile", "ota-recovery"]
        assert subprocess.run(cmd + wrong, cwd=root, capture_output=True).returncode != 0


for board, profile in (("mp10", "ota"), ("p4", "ota"), ("p4", "ota-recovery")):
    board_checks(board, profile)

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / "old").write_text(json.dumps(old))
    (root / "new").write_text(json.dumps(new))
    (root / "app").write_bytes(image)
    (root / "log").write_text(log)
    cmd = [sys.executable, Path(sys.path[0]) / "ota_preflight.py", "s3", "old", "new", "log", "app"]
    assert "ota_1" in subprocess.check_output(cmd, cwd=root, text=True)
    (root / "log").write_text(log + "ota_slot=private-marker")
    result = subprocess.run(cmd, cwd=root, capture_output=True, text=True)
    assert result.returncode and "private-marker" not in result.stderr + result.stdout
print("PASS  offline OTA identity, layout, slot and candidate checks")
