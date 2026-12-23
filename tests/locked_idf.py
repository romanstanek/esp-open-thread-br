"""Hold the first fake build across exec and verify the second waits."""
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile


def line(stream):
    assert select.select([stream], [], [], 10)[0], "Timed out waiting for build"
    return stream.readline().strip()


with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    (root / "tools").mkdir()
    wrapper = shutil.copy(Path(__file__).resolve().parents[1] / "tools/locked_idf.py", root / "tools")
    fake = root / "idf.py"
    fake.write_text('#!/bin/sh\necho "$1"\nread -r code\nexit "$code"\n')
    fake.chmod(0o755)

    def build(board):
        return subprocess.Popen([sys.executable, wrapper, board], cwd=root,
                                env=dict(os.environ, PATH=directory + os.pathsep + os.environ["PATH"]),
                                text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    with build("mp10") as first:
        try:
            assert line(first.stdout) == "mp10"
            with build("s3") as second:
                try:
                    assert "Waiting for another ESP-IDF build" in line(second.stderr)
                    assert not select.select([second.stdout], [], [], 0)[0]
                    first.communicate("7\n", timeout=10)
                    assert first.returncode == 7
                    assert line(second.stdout) == "s3"
                    second.communicate("0\n", timeout=10)
                    assert second.returncode == 0
                finally:
                    if second.poll() is None:
                        second.kill()
        finally:
            if first.poll() is None:
                first.kill()
print("PASS  concurrent IDF builds serialize and release the checkout after failure")
