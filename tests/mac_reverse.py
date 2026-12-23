"""Run only on macOS. Both DNS-SD clients use the LocalOnly scope."""
from pathlib import Path
import secrets
import signal
from subprocess import PIPE, Popen, run
import sys


def check_matter(build):
    fabric = secrets.token_hex(8).upper()
    instance = fabric + "-0000000000000001"
    host = secrets.token_hex(6).upper()
    proxy = build / "openbr-reverse-discovery"

    def lookup(label, expected=False):
        result = run([proxy, "--matter-local", label], capture_output=True, timeout=12)
        if expected:
            if result.returncode or result.stdout != b"RESOLVED fd11::42 5550\n" or result.stderr:
                raise RuntimeError("incorrect LocalOnly controller resolution")
        elif result.returncode <= 0 or result.stdout or label.encode() in result.stderr:
            raise RuntimeError("unexpected LocalOnly controller lookup result")

    with Popen([build / "matter-publisher", "--local-only"], stdin=PIPE, stdout=PIPE) as publisher:
        publisher.stdin.write(f"{instance} {host} fd11::42 5550\n".encode())
        publisher.stdin.flush()
        if publisher.stdout.readline() != b"READY\n":
            raise RuntimeError("missing LocalOnly controller")
        lookup(instance, True)
        lookup(fabric + "-0000000000000002")
        lookup(instance, True)
        publisher.communicate(b"quit\n", timeout=5)
        if publisher.returncode:
            raise RuntimeError("failed to withdraw LocalOnly controller")
    lookup(instance)
    print("PASS  simulated Thread client resolves the LocalOnly controller and rejects wrong and withdrawn instances")


def check(build):
    token = secrets.token_hex(4)
    binary = build / "lan-publisher"
    for bad_token, address in (("BAD", "fd11::42"), (token, "fd11::42%en9"),
                               (token, "fd11::"), (token, "fe80::1")):
        result = run([binary, "--local-only", bad_token, address], input=b"", capture_output=True, timeout=5)
        if result.returncode != 2 or result.stdout:
            raise RuntimeError("publisher accepted invalid input")
    with Popen([binary, "--local-only", token, "fd11::42"],
               stdin=PIPE, stdout=PIPE, text=True) as publisher:
        if publisher.stdout.readline() != "READY desk\n":
            raise RuntimeError("local registration failed")
        conflict = run([binary, "--local-only", token, "fd11::43"],
                       input=b"", capture_output=True, timeout=5)
        if conflict.returncode != 1 or conflict.stdout or b"-65548" not in conflict.stderr:
            raise RuntimeError("conflicting host registration did not fail closed")
        with Popen([build / "openbr-reverse-discovery", "--mac-local", token],
                   stdin=PIPE, stdout=PIPE, text=True) as proxy:
            for marker, command, ready in (("desk", "update", "UPDATED desk"),
                                           ("updated", "rename", "READY lamp"),
                                           ("lamp", "remove", "REMOVED"),
                                           ("removed", "quit", None)):
                for line in proxy.stdout:
                    if line.startswith("BENCH "):
                        break
                else:
                    raise RuntimeError("missing proxy result for " + marker)
                if line.strip() != "BENCH " + marker:
                    raise RuntimeError("unexpected proxy result")
                publisher.stdin.write(command + "\n")
                publisher.stdin.flush()
                if ready and publisher.stdout.readline().strip() != ready:
                    raise RuntimeError("publisher transition failed")
                if command == "update":
                    proxy.stdin.write("U")
                    proxy.stdin.flush()
            if proxy.communicate(timeout=5)[0].count("BENCH ") or proxy.returncode:
                raise RuntimeError("proxy shutdown failed")
        if publisher.wait(timeout=5):
            raise RuntimeError("publisher shutdown failed")
    print("PASS  macOS LocalOnly records crossed the simulated Thread proxy through TXT update, rename and withdrawal")


if __name__ == "__main__":
    signal.alarm(45)
    check(Path(sys.argv[1]))
    signal.alarm(45)
    check_matter(Path(sys.argv[1]))
