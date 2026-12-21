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
                         for mode in ((), ("--ota",), ("--srp",)) for board in ("s3", "c3", "waveshare")]
    report = json.loads((directory / "report.json").read_text())
    assert report["builds"] == [[b, p] for p in ("factory", "ota", "srp")
                                for b in qualify.BOARDS] and not report["checkout"]["dirty"]
    assert not (directory / "report.tmp").exists()

for failure in (1, 2, 5, 8, 9, 11, None):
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

print("PASS  nine build profiles, failure propagation and changed checkout rejection")
