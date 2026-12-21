"""Exercise the qualification runner with no SDK, flash files or devices."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import qualify  # noqa: E402


def fixture(directory, failure=None, change=False):
    calls = []

    def command(*args, **kwargs):
        assert kwargs["check"] and kwargs["cwd"] == qualify.ROOT
        calls.append(args[0])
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
    assert calls[2:] == [("tools/build.sh", *mode, board)
                         for mode in ((), ("--ota",), ("--srp",), ("--mdns",)) for board in ("s3", "c3", "waveshare")]
    report = json.loads((directory / "report.json").read_text())
    assert report["builds"] == [[b, p] for p in ("factory", "ota", "srp", "mdns")
                                for b in qualify.BOARDS] and not report["checkout"]["dirty"]
    assert not (directory / "report.tmp").exists()

for failure in (*range(1, 15), None):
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
