"""Passive tcpdump adapter for an explicitly selected, isolated Ethernet tap.

Use "with Tap(interface)(path) as flush". After sending a probe, call flush()
before reading path. Each call publishes a stable prefix up to the last complete
record already delivered to tcpdump's output. It cannot force kernel delivery.
Poll for expected packets with a deadline. Only a successful context exit
validates the final capture and drop counts. The entire isolated Ethernet
link is captured (including VLANs), limited to 64 MiB per phase. No privilege
elevation is used. Before tcpdump delivers a header the path can be empty.
"""
from contextlib import contextmanager
from io import BytesIO
import os
import re
import signal
import struct
import subprocess
import tempfile
import threading
import time

from mdns_pcap import _FORMATS, _frames


LIMIT = 64 * 1024 * 1024


class Recorder:
    def __init__(self, proc):
        self.proc = proc
        self.data = bytearray()
        self.lock = threading.Lock()
        self.error = None
        self.reader = threading.Thread(target=self.drain, daemon=True)

    def drain(self):
        try:
            while chunk := self.proc.stdout.read1(65536):
                with self.lock:
                    if len(self.data) + len(chunk) > LIMIT:
                        raise ValueError("tap capture exceeds size limit")
                    self.data.extend(chunk)
        except Exception as error:
            self.error = error
            self.proc.kill()

    def publish(self, output, final=False):
        if self.error:
            raise self.error
        with self.lock:
            end = len(self.data)
            header = self.data[:24]
            pending = self.data[max(24, output.tell()):end]
        if end < 24 and not final:
            return
        list(_frames(BytesIO(header)))
        endian = _FORMATS[bytes(header[:4])][0]
        if not output.tell():
            output.write(header)
        offset = 0
        while len(pending) - offset >= 16:
            size, original = struct.unpack_from(endian + "II", pending, offset + 8)
            if size != original or not 14 <= size <= 1 << 20:
                raise ValueError("invalid tap frame length")
            if len(pending) - offset < 16 + size:
                break
            offset += 16 + size
        output.write(memoryview(pending)[:offset])
        output.flush()
        if final and output.tell() != end:
            raise ValueError("incomplete tap record")


def statistics(log, count):
    lines = log.splitlines()
    captured = [line for line in lines if "captured" in line]
    drops = [line for line in lines if "dropped" in line]
    if (len(captured) != 1 or not re.fullmatch(fr"{count} packets? captured", captured[0])
            or "0 packets dropped by kernel" not in drops
            or any(not re.fullmatch("0 packets dropped by (kernel|interface)", line) for line in drops)):
        raise ValueError("missing or inconsistent capture statistics, or packet loss")


class Tap:
    def __init__(self, interface):
        if not re.fullmatch(r"[A-Za-z][a-zA-Z0-9_.-]{0,14}", interface) or interface in ("any", "all"):
            raise ValueError("select one Ethernet tap interface")
        self.interface = interface

    @contextmanager
    def __call__(self, path):
        args = ["tcpdump", "-i", self.interface, "-y", "EN10MB", "-n", "-U", "-s", "0", "-w", "-"]
        with open(path, "x+b", opener=lambda p, f: os.open(p, f, 0o600)) as output, \
                tempfile.TemporaryFile() as errors:
            def log():
                return os.pread(errors.fileno(), 65536, 0).decode("ascii", "replace")

            with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=errors, stdin=subprocess.DEVNULL,
                                  env=dict(os.environ, LC_ALL="C")) as proc:
                rec = Recorder(proc)

                def flush():
                    if proc.poll() is not None:
                        raise RuntimeError("tcpdump exited unexpectedly")
                    rec.publish(output)

                try:
                    rec.reader.start()
                    deadline = time.monotonic() + 5
                    while f"listening on {self.interface}," not in log():
                        if proc.poll() is not None:
                            raise RuntimeError("tcpdump startup failed")
                        if time.monotonic() >= deadline:
                            raise TimeoutError("tcpdump did not report readiness")
                        time.sleep(.05)
                    flush()
                    yield flush
                    if proc.poll() is not None:
                        raise RuntimeError("tcpdump stopped early")
                    proc.send_signal(signal.SIGINT)
                    if proc.wait(timeout=5) != 0:
                        raise RuntimeError("tcpdump failed")
                    rec.reader.join(timeout=2)
                    if rec.reader.is_alive():
                        raise TimeoutError("tap reader did not finish")
                    rec.publish(output, final=True)
                    output.seek(0)
                    statistics(log(), sum(1 for _ in _frames(output)))
                finally:
                    if proc.poll() is None:
                        proc.kill()
                    if rec.reader.is_alive():
                        rec.reader.join(timeout=2)
