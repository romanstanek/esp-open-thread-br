"""Exercise both directions of the lab Matter policy without the JS SDK."""
from pathlib import Path
import subprocess
import sys

binary = Path(sys.argv[1] if len(sys.argv) > 1 else "build-host/matter-transit").resolve()
host = "fd5a:33b4:1701:1::2"
commands = []
expected = []


def send(command, reply):
    commands.append(command)
    expected.append(reply)


def probe(now, active=None, port=5550):
    # Include a third, ungranted peer in both prefixes and a different
    # client port. Alternate between small and maximum IPv6 datagrams.
    for prefix in (2, 3):
        for suffix in (3, 4, 5):
            peer = f"fd5a:33b4:1701:{prefix}::{suffix}"
            payload = "a5" * (1232 if suffix == 4 else 32)
            for client in (5550, 5551):
                wired, mesh = f"{host} {client}", f"{peer} 5540"
                for src, dst in ((wired, mesh), (mesh, wired)):
                    frame = f"{src} {dst} {payload}"
                    allowed = prefix == active and suffix in (3, 4) and client == port
                    send(f"{now} {frame}", "PASS " + frame if allowed else "DROP")


def verify():
    run = subprocess.run([binary, "dual"], input="\n".join(commands) + "\n", text=True,
                         capture_output=True, check=True, timeout=10)
    rows = run.stdout.splitlines()
    assert len(rows) == len(expected)
    for i, (row, target) in enumerate(zip(rows, expected)):
        assert row == target, f"unexpected forwarding at line {i + 1}: {commands[i][:68]}"
    commands.clear()
    expected.clear()


probe(0, 2)
send("RENUMBER", "RENUMBER")
probe(1)
send("GRANT 2", "GRANTED")
probe(2, 3)
send("DOWN", "DOWN")
probe(3)
send("UP", "UP")
probe(4)
send("GRANT 5 5551", "GRANTED")
probe(5, 3, 5551)
probe(300004, 3, 5551)
probe(300005)
verify()

# No link loss or session change. Restoring the original addresses must
# leave a previously valid request ineligible until an explicit new grant.
send("RENUMBER", "RENUMBER")
send("GRANT 10", "GRANTED")
probe(10, 3)
send("RETURN", "RETURN")
probe(11)
send("GRANT 12", "GRANTED")
probe(12, 2)
verify()

for first in ("DOWN", "RENUMBER"):
    run = subprocess.run([binary, "dual"], input=f"{first}\nRENUMBER\n", text=True,
                         capture_output=True, timeout=10)
    assert run.returncode == 2 and run.stdout == first + "\n"
print("PASS  two-peer OMR change revokes old grants across reconnect, client port change and expiry")
