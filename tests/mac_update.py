"""Check rejected TXT update transitions on a macOS LocalOnly DNS-SD publisher."""
from pathlib import Path
import secrets
import subprocess
import sys


def check(binary):
    for first, marker in (("update", "UPDATED desk"), ("rename", "READY lamp"), ("remove", "REMOVED")):
        result = subprocess.run(
            [binary, "--local-only", secrets.token_hex(4), "fd11::42"],
            input=f"{first}\nupdate\nquit\n", capture_output=True, text=True, timeout=25,
        )
        if (result.returncode != 1 or result.stdout != f"READY desk\n{marker}\n"
                or result.stderr != "Publisher failed (1)\n"):
            raise RuntimeError(f"unexpected LocalOnly publisher response to update after {first}")
    print("PASS  LocalOnly publisher rejects repeated, post-rename and post-removal TXT updates")


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())
