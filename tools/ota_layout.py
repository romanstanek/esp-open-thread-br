"""Parse a generated ESP-IDF partition table and check the lab flash layouts.

The factory layout is the default. The OTA layout (tools/build.sh --ota) adds
otadata and two equal app slots while keeping nvs, phy_init and br_lab at the
same offsets and sizes, so switching layouts never moves stored data.
"""
import hashlib
import struct

TABLE_OFFSET = 0x8000
TABLE_MAX = 0xC00
ENTRY = struct.Struct("<2sBBII16sI")
MAGIC, MD5_MAGIC = b"\xaa\x50", b"\xeb\xeb"
APP, DATA = 0x00, 0x01
FACTORY, OTA_0, OTA_1 = 0x00, 0x10, 0x11
SUB_OTA, SUB_PHY, SUB_NVS = 0x00, 0x01, 0x02
MB = 0x100000

# (label, type, subtype, offset, size). Shared rows must never move.
SHARED = (
    ("nvs", DATA, SUB_NVS, 0x9000, 0x6000),
    ("phy_init", DATA, SUB_PHY, 0x11000, 0x1000),
    ("br_lab", DATA, SUB_NVS, 0x500000, 0x8000),
)
LAYOUTS = {
    "factory": SHARED + (("factory", APP, FACTORY, 0x20000, 2 * MB),),
    "ota": SHARED + (
        ("otadata", DATA, SUB_OTA, 0xF000, 0x2000),
        ("ota_0", APP, OTA_0, 0x20000, 2 * MB),
        ("ota_1", APP, OTA_1, 0x220000, 2 * MB),
    ),
}


class LayoutError(Exception):
    pass


def parse(blob):
    """Return the entries of a binary partition table, checking its MD5."""
    if len(blob) != TABLE_MAX:
        raise LayoutError(f"Partition table has unexpected length {len(blob)}")
    entries, md5_ok = [], False
    for pos in range(0, len(blob), ENTRY.size):
        raw = blob[pos:pos + ENTRY.size]
        if raw == b"\xff" * ENTRY.size:
            if blob[pos:] != b"\xff" * (TABLE_MAX - pos):
                raise LayoutError("Unexpected data after partition table")
            break
        if raw[:2] == MD5_MAGIC:
            if md5_ok or raw[2:16] != b"\xff" * 14 or raw[16:] != hashlib.md5(blob[:pos]).digest():
                raise LayoutError("Partition table MD5 mismatch")
            md5_ok = True
            continue
        magic, ptype, subtype, offset, size, label, flags = ENTRY.unpack(raw)
        if magic != MAGIC or md5_ok:
            raise LayoutError(f"Malformed partition entry at byte {pos}")
        entries.append((label.rstrip(b"\0").decode(), ptype, subtype, offset, size, flags))
    if not md5_ok:
        raise LayoutError("Partition table has no MD5 entry")
    return entries


def build(rows, flags=0):
    """Build a binary table like gen_esp32part.py does (used by the host tests)."""
    blob = b"".join(ENTRY.pack(MAGIC, t, s, o, n, label.encode(), flags) for label, t, s, o, n in rows)
    blob += MD5_MAGIC + b"\xff" * 14 + hashlib.md5(blob).digest()
    return blob + b"\xff" * (TABLE_MAX - len(blob))


def check(entries, layout, flash_size, app_size=None, bootloader_size=None, *, boot_offset=0):
    """Raise LayoutError unless entries are exactly the named layout and fit."""
    if layout not in LAYOUTS:
        raise LayoutError(f"Unknown layout {layout}")
    if any(e[5] for e in entries):
        raise LayoutError("Encrypted or read-only partition flags are not expected")
    rows = sorted(e[:5] for e in entries)
    want = sorted(LAYOUTS[layout])
    if rows != want:
        missing = [r[0] for r in want if r not in rows]
        extra = [r[0] for r in rows if r not in want]
        raise LayoutError(f"{layout} layout mismatch: missing/moved {missing}, unexpected {extra}")
    regions = sorted((o, o + n, label) for label, _, _, o, n in rows)
    regions.insert(0, (TABLE_OFFSET, TABLE_OFFSET + 0x1000, "partition table"))
    if bootloader_size is not None:
        regions.insert(0, (boot_offset, boot_offset + bootloader_size, "bootloader"))
    regions.sort()
    for (_, end, a), (start, _, b) in zip(regions, regions[1:]):
        if start < end:
            raise LayoutError(f"{a} overlaps {b}")
    if regions[-1][1] > flash_size:
        raise LayoutError(f"{regions[-1][2]} ends at {regions[-1][1]:#x}, beyond {flash_size // MB}MB flash")
    for label, ptype, _, offset, size in rows:
        align = 0x10000 if ptype == APP else 0x1000
        if offset % align or size % 0x1000:
            raise LayoutError(f"{label} is not aligned")
    apps = [r for r in rows if r[1] == APP]
    if layout == "ota" and (len(apps) != 2 or len({r[4] for r in apps}) != 1):
        raise LayoutError("OTA layout needs exactly two equal app slots and no factory app")
    slot = min(r[4] for r in apps)
    if app_size is not None and app_size > slot:
        raise LayoutError(f"App image {app_size} bytes exceeds {slot} byte slot")
    return slot


def check_flasher_args(args, layout, app_file, *, boot_offset=0):
    """Check that a serial flash of this build writes exactly the expected regions."""
    files = {int(k, 16): v for k, v in args["flash_files"].items()}
    want = {boot_offset: "bootloader/bootloader.bin", TABLE_OFFSET: "partition_table/partition-table.bin",
            0x20000: app_file}
    if layout == "ota":
        # Initial otadata is erased, so the bootloader starts ota_0 and any
        # otadata left at 0xF000 by older firmware is cleared.
        want[0xF000] = "ota_data_initial.bin"
    if files != want or len(args["flash_files"]) != len(want):
        raise LayoutError(f"Unexpected flash files {args['flash_files']}")

    return want


def check_flash_plan(args, response, layout, app_file, flash_size, *, p4=False):
    """Validate both ESP-IDF manifests, including the documented @flash_args."""
    want = check_flasher_args(args, layout, app_file, boot_offset=0x2000 if p4 else 0)
    # The pinned generator orders the same three options differently in JSON.
    options = {"--flash-mode": "dio", "--flash-freq": "40m" if p4 else "80m", "--flash-size": f"{flash_size // MB}MB"}
    lines = response.splitlines()
    for tokens in (args.get("write_flash_args", []), lines[0].split() if lines else []):
        if len(tokens) != 2 * len(options) or dict(zip(tokens[::2], tokens[1::2])) != options:
            raise LayoutError(f"Unexpected flash options {tokens}")
    writes = [[hex(offset), path] for offset, path in sorted(want.items())]
    if [line.split() for line in lines[1:]] != writes:
        raise LayoutError("Unexpected writes in flash_args")
