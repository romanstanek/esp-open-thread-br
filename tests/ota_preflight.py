"""Exercise app-only candidate selection without devices or an SDK."""
import copy
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import json

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from ota_preflight import check


def fixture(tag):
    body = bytearray(288)
    body[0], body[3], body[12], body[23] = 0xe9, 0x30, 9, 1  # S3, 8 MB, appended SHA
    body[28:32] = (256).to_bytes(4, "little")
    body[32:36] = (0xabcd5432).to_bytes(4, "little")
    body[176:208] = bytes.fromhex(tag * 64)
    image = bytes(body) + hashlib.sha256(body).digest()
    row = {"board": "s3", "layout": "ota", "app_elf_sha256": tag * 64,
           "flash_files": {"bootloader/bootloader.bin": "d" * 64,
                           "open_br_ping.bin": hashlib.sha256(image).hexdigest(),
                           "partition_table/partition-table.bin": "e" * 64}}
    return {"sdk": {"esp-idf": "a" * 40, "openthread": "b" * 40, "lwip": "c" * 40},
            "idf_patch_sha256": "b" * 64,
            "checkout": {"commit": tag * 40, "dirty": False}, "builds": [row]}, image


old, original = fixture("a")
new, image = fixture("b")
new["builds"][0]["profile"] = "ota"
log = "ota_slot=ota_0 version=v1 ota_state=valid trial=none fallback=0 deadline_s=-1 elf=" + "a" * 64 + "\n"
assert check("s3", old, new, log, image) == "ota_1"
assert check("s3", old, new, log.replace("ota_0", "ota_1").replace("none", "valid"), image) == "ota_0"


def reject(candidate=new, capture=log, data=image, baseline=old):
    try:
        check("s3", baseline, candidate, capture, data)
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

# Keep the report hash consistent even for an invalid application.
for offset, replacement in ((0, b"\x00"), (3, b"\x40"), (12, b"\x05"), (32, b"\x00"),
                            (176, b"\x00"), (208, b"Experimental RA reachable_time_ms="), (None, None)):
    body = bytearray(image[:-32])
    if offset is None:
        data = bytes(body) + bytes(32)  # Bad appended digest.
    else:
        body[offset:offset + len(replacement)] = replacement
        data = bytes(body) + hashlib.sha256(body).digest()
    bad = copy.deepcopy(new)
    bad["builds"][0]["flash_files"]["open_br_ping.bin"] = hashlib.sha256(data).hexdigest()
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
