"""Serialize IDF builds that share this checkout's managed_components tree."""
import fcntl
import os
from pathlib import Path
import sys


if __name__ == "__main__":
    # Keep one stable inode across board changes. IDF can remove an entire
    # driver's sources during configuration of a different board.
    path = Path(__file__).resolve().parents[1] / "build-idf.lock"
    with path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Waiting for another ESP-IDF build in this checkout", file=sys.stderr, flush=True)
            fcntl.flock(lock, fcntl.LOCK_EX)
        os.set_inheritable(lock.fileno(), True)
        os.execvp("idf.py", ["idf.py", *sys.argv[1:]])
