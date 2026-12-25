"""Check a synthetic Matter controller advertisement via macOS LocalOnly DNS-SD."""
from contextlib import ExitStack
import ctypes as c
from ipaddress import IPv6Address
import os
import json
import re
from pathlib import Path
import secrets
import signal
from select import select
import struct
from subprocess import PIPE, Popen, run
import sys
from tempfile import TemporaryDirectory
from time import monotonic

LOCAL_ONLY = 0xffffffff
ADD = 0x2
PTR, TXT, AAAA, SRV = 12, 16, 28, 33
Ref = c.c_void_p
QueryReply = c.CFUNCTYPE(None, Ref, c.c_uint32, c.c_uint32, c.c_int32, c.c_char_p,
                         c.c_uint16, c.c_uint16, c.c_uint16, c.c_void_p, c.c_uint32, c.c_void_p)
dns = c.CDLL("/usr/lib/libSystem.B.dylib")
dns.DNSServiceQueryRecord.argtypes = [c.POINTER(Ref), c.c_uint32, c.c_uint32, c.c_char_p,
                                      c.c_uint16, c.c_uint16, QueryReply, c.c_void_p]
dns.DNSServiceRefSockFD.argtypes = [Ref]
dns.DNSServiceProcessResult.argtypes = [Ref]
dns.DNSServiceRefDeallocate.argtypes = [Ref]
dns.DNSServiceRefDeallocate.restype = None


def wire(name):
    return b"".join(bytes([len(label)]) + label for label in name.split(b"."))


def refused(binary, line, code):
    result = run([binary, "--local-only"], input=line.encode(), capture_output=True, timeout=6)
    if result.returncode != code or result.stdout or result.stderr:
        raise RuntimeError("expected silent publisher rejection")


def check_wired():
    with TemporaryDirectory() as temp:
        binary = Path(temp) / "scope"
        run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", Path(__file__).with_name("mac_matter_scope.c"),
             "-framework", "SystemConfiguration", "-framework", "CoreFoundation", "-o", binary], check=True)

        def probe(line="02112233445A fd11::2\n", fault="", name="test0", code=2):
            result = run([binary, "--check-wired", name], input=line.encode(), capture_output=True,
                         env={"SCOPE_FAULT": fault}, timeout=5)
            if result.returncode != code or result.stdout or result.stderr:
                raise RuntimeError("unexpected wired preflight result")

        probe(code=0)
        probe(name="test1")
        for line in ("02112233445B fd11::2", "02112233445A fd11::3", "02112233445A fd11::2%test0",
                     "02112233445A fd11::2 5550", "02112233445A", "02:11:22:33:44:5A fd11::2"):
            probe(line + "\n")
        for fault in ("down", "shared", "changed", "unplug", "unknown", "media", "tentative", "duplicate", "flags"):
            probe(fault=fault)


def early_eof(binary, line):
    # Close the writer before spawning so EOF cannot race registration.
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb") as source:
        with os.fdopen(writer, "wb") as sink:
            sink.write(line.encode())
        result = run([binary, "--local-only"], stdin=source, capture_output=True, timeout=3)
        if result.returncode != 1 or result.stdout or result.stderr:
            raise RuntimeError("abandoned publisher announced readiness")


def conflict(binary, line):
    with Popen([binary, "--local-only"], stdin=PIPE, stdout=PIPE, stderr=PIPE) as child:
        try:
            child.stdin.write(line.encode())
            child.stdin.flush()
            # EOF itself now cancels registration. Keep stdin open until exit.
            if child.wait(timeout=6) != 1 or child.stdout.read() or child.stderr.read():
                raise RuntimeError("expected silent address conflict")
        finally:
            if child.poll() is None:
                child.kill()


def check(binary, shutdown):
    fabric = secrets.token_hex(8).upper()
    instance = fabric + "-" + secrets.token_hex(8).upper()
    host = secrets.token_hex(6).upper()
    address = IPv6Address("fd5a:33b4:1701:1::2")
    port = 5550 if shutdown == "quit" else 49153
    service = b"_matter._tcp.local."
    target = host.encode() + b".local."
    full = instance.encode() + b"." + service

    def expected_records(address, port):
        return {
            "service": (service, PTR, wire(full)),
            "subtype": (b"_I" + fabric.encode() + b"._sub." + service, PTR, wire(full)),
            "endpoint": (full, SRV, struct.pack("!HHH", 0, 0, port) + wire(target)),
            "address": (target, AAAA, address.packed),
            "text": (full, TXT, b"\0"),
        }

    records = expected_records(address, port)
    if shutdown == "quit":
        line = f"{instance} {host} {address} {port}\n"
        early_eof(binary, line)
        for invalid in ("1023", "5353", "5540", "65536", "05550", "5550 extra"):
            refused(binary, line.replace(f" {port}\n", f" {invalid}\n"), 2)
        for invalid in ("fd11::", "fe80::1", "fd11::42%en0", "::1"):
            refused(binary, line.replace(str(address), invalid), 2)
        for invalid in (line[1:], line[:-1], line.replace(host, "abc"), line.replace("-", ".")):
            refused(binary, invalid, 2)
    active = set()
    readers = {}
    events = []

    @QueryReply
    def reply(ref, flags, index, error, name, kind, rrclass, length, data, ttl, context):
        # ctypes swallows callback exceptions. Validate in the calling Python frame.
        if error:
            events.append(error)
        else:
            events.append((flags, index, name, kind, rrclass, c.string_at(data, length), ttl))

    def wait(adding):
        deadline = monotonic() + 8
        while active != (set(records) if adding else set()):
            ready = select(list(readers), [], [], max(0, deadline - monotonic()))[0]
            if not ready or monotonic() > deadline:
                missing = set(records) - active if adding else active
                raise RuntimeError(("missing " if adding else "still advertised ") + str(sorted(missing)))
            for fd in ready:
                ref, label = readers[fd]
                if dns.DNSServiceProcessResult(ref):
                    raise RuntimeError("DNS-SD reader failed")
                expected_name, expected_kind, expected = records[label]
                for event in events:
                    if isinstance(event, int):
                        raise RuntimeError(f"DNS-SD error {event}")
                    flags, index, name, kind, rrclass, data, ttl = event
                    if (index != LOCAL_ONLY or name.lower() != expected_name.lower()
                            or kind != expected_kind or rrclass != 1):
                        raise RuntimeError("unexpected DNS-SD answer for " + label)
                    if kind == PTR and data.lower() != expected.lower():
                        continue  # Another local controller may share the service type.
                    offset = {PTR: 0, SRV: 6, AAAA: 16, TXT: 1}[kind]
                    if data[:offset] != expected[:offset] or data[offset:].lower() != expected[offset:].lower():
                        raise RuntimeError("incorrect DNS-SD data for " + label)
                    if flags & ADD:
                        if not ttl or not adding:
                            raise RuntimeError("unexpected advertisement for " + label)
                        active.add(label)
                    else:
                        if adding or label not in active:
                            raise RuntimeError("unexpected withdrawal for " + label)
                        active.remove(label)
                events.clear()

    def cycle(stop):
        with Popen([binary, "--local-only"], stdin=PIPE, stdout=PIPE) as publisher:
            try:
                publisher.stdin.write(f"{instance} {host} {address} {port}\n".encode())
                publisher.stdin.flush()
                if not select([publisher.stdout], [], [], 8)[0] or os.read(publisher.stdout.fileno(), 64) != b"READY\n":
                    raise RuntimeError("missing publisher readiness")
                wait(True)
                if resolve(instance) != dict(type="udp", ip=str(address), port=port):
                    raise RuntimeError("fresh lookup disagrees with LocalOnly observers")
                if stop == "quit":
                    # A conflicting AAAA must fail before another service appears.
                    conflict(binary, f"{instance} {host} fd11::3 {port}\n")
                    publisher.stdin.write(b"quit\n")
                    publisher.stdin.flush()
                elif stop == "kill":
                    publisher.kill()
                else:
                    publisher.stdin.close()
                if publisher.wait(timeout=5) != (-signal.SIGKILL if stop == "kill" else 0):
                    raise RuntimeError("publisher shutdown failed")
                wait(False)
            finally:
                if publisher.poll() is None:
                    publisher.kill()

    with ExitStack() as stack:
        for label, (name, kind, _) in records.items():
            ref = Ref()
            if dns.DNSServiceQueryRecord(c.byref(ref), 0, LOCAL_ONLY, name, kind, 1, reply, None):
                raise RuntimeError("LocalOnly query failed for " + label)
            stack.callback(dns.DNSServiceRefDeallocate, ref)
            readers[dns.DNSServiceRefSockFD(ref)] = (ref, label)
        cycle(shutdown)
        if shutdown == "kill":
            # Keep every observer open across the loss and reuse the service and host names.
            address, port = IPv6Address("fd5a:33b4:1701:2::3"), 5551
            records = expected_records(address, port)
            cycle("EOF")


def resolve(instance):
    """Resolve the simulated controller from its operational name alone."""
    if not re.fullmatch(r"[0-9A-F]{16}-[0-9A-F]{16}", instance):
        raise ValueError("bad test instance")
    deadline = monotonic() + 6

    def lookup(name, kind):
        answers = []

        @QueryReply
        def reply(ref, flags, index, error, owner, rrtype, rrclass, length, data, ttl, context):
            if (error or index != LOCAL_ONLY or not flags & ADD or not ttl or rrtype != kind
                    or rrclass != 1 or not owner or owner.lower() != name.lower()):
                answers.append(None)
            else:
                answers.append(c.string_at(data, length))

        ref = Ref()
        if dns.DNSServiceQueryRecord(c.byref(ref), 0, LOCAL_ONLY, name, kind, 1, reply, None):
            raise RuntimeError("LocalOnly lookup failed")
        try:
            fd = dns.DNSServiceRefSockFD(ref)
            if not select([fd], [], [], max(0, deadline - monotonic()))[0] or dns.DNSServiceProcessResult(ref):
                raise RuntimeError("LocalOnly lookup timed out")
            if len(answers) != 1 or not answers[0]:
                raise RuntimeError("unexpected LocalOnly answers")
            return answers[0]
        finally:
            dns.DNSServiceRefDeallocate(ref)

    service = instance.encode() + b"._matter._tcp.local."
    srv = lookup(service, SRV)
    if srv[:4] != bytes(4) or not re.fullmatch(rb"\x0c[0-9a-fA-F]{12}\x05local\x00", srv[6:]):
        raise ValueError("unexpected controller target")
    ip = IPv6Address(lookup(srv[7:19] + b".local.", AAAA))
    if lookup(service, SRV) != srv:
        raise ValueError("controller target changed during address lookup")
    return dict(type="udp", ip=str(ip), port=int.from_bytes(srv[4:6], "big"))


if __name__ == "__main__":
    if sys.argv[1:] == ["--resolve"]:
        print(json.dumps(resolve(sys.stdin.readline().strip())))
        sys.exit(0)
    check_wired()
    for mode in ("quit", "EOF", "kill"):
        check(Path(sys.argv[1]).resolve(), mode)
    print("PASS  Synthetic wired preflight, startup EOF, Matter LocalOnly PTR, fabric subtype, SRV, TXT, AAAA and withdrawal on quit and EOF")
    print("PASS  LocalOnly observers and fresh lookups followed the same Matter identity to a new address and port after publisher loss")
