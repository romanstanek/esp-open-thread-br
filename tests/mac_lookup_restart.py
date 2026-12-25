"""Exercise a real LocalOnly publisher restart while the simulated Thread proxy resolves AAAA."""
from pathlib import Path
from subprocess import Popen, PIPE, run
from contextlib import contextmanager, ExitStack
from secrets import token_hex
from select import select
import sys


def expect(child, message):
    if not select([child.stdout], [], [], 5)[0] or child.stdout.readline() != message:
        raise RuntimeError("missing LocalOnly synchronization marker")


@contextmanager
def publish(binary, instance, host, address, port):
    with Popen([binary, "--local-only"], stdin=PIPE, stdout=PIPE) as child:
        try:
            child.stdin.write(f"{instance} {host} {address} {port}\n".encode())
            child.stdin.flush()
            expect(child, b"READY\n")
            yield
            child.communicate(b"quit\n", timeout=5)
            if child.returncode:
                raise RuntimeError("publisher cleanup failed")
        finally:
            if child.poll() is None:
                child.kill()


def exercise(build, change):
    instance = token_hex(8).upper() + "-0000000000000001"
    host = token_hex(6).upper()
    proxy = build / "openbr-reverse-discovery"
    publisher = build / "matter-publisher"
    port = 5551 if change else 5550
    with ExitStack() as stack:
        with publish(publisher, instance, host, "fd11::42", 5550):
            pending = stack.enter_context(Popen([proxy, "--matter-local-pause", instance],
                                                stdin=PIPE, stdout=PIPE, stderr=PIPE))
            stack.callback(pending.kill)
            expect(pending, b"ADDRESS\n")
        stack.enter_context(publish(publisher, instance, host, "fd22::43", port))
        output, error = pending.communicate(b"A", timeout=8)
        expected = (3, b"") if change else (0, b"RESOLVED fd22::43 5550\n")
        if (pending.returncode, output) != expected or error:
            raise RuntimeError("incorrect split lookup result")
        fresh = run([proxy, "--matter-local", instance], capture_output=True, timeout=12)
        if fresh.returncode or fresh.stdout != f"RESOLVED fd22::43 {port}\n".encode() or fresh.stderr:
            raise RuntimeError("incorrect cold lookup after restart")


if __name__ == "__main__":
    for change in (True, False):
        exercise(Path(sys.argv[1]), change)
    print("PASS  LocalOnly restart during address resolution rejects stale port and permits address-only change")
