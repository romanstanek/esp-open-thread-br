"""Exercise the qualification runner with no SDK, flash files or devices."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import qualify  # noqa: E402


def fixture(directory, failure=None, change=False, edit_log=False):
    calls = []

    def command(*args, **kwargs):
        assert kwargs["check"] and kwargs["cwd"] == qualify.ROOT
        calls.append(args[0])
        if edit_log and len(calls) == 2:
            (directory / "sdk.log").write_bytes(b"modified during host tests")
        if failure == len(calls):
            raise subprocess.CalledProcessError(1, args[0])

    initial = {"commit": "a", "dirty": False}
    final = {"commit": "b", "dirty": False} if change else initial
    with patch.object(qualify, "checkout", side_effect=[initial, final]), \
            patch.object(qualify, "git", return_value="revision"), \
            patch.object(qualify, "record", side_effect=lambda board, profile: [board, profile]), \
            patch("subprocess.run", side_effect=command):
        with contextlib.redirect_stdout(io.StringIO()):
            qualify.qualify(Path("fake-sdk"), directory)
    return calls


with tempfile.TemporaryDirectory() as tmp:
    directory = Path(tmp)
    calls = fixture(directory)
    assert calls[:2] == [("tools/check-sdk.sh",), ("tools/test.sh",)]
    assert calls[2:] == [("tools/build.sh", *( () if profile == "factory" else ("--" + profile,) ), board)
                         for profile in qualify.PROFILES for board in qualify.BOARDS]
    report = json.loads((directory / "report.json").read_text())
    assert report["builds"] == [[b, p] for p in qualify.PROFILES for b in qualify.BOARDS]
    assert not report["checkout"]["dirty"]
    expected_logs = ["sdk.log", "host.log"] + [
        f"{profile}-{board}.log" for profile in qualify.PROFILES for board in qualify.BOARDS]
    assert set(report["logs"]) == set(expected_logs)
    assert set(report["logs"].values()) == {hashlib.sha256(b"").hexdigest()}
    check = [sys.executable, qualify.__file__, "--check-logs", str(directory)]
    assert subprocess.run(check, capture_output=True).returncode == 0
    (directory / "sdk.log").write_text("edited")
    assert subprocess.run(check, capture_output=True).returncode != 0
    assert qualify.digest(directory / "sdk.log") != report["logs"]["sdk.log"]
    assert not (directory / "report.tmp").exists()

with tempfile.TemporaryDirectory() as tmp:
    directory = Path(tmp)
    try:
        fixture(directory, edit_log=True)
    except ValueError as error:
        assert "logs changed" in str(error)
    else:
        raise AssertionError("accepted an edited SDK log")
    assert not (directory / "report.json").exists()
print("PASS  log changes detected during qualification and after publication")

runs = 2 + len(qualify.PROFILES) * len(qualify.BOARDS)
for failure in (*range(1, runs + 1), None):
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        try:
            fixture(directory, failure, change=failure is None)
        except subprocess.CalledProcessError:
            assert failure is not None
        except SystemExit as error:
            assert failure is None and "Checkout changed" in str(error)
        else:
            raise AssertionError("incomplete qualification accepted")
        assert not (directory / "report.json").exists()

print("PASS  twelve build profiles, failure propagation and changed checkout rejection")

# Verify dirty-to-dirty changes that a tracked diff alone cannot detect.
with tempfile.TemporaryDirectory() as tmp, patch.object(qualify, "ROOT", Path(tmp)):
    root = Path(tmp)
    source = root / "new\nmodule.c"
    source.write_text("before")
    link = root / "alias"
    link.symlink_to("missing")
    paths = b"alias\x00new\nmodule.c\x00"
    with patch.object(qualify, "git", return_value="dirty"), patch(
            "subprocess.check_output", side_effect=lambda args, **kw: paths if args[1] == "ls-files" else b""):
        original = qualify.checkout()
        source.write_text("after")
        changed = qualify.checkout()
        assert original != changed and changed == qualify.checkout()
        source.write_text("before")
        assert original == qualify.checkout()
        link.unlink()
        link.symlink_to("other")
        assert original != qualify.checkout()
print("PASS  qualification detects untracked content and symlink changes")

with tempfile.TemporaryDirectory() as tmp:
    build = Path(tmp)
    for profile, flags in (("factory", "000"), ("ota", "100"), ("srp", "010"), ("mdns", "011")):
        options = ("LAB_OTA", "LAB_SRP", "LAB_SRP_MDNS")
        lines = ["LAB_BOARD:STRING=c3"] + [
            f"{key}:BOOL={'ON' if bit == '1' else 'OFF'}" for key, bit in zip(options, flags)]
        cache = build / "CMakeCache.txt"
        cache.write_text("\n".join(lines))
        qualify.check_profile(build, "c3", profile)
        for board, variant in (("s3", profile), ("c3", "srp" if profile == "mdns" else "mdns"),
                               ("c3", profile)):
            if (board, variant) == ("c3", profile):
                cache.write_text("\n".join(lines[:-1]))
            try:
                qualify.check_profile(build, board, variant)
            except SystemExit as error:
                assert "configuration mismatch" in str(error)
            else:
                raise AssertionError("mislabelled build accepted")
print("PASS  qualification rejects incorrect boards, profiles and incomplete caches")


def app_image(elf, chip, flash_nibble, *, elf_digest=None, checksum=True, magic=0xe9):
    header = bytearray(24)
    header[0] = magic
    header[3] = (flash_nibble << 4) | 0x0f
    header[12:14] = chip.to_bytes(2, "little")
    header[23] = 1
    segment = (0).to_bytes(4, "little") + (256).to_bytes(4, "little")
    desc = bytearray(256)
    desc[0:4] = (0xabcd5432).to_bytes(4, "little")
    desc[144:176] = hashlib.sha256(elf).digest() if elf_digest is None else elf_digest
    body = bytes(header) + segment + bytes(desc)
    return body + (hashlib.sha256(body).digest() if checksum else b"\x00" * 32)


def drivers():
    return {
        name: {"version": version, "component_hash": hashlib.sha256(name.encode()).hexdigest()}
        for name, version in (
            ("espressif/ethernet_init", "1.5.0"),
            ("espressif/w5500", "2.0.1"),
            ("espressif/wiznet_common", "1.1.0"),
        )
    }


deps = drivers()
for name in qualify.ETHERNET_DRIVERS:
    broken = {key: dict(value) for key, value in deps.items()}
    broken[name]["component_hash"] = broken[name]["component_hash"].upper()
    try:
        qualify.ethernet_evidence(broken)
    except ValueError as error:
        assert name in str(error) and "hash" in str(error)
    else:
        raise AssertionError("non-lowercase Ethernet component hash accepted")
    broken[name]["version"] = " 1.5.0"
    broken[name]["component_hash"] = deps[name]["component_hash"]
    try:
        qualify.ethernet_evidence(broken)
    except ValueError as error:
        assert "version" in str(error)
    else:
        raise AssertionError("padded Ethernet version accepted")
assert qualify.ethernet_evidence(deps) == deps
try:
    qualify.ethernet_evidence({})
except ValueError as error:
    assert "ethernet_init" in str(error)
else:
    raise AssertionError("missing Ethernet driver accepted")


def lock_dependencies(text):
    # Top-level lock entries only. Nested dependency versions are indented further.
    found = {}
    current = None
    for line in text.splitlines():
        if len(line) > 2 and line.startswith("  ") and not line.startswith("   ") and line.endswith(":"):
            current = line[2:-1]
            found[current] = {}
        elif current and line.startswith("    version: "):
            found[current]["version"] = line.split(": ", 1)[1].strip().strip("'\"")
        elif current and line.startswith("    component_hash: "):
            found[current]["component_hash"] = line.split(": ", 1)[1].strip()
    return found


for lock_name in ("dependencies.lock", "dependencies.esp32c3.lock"):
    evidence = qualify.ethernet_evidence(lock_dependencies((qualify.ROOT / lock_name).read_text()))
    assert [evidence[name]["version"] for name in qualify.ETHERNET_DRIVERS] == ["1.5.0", "2.0.1", "1.1.0"]
print("PASS  qualification requires Ethernet driver versions and component hashes")

elf = b"elf-bytes"
for board, (chip, flash) in qualify.BOARD_IMAGE.items():
    qualify.check_application(app_image(elf, chip, flash), hashlib.sha256(elf).hexdigest(), board)
    try:
        other = "c3" if board != "c3" else "s3"
        qualify.check_application(app_image(elf, chip, flash), hashlib.sha256(elf).hexdigest(), other)
    except SystemExit as error:
        assert "target mismatch" in str(error)
    else:
        raise AssertionError("image for another board accepted")
for image, text in (
        (app_image(elf, 9, 3, elf_digest=b"\x11" * 32), "do not match"),
        (app_image(elf, 9, 3, checksum=False), "digest mismatch"),
        (app_image(elf, 9, 3)[:-40], "descriptor"),
        (app_image(elf, 9, 3, magic=0), "descriptor")):
    try:
        qualify.check_application(image, hashlib.sha256(elf).hexdigest(), "s3")
    except SystemExit as error:
        assert text in str(error)
    else:
        raise AssertionError("unbound application image accepted")
print("PASS  qualification binds the application digest to the board image")

with tempfile.TemporaryDirectory() as tmp:
    directory = Path(tmp)
    try:
        qualify.command_logs(directory)
    except ValueError as error:
        assert "sdk.log" in str(error)
    else:
        raise AssertionError("missing qualification log accepted")
    for name in ("sdk.log", "host.log"):
        (directory / name).write_bytes(b"")
    for profile in qualify.PROFILES:
        for board in qualify.BOARDS:
            (directory / f"{profile}-{board}.log").write_bytes(b"")
    (directory / "sdk.log").unlink()
    (directory / "sdk.log").symlink_to("host.log")
    try:
        qualify.command_logs(directory)
    except ValueError as error:
        assert "sdk.log" in str(error)
    else:
        raise AssertionError("symlinked qualification log accepted")
    (directory / "sdk.log").unlink()
    (directory / "sdk.log").write_bytes(b"sdk")
    (directory / "extra.log").write_bytes(b"extra")
    try:
        qualify.command_logs(directory)
    except ValueError as error:
        assert "Unexpected" in str(error)
    else:
        raise AssertionError("extra qualification log accepted")
print("PASS  qualification rejects missing, linked and unexpected command logs")


def install_yaml(payload):
    module = types.ModuleType("yaml")
    module.safe_load = lambda text: payload
    sys.modules["yaml"] = module


def build_tree(root, board, profile, image):
    build = root / (("build-" if profile == "factory" else f"build-{profile}-") + board)
    (build / "bootloader").mkdir(parents=True)
    (build / "partition_table").mkdir()
    (build / "bootloader/bootloader.bin").write_bytes(b"boot")
    (build / "partition_table/partition-table.bin").write_bytes(b"table")
    (build / "sdkconfig").write_text("CONFIG_IDF_TARGET=y\n")
    (build / "open_br_ping.elf").write_bytes(elf)
    (build / "open_br_ping.bin").write_bytes(image)
    if profile == "ota":
        (build / "ota_data_initial.bin").write_bytes(b"ota")
    flags = {"factory": "000", "ota": "100", "srp": "010", "mdns": "011"}[profile]
    options = ("LAB_OTA", "LAB_SRP", "LAB_SRP_MDNS")
    lines = [f"LAB_BOARD:STRING={board}"] + [
        f"{key}:BOOL={'ON' if bit == '1' else 'OFF'}" for key, bit in zip(options, flags)]
    (build / "CMakeCache.txt").write_text("\n".join(lines) + "\n")
    lock_name = "dependencies.esp32c3.lock" if board == "c3" else "dependencies.lock"
    (root / lock_name).write_text("dependencies: {}\n")


with tempfile.TemporaryDirectory() as tmp, patch.object(qualify, "ROOT", Path(tmp)):
    root = Path(tmp)
    chip, flash = qualify.BOARD_IMAGE["waveshare"]
    image = app_image(elf, chip, flash)
    install_yaml({"dependencies": {
        **{name: dict(value) for name, value in deps.items()},
        "idf": {"version": "6.2.0"},
    }})
    try:
        build_tree(root, "waveshare", "ota", image)
        row = qualify.record("waveshare", "ota")
        assert row["app_elf_sha256"] == hashlib.sha256(elf).hexdigest()
        assert row["flash_files"]["open_br_ping.bin"] == hashlib.sha256(image).hexdigest()
        assert row["ethernet_drivers"]["espressif/w5500"]["version"] == "2.0.1"
        assert row["versions"]["idf"] == "6.2.0"
        assert "ota_data_initial.bin" in row["flash_files"] and row["layout"] == "ota"
        # Same cache label, image built for the 8 MB S3.
        (root / "build-ota-waveshare/open_br_ping.bin").write_bytes(app_image(elf, 9, 3))
        try:
            qualify.record("waveshare", "ota")
        except SystemExit as error:
            assert "target mismatch" in str(error) and "waveshare" in str(error)
        else:
            raise AssertionError("8 MB image accepted as Waveshare")
        install_yaml({"dependencies": {name: {"version": "1"} for name in deps}})
        try:
            qualify.record("waveshare", "ota")
        except ValueError as error:
            assert "hash" in str(error)
        else:
            raise AssertionError("Ethernet evidence without component hashes accepted")
        install_yaml({"dependencies": None})
        try:
            qualify.record("waveshare", "ota")
        except ValueError as error:
            assert "component versions" in str(error)
        else:
            raise AssertionError("empty dependency lock accepted")
    finally:
        sys.modules.pop("yaml", None)
print("PASS  recorded builds keep Ethernet evidence and reject a mislabeled image")
