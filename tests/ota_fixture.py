"""Synthetic two-segment OTA report and application."""
from functools import reduce
import hashlib
from operator import xor


def fixture(tag, board="s3", profile="ota"):
    body = bytearray(304)
    body[1] = 2
    body[0], body[2], body[3], body[12], body[23] = 0xe9, 2, 0x3f, 9, 1  # S3, DIO 80 MHz, 8 MB
    if board == "mp10":
        body[3] = 0x4f  # S3, 16 MB
    elif board == "p4":
        body[2:4] = bytes([2, 0x40])  # DIO, 16 MB
        body[12] = 18
        body[17:19] = (199).to_bytes(2, "little")  # P4 revision 0.00 to 1.99
    body[28:32] = (256).to_bytes(4, "little")
    body[32:36] = (0xabcd5432).to_bytes(4, "little")
    body[48:52] = b"host"
    body[176:208] = bytes.fromhex(tag * 64)
    transport = b"p4" if board == "p4" else b"uart"
    markers = b"boot_check=match\0" + transport + b"_boot_id=%016llx\n\0"
    body[208:208 + len(markers)] = markers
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
