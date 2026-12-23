"""Check Nexus multicast recovery with a controller waiting for takeover."""
import os
from pathlib import Path
import re
from select import select
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

ADDRESS = "ff35:40:fd00::100:1234"
PASS = "PASS  multicast payloads crossed MPL and sleepy polling"
PACKETS = [(mask, bytes([i]).hex() * 64) for i, mask in enumerate((1, 3, 0, 3, 2), 1)]


def encode(packets):
    return "".join(f"{mask} {payload}\n" for mask, payload in packets).encode()


def evidence(output):
    return [line for line in output.decode().splitlines()
            if line.startswith(("MATTER ", "takeover ", "permission ", "restored "))]


def receipt(line, step):
    mask, data = PACKETS[step]
    match = re.fullmatch(r"MATTER (\d) (\S+) (\S+) (\d+) (\d+)", line)
    assert match and int(match[1]) == mask and int(match[4]) > 0
    assert match[2] == (data if mask & 1 else "-")
    assert match[3] == (data if mask & 2 else "-")
    assert 0 < int(match[5]) <= 20000 if mask else int(match[5]) == 0


def wait_takeover(stream):
    # Poll the byte stream, not a buffered readline that could block on a
    # partial line or hide a second line already fetched from the pipe.
    deadline = monotonic() + 30
    output = bytearray()
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0 or not select([stream], [], [], remaining)[0]:
            raise TimeoutError("no takeover before retry input")
        chunk = os.read(stream.fileno(), 65536)
        if not chunk:
            raise RuntimeError("simulator exited before announcing takeover")
        output.extend(chunk)
        marker = re.search(rb"^takeover ms=(\d+)\n", output, re.M)
        if marker:
            rows = evidence(output[:marker.end()])
            assert len(rows) == 4
            for step in range(3):
                receipt(rows[step], step)
            ready = int(marker[1])
            assert 20000 <= ready <= 421000
            return bytes(output), ready


def trial(binary, replay, seed):
    with TemporaryDirectory() as tmp, subprocess.Popen(
            [binary, "--matter-outage", ADDRESS], cwd=tmp, env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        try:
            proc.stdin.write(encode(PACKETS[:3]))
            proc.stdin.flush()
            prefix, ready = wait_takeover(proc.stdout)
            # Keep the retry's recipient mask. Only the payload changes
            # between the successful trial and the exact replay control.
            retry = (3, PACKETS[2][1]) if replay else PACKETS[3]
            suffix, _ = proc.communicate(encode([retry, PACKETS[4]]), timeout=30)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    output = prefix + suffix
    rows = evidence(output)
    if replay:
        assert proc.returncode > 0 and len(rows) == 4 and PASS.encode() not in output
        assert re.search(rb"FAILED MatterMlr:\d+ - VerifyOrQuit\(droppedLen .*memcmp\(data, dropped, len\)", output)
        return ready
    assert proc.returncode == 0 and output.decode().splitlines()[-1] == PASS
    assert len(rows) == 9
    receipt(rows[5], 3)
    receipt(rows[8], 4)
    restored = re.fullmatch(r"restored ms=(\d+)", rows[6])
    assert restored and 0 < int(restored[1]) <= 200000
    # The grant was armed two seconds before power loss. Include the
    # 20 s delivery observation and 10 s membership convergence at reboot.
    later = ready + int(restored[1]) + 30000
    renewed = ready >= 298000
    assert rows[4] == f"permission step=3 elapsed={ready} rearm={int(renewed)}"
    assert rows[7] == f"permission step=4 elapsed={later} rearm={int(not renewed and later >= 298000)}"
    return ready


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve()
    if binary.is_dir():
        binary /= "openbr-mlr"
    # With the pinned radio build seed 56 outlasts the initial reservation.
    for seed in (1, 56):
        ready = trial(binary, False, seed)
        rejected = trial(binary, True, seed)
        assert ready == rejected
        print(f"PASS  Nexus seed {seed} signaled readiness at {ready} ms before retry and rejected an exact replay")
