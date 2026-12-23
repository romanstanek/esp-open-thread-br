"""Offline two-router identity checks with synthetic console records."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import pair_preflight as pair
from qualify import BOARD_IMAGE, BOARDS, PROFILES, command_logs


def install_image(directory, row, *, modern=False, unknown=False, other_elf=False):
    body = bytearray(288)
    chip, flash = BOARD_IMAGE[row["board"]]
    body[0], body[2], body[3], body[12], body[23] = 0xe9, 2, (flash << 4) | 15, chip, 1
    body[28:32] = (256).to_bytes(4, "little")
    body[32:36] = (0xabcd5432).to_bytes(4, "little")
    body[176:208] = bytes.fromhex("0" * 64 if other_elf else row["app_elf_sha256"])
    if not unknown:
        body.extend(b"app_elf_sha256=%s\n\0host=%s uart=%d rx=%d tx=%d baud=%d role=%s channel=%u rcp=%s\n\0")
    if modern:
        body.extend(b"thread_router rloc16=%04x partition=%u\n\0")
    image = bytes(body) + hashlib.sha256(body).digest()
    (directory / "open_br_ping.bin").write_bytes(image)
    row["flash_files"] = {"open_br_ping.bin": hashlib.sha256(image).hexdigest()}


# ESP-IDF repeats identical compatibility aliases.
assert pair.sdkconfig_flags(b"CONFIG_ALIAS=10\nCONFIG_ALIAS=10\n") == {"ALIAS": "10"}

# Exercise the profile parser independently of the W5500 release matrix.
with tempfile.TemporaryDirectory() as tmp:
    build = Path(tmp) / "build-mp10"
    build.mkdir()
    defaults = (pair.ROOT / "boards/mp10.defaults").read_bytes()
    key = b"CONFIG_OPENTHREAD_RX_ON_WHEN_IDLE"
    disabled = b"# " + key + b" is not set"
    for setting in (disabled, key + b"=y", b"", key + b"=y\n" + disabled):
        config = defaults.replace(key + b"=n", setting)
        (build / "sdkconfig").write_bytes(config)
        try:
            pair.configuration("mp10", "factory", {"sdkconfig_sha256": hashlib.sha256(config).hexdigest()}, Path(tmp))
        except ValueError:
            assert setting != disabled
        else:
            assert setting == disabled


def rejected():
    try:
        pair.check(root, "factory", captures, root)
    except ValueError as exc:
        assert "PRIVATE" not in str(exc)
    else:
        raise AssertionError("ambiguous pair accepted")


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    for name in ["sdk", "host"] + [f"{p}-{b}" for p in PROFILES for b in BOARDS]:
        (root / (name + ".log")).write_text(name)
    report = dict(checkout=dict(commit="a" * 40, dirty=False), builds=[])
    captures = {}
    for board, char, role in [("s3", "b", "leader"), ("waveshare", "c", "router")]:
        config = root / ("build-" + board) / "sdkconfig"
        config.parent.mkdir()
        config.write_text((pair.ROOT / "boards" / (board + ".defaults")).read_text())
        report["builds"].append(dict(board=board, profile="factory", layout="factory",
                                     app_elf_sha256=char * 64,
                                     sdkconfig_sha256=hashlib.sha256(config.read_bytes()).hexdigest()))
        install_image(config.parent, report["builds"][-1])
        (root / f"factory-{board}.log").write_text(f"board={board} app_elf_sha256={char * 64}\n")
        captures[board] = root / (board + ".txt")
        captures[board].write_text(f"app_elf_sha256={char * 64}\r\nPRIVATE noise\r\n"
                                   f"host=esp32s3 uart=1 rx=17 tx=18 baud=460800 role={role} "
                                   "channel=20 rcp=PRIVATE radio\r\nNext boot: idle\r\n")
    report["logs"] = command_logs(root)
    path = root / "report.json"
    path.write_text(json.dumps(report))
    result = pair.check(root, "factory", captures, root)
    assert "PRIVATE" not in json.dumps(result)
    assert result["routers"]["s3"]["next_boot"] == {"mode": "idle"}
    wave = captures["waveshare"]
    good = wave.read_text()
    wave.write_text(good.replace("idle", "automatic, OMR=custom RIO=high (requires matching dataset)"))
    assert pair.check(root, "factory", captures, root)["routers"]["waveshare"]["next_boot"]["rio"] == "high"
    wave.write_text(good.replace("Next boot: idle",
                                 "lab enabled=1 requests=0 replies=0 denied=0\n"
                                 "manual_reverse_echo=0 reverse_requests=0 reverse_replies=0\n"
                                 "Next boot: idle"))
    assert pair.check(root, "factory", captures, root)["routers"]["waveshare"]["role"] == "router"
    leader = captures["s3"].read_text()
    captures["s3"].write_text(leader.replace("role=leader", "role=router"))
    assert pair.check(root, "factory", captures, root)["routers"]["s3"]["role"] == "router"
    captures["s3"].write_text(leader)
    wave.write_text(good)
    for old, new in [("c"*64, "b"*64), ("router", "leader"), ("router", "child"),
                     ("channel=20", "channel=21"), ("channel=20", "channel=020"),
                     ("channel=20 rcp=PRIVATE radio", "channel=020 rcp=PRIVATE radio channel=20"),
                     ("rx=17", "rx=10"), ("PRIVATE radio", "unknown"),
                     ("PRIVATE radio", "n.a."), ("PRIVATE radio", "null"),
                     ("PRIVATE radio", "x"*127), ("Next boot: idle", ""), ("idle", "automatic")]:
        wave.write_text(good.replace(old, new))
        rejected()
    for extra in (good, "Next boot setting updated. Current routing unchanged.", "time host=PRIVATE"):
        wave.write_text(good + extra)
        rejected()
    assert result["router_identity_checked"] is False
    wave.write_text(good)
    # Absence of both lines is acceptable only for verified legacy images.
    first = report["builds"][0]
    for options in ({"unknown": True}, {"other_elf": True}, {"modern": True}):
        install_image(root / "build-s3", first, **options)
        path.write_text(json.dumps(report))
        rejected()
    info = "thread_router rloc16=0400 partition=123456789"
    captures["s3"].write_text(leader.replace("Next boot:", info + "\nNext boot:"))
    rejected()  # Modern S3 and legacy Waveshare, each with its genuine format.
    other = info.replace("0400", "0800")
    wave.write_text(good.replace("Next boot:", other + "\nNext boot:"))
    rejected()  # A legacy image cannot have emitted the supplied identity.
    install_image(root / "build-waveshare", report["builds"][1], modern=True)
    path.write_text(json.dumps(report))
    checked = pair.check(root, "factory", captures, root)
    assert checked["router_identity_checked"] is True
    assert "123456789" not in json.dumps(checked)
    # A current checker can resolve a retained checkout from its standard
    # qualification directory without using any current-tree build files.
    directory = root / "build-qualification-test"
    directory.mkdir()
    for source in (*root.glob("*.log"), path):
        (directory / source.name).write_bytes(source.read_bytes())
    for location in ([directory], [root, "--build-root", root]):
        output = subprocess.check_output([sys.executable, "-B", pair.__file__, *location,
                                          "--profile", "factory", "--s3", captures["s3"],
                                          "--waveshare", wave], text=True)
        assert json.loads(output) == checked and "PRIVATE" not in output
    for bad in ("", info, other + "\n" + other, other + "0", other.replace("0800", "0801"),
                other.replace("0800", "fc00"), other.replace("123456789", "4294967296"),
                "noise " + other, other.replace("partition=", "partition=0")):
        wave.write_text(good.replace("Next boot:", bad + "\nNext boot:"))
        rejected()
    captures["s3"].write_text(leader)
    wave.write_text(good)
    rejected()  # Both modern status records truncated.
    for row in report["builds"]:
        install_image(root / ("build-" + row["board"]), row)
    path.write_text(json.dumps(report))
    assert not pair.check(root, "factory", captures, root)["router_identity_checked"]
    install_image(root / "build-s3", dict(first), modern=True)
    rejected()  # A valid replacement image with a different flash digest.
    install_image(root / "build-s3", first)
    report["checkout"]["dirty"] = True
    path.write_text(json.dumps(report))
    rejected()
    report["checkout"]["dirty"] = False
    report["builds"].append(report["builds"][0])
    path.write_text(json.dumps(report))
    rejected()
    report["builds"].pop()
    path.write_text(json.dumps(report))
    original = (root / "factory-s3.log").read_text()
    (root / "factory-s3.log").write_text(original * 2)
    report["logs"] = command_logs(root)
    path.write_text(json.dumps(report))
    rejected()
    (root / "factory-s3.log").write_text(original)
    report["logs"] = command_logs(root)
    path.write_text(json.dumps(report))
    (root / "factory-s3.log").write_text(original + "note " + original)
    report["logs"] = command_logs(root)
    path.write_text(json.dumps(report))
    rejected()
    (root / "factory-s3.log").write_text(original)
    report["logs"] = command_logs(root)
    path.write_text(json.dumps(report))
    wave_config = root / "build-waveshare" / "sdkconfig"
    saved = wave_config.read_bytes()
    wave_config.write_text((pair.ROOT / "boards" / "s3.defaults").read_text())
    report["builds"][1]["sdkconfig_sha256"] = hashlib.sha256(wave_config.read_bytes()).hexdigest()
    path.write_text(json.dumps(report))
    rejected()
    wave_config.write_bytes(saved)
    report["builds"][1]["sdkconfig_sha256"] = hashlib.sha256(saved).hexdigest()
    path.write_text(json.dumps(report))
    wave_config.write_text("\n".join(line for line in saved.decode().splitlines()
                                     if not line.startswith("CONFIG_LAB_RCP_RX=")) + "\n")
    report["builds"][1]["sdkconfig_sha256"] = hashlib.sha256(wave_config.read_bytes()).hexdigest()
    path.write_text(json.dumps(report))
    rejected()
    wave_config.write_bytes(saved)
    report["builds"][1]["sdkconfig_sha256"] = hashlib.sha256(saved).hexdigest()
    path.write_text(json.dumps(report))
    config.write_text("PRIVATE")
    rejected()

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    for name in ["sdk", "host"] + [f"{p}-{b}" for p in PROFILES for b in BOARDS]:
        (root / (name + ".log")).write_text(name)
    report = dict(checkout=dict(commit="a" * 40, dirty=False), builds=[])
    captures = {}
    uart = {"s3": "host=esp32s3 uart=1 rx=17 tx=18 baud=460800",
            "c3": "host=esp32c3 uart=1 rx=0 tx=1 baud=460800"}
    for profile, boards in (("factory", (("s3", "b", "leader"), ("c3", "d", "router"))),
                            ("ota", (("s3", "e", "leader"), ("waveshare", "f", "router")))):
        report["builds"] = []
        captures = {}
        for board, char, role in boards:
            directory = f"build-{board}" if profile == "factory" else f"build-{profile}-{board}"
            config = root / directory / "sdkconfig"
            config.parent.mkdir(exist_ok=True)
            config.write_text((pair.ROOT / "boards" / (board + ".defaults")).read_text())
            report["builds"].append(dict(board=board, profile=profile,
                                         layout="ota" if profile == "ota" else "factory",
                                         app_elf_sha256=char * 64,
                                         sdkconfig_sha256=hashlib.sha256(config.read_bytes()).hexdigest()))
            install_image(config.parent, report["builds"][-1])
            (root / f"{profile}-{board}.log").write_text(f"board={board} app_elf_sha256={char * 64}\n")
            captures[board] = root / f"{profile}-{board}.txt"
            host = uart.get(board, "host=esp32s3 uart=1 rx=17 tx=18 baud=460800")
            captures[board].write_text(f"app_elf_sha256={char * 64}\n{host} role={role} "
                                       "channel=26 rcp=SL-OPENTHREAD/lab\nNext boot: idle\n")
        report["logs"] = command_logs(root)
        (root / "report.json").write_text(json.dumps(report))
        result = pair.check(root, profile, captures, root)
        assert result["profile"] == profile
        assert {row["channel"] for row in result["routers"].values()} == {26}
        if profile == "factory":
            captures["c3"].write_text(captures["c3"].read_text().replace(
                "host=esp32c3 uart=1 rx=0 tx=1", "host=esp32s3 uart=1 rx=17 tx=18"))
            try:
                pair.check(root, "factory", captures, root)
            except ValueError as exc:
                assert "PRIVATE" not in str(exc)
            else:
                raise AssertionError("ambiguous pair accepted")
print("PASS  paired firmware identity, UART, role, channel, next boot and capture privacy")
