"""Exercise live discovery orchestration using a synthetic tap and four console fixtures."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
from hashlib import sha256
import os
from pathlib import Path
import runpy
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
data = runpy.run_path(str(Path(__file__).with_name("split_trial.py")))
import split_run
from split_browser import Browser
from split_browser_worker import serve
from split_console import Consoles, PROMPT, REMOVE
import split_trial
reg = data["fixture"]("split_registration")
pub = reg.pub
left, right = data["routers"]
packet = data["wire"].publication


def save_preflight(path, digests):
    saved = {}
    for board, digest in digests.items():
        status = pub.sample(board).split("lab status\n")[1].split("lab enabled=")[0]
        status = status.replace(pub.DIGESTS[board], digest)
        text = ("open-br> lab status\n" + status + "open-br> lab boot\nNext boot: idle\n"
                "open-br> ot txpower\n-4 dBm\nDone\n")
        if board == "p4":
            text += ("open-br> lab usb\nusb ready=1 fault=0 halted=0 disconnects=0 errors=0 "
                     "overflows=0 tx_failures=0 attempts=0 reopens=0 restore_requests=0\n")
        saved[board] = text
        (path / (board + ".log")).write_text(text)
    return saved


class Bench:
    def __init__(self, fault=None):
        self.fault = fault
        self.replies, self.adds = reg.fixture()
        self.console = data["Console"]()
        self.console.phase = "local"
        self.active = set()
        self.now = 100 * 10**9
        self.mono_offset = -50 * 10**9
        self.removed = False
        self.removals = 0
        self.rebooted = False
        self.withdrawing = False
        self.queries = []
        self.query_ns = []
        self.checks = 0
        self.preflight_flushes = 0

    def time_ns(self):
        self.now += 1
        return self.now

    def monotonic_ns(self):
        return self.now + self.mono_offset

    def sleep(self, seconds):
        self.now += round(seconds * 10**9)

    def owner(self):
        self.checks += 1
        return self.fault != "lost" or self.checks < 3

    @property
    def sec(self):
        return self.now // 10**9

    def exchange(self, board, cmd):
        if cmd.startswith("lab srp mdns "):
            if cmd.endswith(" on"):
                self.active.add(board)
                self.console.phase = "both" if self.console.phase in ("local", "both") else "restored"
            else:
                self.active.discard(board)
                self.console.phase = "disabled" if self.console.phase in ("both", "disabled") else "exit"
            return ""
        if cmd == "lab srp status":
            if self.fault == "drift" and len(self.queries) >= 6:
                self.console.ok[0] += 1
            if self.console.phase == "exit":
                self.console.phase = "disabled"
                result = self.console.exchange(board, cmd).replace("opened=1", "opened=2")
                self.console.phase = "exit"
                if self.removed and board == "p4":
                    result = result.replace("hosts=1 services=1", "hosts=0 services=0")
                return result
            result = self.console.exchange(board, cmd)
            if self.withdrawing and not self.removed and len(self.queries) >= 7:
                old = 20 + split_trial.GATEWAYS.index(board)
                for field in ("tx_multicast", "tx", "rx"):
                    if self.fault == "stalled-withdrawal" and field == "tx" and board == "p4":
                        continue
                    result = result.replace(f" {field}={old} ", f" {field}={old+5} ")
            if self.fault == "rollback" and self.removed and self.withdrawing and board == "mp10":
                result = result.replace(" tx=30 ", " tx=24 ")
            return result
        if cmd == "ot srp client host remove 1":
            assert board == "waveshare" and not self.removed
            self.removed = True
            self.removals += 1
            self.console.phase = "withdrawn"
            if self.fault == "late-refresh":
                self.out.write(packet(right, (3,), second=self.sec, ttl=181))
            if self.fault != "silent":
                self.out.write(packet(right, (0,), ttl=0, second=self.sec))
            return "Done"
        if board == "waveshare" and self.removed:
            if cmd == "ot srp client host":
                if self.fault in ("lost-ack", "new-peer"):
                    address = "fd10::5" if self.fault == "new-peer" else "fd10::2"
                    return f'name:"right", state:Removing, addrs:[{address}]\nDone'
                return "name:(null), state:Removed, addrs:[]\nDone"
            if cmd == "ot srp client service":
                return "Done"
        if cmd.startswith("ot dns "):
            return self.console.exchange(board, cmd)
        reply = self.replies[board, cmd]
        if cmd == "lab status" and (
            (board == "waveshare" and self.withdrawing and self.fault == "prewithdraw" and len(self.queries) == 5)
            or (board == "waveshare" and self.withdrawing and self.fault == "before-remove" and len(self.queries) == 7)
            or (board == "mp10" and self.fault == "after-remove" and self.removed)
        ):
            assert self.active == {"mp10", "p4"}
            self.rebooted = True
            reply = reply.replace(pub.boot_line(board), "uart_boot_id=0123456789abcdef")
        if self.fault == "partition" and self.console.phase == "restored":
            reply = reply.replace("partition=42", "partition=43")
        return reply

    @contextmanager
    def capture(self, path):
        self.sleep(1)
        with path.open("xb") as self.out:
            self.out.write(data["header"]())
            self.withdrawing = path.stem == "withdrawal"
            try:
                def flush():
                    if self.withdrawing and not self.removed:
                        self.preflight_flushes += 1
                        if self.fault == "buffered" and self.preflight_flushes == 1:
                            return
                    self.out.flush()
                yield flush
            finally:
                self.withdrawing = False
        self.sleep(1)
        if self.fault == "drops" and path.stem == "restored":
            raise ValueError("dropped frames")

    def browse(self, query=None):
        self.queries.append(self.sec)
        self.query_ns.append(self.now)
        phase = "withdrawal" if self.withdrawing else self.console.phase
        # Backdate only tap packets. Keep synchronized wall and monotonic clocks.
        stamp = self.sec - (10 if self.fault == f"stale-{phase}" and not self.removed else 0)
        if not ((self.fault == "blind" and len(self.queries) >= 6)
                or (self.fault == "initial-blind" and len(self.queries) == 1)):
            self.out.write(data["probe"](stamp, query=data["QUERY"] if query is None else query))
        if self.active:
            self.out.write(packet(left, second=stamp+1))
            if not self.removed:
                if self.console.phase == "restored" and len(self.queries) >= 6:
                    # The host lifetime differs from the service lifetime.
                    # Send only one AAAA at this capture timestamp.
                    self.out.write(packet(right, (0, 1, 2), second=stamp+1))
                    ttl = {"long": 7200, "over": 181, "limit": 180}.get(self.fault, 115)
                    self.out.write(packet(right, (3,), second=stamp+1, ttl=ttl))
                else:
                    self.out.write(packet(right, second=stamp+1))

    def execute(self, build=None, *, report_sha256=None, preflight=None):
        with ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            stack.enter_context(patch.object(split_trial.time, "time_ns", self.time_ns))
            if build is None:
                stack.enter_context(patch.object(pub.trial, "verify_fleet", return_value=pub.DIGESTS))
                stack.enter_context(patch.object(pub.trial, "boot_capable", return_value=True))
                stack.enter_context(patch.object(pub.trial, "read_flags", side_effect=reg.flags))
            else:
                digests = {}
                for board, old in pub.DIGESTS.items():
                    folder = pub.trial.build_directory(board, btmf=True)
                    digest = sha256((build / folder / "open_br_ping.elf").read_bytes()).hexdigest()
                    key = board, "lab status"
                    self.replies[key] = self.replies[key].replace(old, digest)
                    if pub.trial.boot_capable(build, board, True):
                        digests[board] = digest
                    else:
                        self.replies[key] = self.replies[key].replace(pub.boot_line(board) + "\n", "")
                # Older fleets without all four boot IDs cannot prove continuity.
                if preflight is None and digests.keys() == pub.DIGESTS.keys():
                    preflight = root / "preflight"
                    preflight.mkdir()
                    save_preflight(preflight, digests)
            result = split_run.run(root / "session", pub.SERVERS, pub.PEERS, build or root,
                                   data["links"], data["browser"], exchange=self.exchange,
                                   adds=self.adds, capture=self.capture, browse=self.browse,
                                   owns_lamp=self.owner, clock=self, report_sha256=report_sha256,
                                   preflight=preflight)
            assert result["prewithdraw_checked"] == sorted(pub.DIGESTS)
            if preflight is not None:
                assert result["preflight_checked"] == sorted(pub.DIGESTS)
            if report_sha256 is not None:
                assert result["candidate"]["report_sha256"] == report_sha256
            return result


class Port:
    is_open = True
    timeout = 0
    write_timeout = .5

    def __init__(self, board, exchange):
        self.board = board
        self.exchange = exchange
        self.rx = b""
        self.writes = 0

    @property
    def in_waiting(self):
        return len(self.rx)

    def write(self, line):
        self.writes += 1
        command = line[:-1].decode()
        answer = self.exchange(self.board, command)
        if answer is not None:
            body = answer.replace("\n", "\r\r\n").encode()
            self.rx = line + b"\n" + body + b"\r\n" + PROMPT
        return len(line)

    def read(self, count):
        size = min(count, 17)
        chunk, self.rx = self.rx[:size], self.rx[size:]
        return chunk


def pipe():
    rx, tx = os.pipe()
    return os.fdopen(rx, "rb", buffering=0), os.fdopen(tx, "wb", buffering=0)


@contextmanager
def browser_link(lab):
    # Use the real worker and its mDNS serialization. Only the final
    # socket operations are simulated. Feed the emitted bytes to the tap.
    observe = lab.browse
    source = data["browser"]
    with ThreadPoolExecutor(1) as pool, patch("socket.if_nametoindex", return_value=7), \
            patch("socket.socket") as create:
        endpoint = create.return_value.__enter__.return_value

        def send(packet, destination):
            assert destination == ("ff02::fb", 5353, 0, 7)
            assert endpoint.bind.call_args.args == ((source, 5353, 0, 7),)
            endpoint.setsockopt.assert_any_call(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 255)
            endpoint.setsockopt.assert_any_call(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, 7)
            observe(packet)
            return len(packet)

        endpoint.sendto.side_effect = send
        commands, outgoing = pipe()
        incoming, replies = pipe()
        with commands, replies, outgoing, incoming:
            task = pool.submit(serve, "test0", source, commands, replies)
            try:
                yield Browser(incoming, outgoing, source)
                task.result(timeout=2)
                assert endpoint.sendto.call_count == 9
            finally:
                outgoing.close()


WITHDRAWAL_FAULTS = {
    "stale-withdrawal": "LAN capture outside phase",
    "lost-prompt": "console reply timed out",
    "lost-ack": "SRP removal did not complete",
}


def framed_rotation(build=None, *, report_sha256=None, fault=None):
    lab = Bench(fault)
    exchange = lab.exchange

    def respond(board, command):
        reply = exchange(board, command)
        if fault == "lost-prompt" and command == REMOVE:
            return None  # The client executed the one-shot write, but no reply arrived.
        return reply or "mdns_required=0"

    ports = {b: Port(b, respond) for b in split_trial.GATEWAYS + split_trial.OBSERVERS}
    with tempfile.TemporaryDirectory() as root:
        path = Path(root) / "raw"
        framed = Consoles(ports, pub.SERVERS, path, owns_lamp=lab.owner, clock=lab)
        try:
            with browser_link(lab) as remote, patch.object(lab, "browse", remote), patch.object(lab, "exchange", framed):
                result = lab.execute(build, report_sha256=report_sha256)
        except ValueError as exc:
            if fault not in WITHDRAWAL_FAULTS or WITHDRAWAL_FAULTS[fault] not in str(exc):
                raise
            assert len(lab.queries) == 7 and not lab.active
            assert lab.removals == int(fault != "stale-withdrawal")
            assert framed.removal_sent == bool(lab.removals)
            assert framed.pending == ({"waveshare"} if fault == "lost-prompt" else set())
            return None
        assert fault is None, f"accepted split discovery fault {fault}"
        for board, port in ports.items():
            assert (path / (board + ".log")).read_bytes().count(PROMPT) == port.writes
    assert lab.removals == 1 and not lab.active
    return result


class Driver(unittest.TestCase):
    def test_browser_pipe_rotation(self):
        for stale in (False, True):
            lab = Bench()
            browse = lab.browse
            source = data["browser"]

            def worker():
                with commands, replies:
                    replies.write(f"READY {source}\n".encode())
                    for i in range(1, 10):
                        self.assertEqual(commands.readline(), f"BROWSE {i}\n".encode())
                        if i == 7:
                            self.assertTrue(lab.withdrawing)
                            self.assertEqual(lab.active, {"mp10", "p4"})
                            self.assertFalse(lab.removed)
                        browse()
                        if stale and i == 7:
                            # The query is on the tap, but this acknowledges the previous one.
                            replies.write(b"SENT 6\n")
                            break
                        replies.write(f"SENT {i}\n".encode())
                    self.assertEqual(commands.read(), b"")

            with self.subTest(stale=stale), ThreadPoolExecutor(max_workers=1) as pool:
                commands, outgoing = pipe()
                incoming, replies = pipe()
                with incoming, outgoing:
                    task = pool.submit(worker)
                    with patch.object(lab, "browse", Browser(incoming, outgoing, source)):
                        if stale:
                            with self.assertRaisesRegex(ValueError, "unexpected browser acknowledgement"):
                                lab.execute()
                        else:
                            self.assertEqual(sum(lab.execute()["queries"].values()), 48)
                task.result(timeout=5)
                self.assertEqual((len(lab.queries), lab.removals), (7, 0) if stale else (9, 1))
                self.assertFalse(lab.active)

    def test_framed_rotation(self):
        self.assertEqual(sum(framed_rotation()["queries"].values()), 48)
        for fault in WITHDRAWAL_FAULTS:
            with self.subTest(fault=fault):
                framed_rotation(fault=fault)

    def test_framed_error_allows_cleanup(self):
        for error in ("Command returned non-zero error code: 0x1", "Internal error: ESP_FAIL"):
            lab = Bench()
            exchange = lab.exchange
            faults = []

            def respond(board, command):
                if board == "mp10" and command == "lab srp status" and lab.active and not faults:
                    faults.append(error)
                    return error
                return exchange(board, command) or "mdns_required=0"

            ports = {b: Port(b, respond) for b in split_trial.GATEWAYS + split_trial.OBSERVERS}
            with tempfile.TemporaryDirectory() as root:
                framed = Consoles(ports, pub.SERVERS, Path(root) / "raw", owns_lamp=lab.owner, clock=lab)
                with patch.object(lab, "exchange", framed), self.assertRaisesRegex(ValueError, "lab command failed"):
                    lab.execute()
            self.assertEqual(faults, [error])
            self.assertFalse(lab.active or lab.removals)

    def test_gateway_timeout_preserves_other_console_for_cleanup(self):
        for lost, live in (("mp10", "p4"), ("p4", "mp10")):
            lab = Bench()
            exchange = lab.exchange
            commands = []

            def respond(board, command):
                if len(lab.queries) == 7:
                    commands.append((board, command))
                    if board == lost and command == "lab srp status":
                        return None  # No prompt, so this console cannot safely be reused.
                return exchange(board, command) or "mdns_required=0"

            ports = {b: Port(b, respond) for b in split_trial.GATEWAYS + split_trial.OBSERVERS}
            with self.subTest(lost=lost), tempfile.TemporaryDirectory() as root:
                framed = Consoles(ports, pub.SERVERS, Path(root) / "raw", owns_lamp=lab.owner, clock=lab)
                with patch.object(lab, "exchange", framed), self.assertRaisesRegex(ValueError, "unsynchronized"):
                    lab.execute()
                self.assertEqual((len(lab.queries), lab.removals), (7, 0))
                self.assertEqual(framed.pending, {lost})
                self.assertEqual(lab.active, {lost})
                self.assertEqual([cmd for b, cmd in commands if b == lost], ["lab srp status"])
                self.assertEqual([cmd for b, cmd in commands if b == live][-2:],
                                 ["lab srp mdns off", "lab srp status"])

    def test_wrong_echo_blocks_further_writes(self):
        lab = Bench()
        ports = {b: Port(b, lambda *_: "Done") for b in split_trial.GATEWAYS + split_trial.OBSERVERS}
        with tempfile.TemporaryDirectory() as root:
            framed = Consoles(ports, pub.SERVERS, Path(root) / "raw", owns_lamp=lab.owner, clock=lab)
            port = ports["waveshare"]
            framed("waveshare", REMOVE)
            with self.assertRaisesRegex(ValueError, "repeated"):
                framed("waveshare", REMOVE)
            self.assertEqual(port.writes, 1)
            port = ports["mp10"]
            write = port.write
            port.write = lambda line: write(b"x" + line[1:])
            with self.assertRaisesRegex(ValueError, "echo"):
                framed("mp10", "lab status")
            with self.assertRaisesRegex(ValueError, "unsynchronized"):
                framed("mp10", "lab status")
            self.assertEqual(port.writes, 1)

    def test_console_guards(self):
        lab = Bench()
        ports = {b: Port(b, lambda *_: None) for b in split_trial.GATEWAYS + split_trial.OBSERVERS}
        with tempfile.TemporaryDirectory() as root:
            framed = Consoles(ports, pub.SERVERS, Path(root) / "raw", owns_lamp=lambda: False, clock=lab)
            for board, cmd in (("p4", REMOVE), ("waveshare", REMOVE), ("s3", "lab srp mdns on"),
                               ("p4", "lab status\rot state")):
                with self.assertRaises(ValueError):
                    framed(board, cmd)
            ports["p4"].rx = PROMPT
            with self.assertRaisesRegex(ValueError, "unread"):
                framed("p4", "lab status")
            self.assertEqual(sum(p.writes for p in ports.values()), 0)
            framed.owns_lamp = lambda: True
            with self.assertRaisesRegex(ValueError, "timed out"):
                framed("waveshare", REMOVE)
            with self.assertRaisesRegex(ValueError, "unsynchronized"):
                framed("waveshare", REMOVE)
            self.assertEqual(ports["waveshare"].writes, 1)
            ports["mp10"].exchange = lambda *_: "partial"
            with self.assertRaisesRegex(ValueError, "completion"):
                framed("mp10", "ot ipaddr mleid")

    def test_changed_candidate_blocks_withdrawal(self):
        for stage in range(4):
            lab = Bench()
            responses = [{}] * stage + [ValueError("fleet qualification digest mismatch")]
            with self.subTest(stage=stage), patch.object(split_trial, "qualified_candidate", side_effect=responses):
                with self.assertRaisesRegex(ValueError, "digest mismatch"):
                    lab.execute(report_sha256="0" * 64)
                self.assertEqual(lab.removals, int(stage >= 2))
                self.assertFalse(lab.active)
                if stage == 0:
                    self.assertEqual(lab.checks, 0)
                elif stage == 1:
                    self.assertEqual(len(lab.queries), 7)

    def test_replay_requires_both_registration_snapshots(self):
        verify = split_trial.verify

        def replay(directory, *args, **kwargs):
            current = directory / "prewithdraw"
            target = current / "waveshare.log"
            if fault == "missing":
                current.rename(directory / "incomplete")
            elif fault in ("partial", "alias"):
                target.unlink()
                if fault == "alias":
                    os.link(directory / "registration" / target.name, target)
            else:
                for path in current.glob("*.log"):
                    text = path.read_text()
                    if fault == "partition":
                        text = text.replace("partition=42", "partition=43")
                    elif fault == "boot" and path == target:
                        text = text.replace(pub.boot_line("waveshare"), "uart_boot_id=0123456789abcdef")
                    elif fault == "port":
                        # Change both ends so this snapshot still agrees internally.
                        text = text.replace("53532", "53533")
                    path.write_text(text)
            return verify(directory, *args, **kwargs)

        for fault, reason in (("missing", "missing prewithdraw"), ("partial", "missing or reused"),
                              ("alias", "missing or reused"), ("partition", "topology changed"),
                              ("boot", "topology changed"), ("port", "SRP endpoints changed")):
            with self.subTest(fault=fault), patch.object(split_trial, "verify", replay):
                with self.assertRaisesRegex(ValueError, reason):
                    Bench().execute()

    def test_replay_rechecks_preflight(self):
        verify = split_trial.verify

        def replay(directory, *args, **kwargs):
            for log in kwargs["preflight"].glob("*.log"):
                log.write_text(log.read_text().replace("partition=42", "partition=43"))
            return verify(directory, *args, **kwargs)

        with tempfile.TemporaryDirectory() as folder, patch.object(split_trial, "verify", replay), \
                patch.object(split_trial.btmf_fleet, "read_flags", side_effect=reg.flags), \
                patch("handoff_peers.boot_capable", return_value=True):
            save_preflight(Path(folder), pub.DIGESTS)
            with self.assertRaisesRegex(ValueError, "identity changed since preflight"):
                Bench().execute(preflight=Path(folder))

    def test_preflight_continuity(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(split_trial.btmf_fleet, "read_flags", side_effect=reg.flags), \
                patch("handoff_peers.boot_capable", return_value=True):
            path = Path(folder)
            saved = save_preflight(path, pub.DIGESTS)
            result = Bench().execute(preflight=path)
            self.assertEqual(result["preflight_checked"], sorted(pub.DIGESTS))
            # Whole-fleet partition/channel changes still pass attachment in isolation.
            for boards, old, new in (
                    (pub.DIGESTS, "partition=42", "partition=43"),
                    (pub.DIGESTS, "channel=20", "channel=21"),
                    (["mp10"], "rloc16=0400", "rloc16=1800"),
                    (["p4"], pub.boot_line("p4"), "p4_boot_id=0123456789abcdef"),
                    (["waveshare"], pub.boot_line("waveshare"), "uart_boot_id=0123456789abcdef"),
                    (["s3"], pub.DIGESTS["s3"], "f" * 64),
                    (["p4"], "usb ready=1", "usb ready=0")):
                with self.subTest(old=old):
                    for board, text in saved.items():
                        (path / (board + ".log")).write_text(text.replace(old, new) if board in boards else text)
                    lab = Bench()
                    with self.assertRaises(ValueError):
                        lab.execute(preflight=path)
                    self.assertEqual(lab.console.phase, "local")
                    self.assertFalse(lab.queries or lab.removals or lab.active)

    def test_reboot_during_capture_startup_before_first_toggle(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(split_trial.btmf_fleet, "read_flags", side_effect=reg.flags), \
                patch("handoff_peers.boot_capable", return_value=True):
            save_preflight(Path(folder), pub.DIGESTS)
            for board in pub.DIGESTS:
                lab = Bench()
                capture = lab.capture

                @contextmanager
                def reboot(path):
                    with capture(path) as flush:
                        self.assertEqual(path.name, "both.pcap")
                        # Keep SRP sessions and counters unchanged across the reboot.
                        key = board, "lab status"
                        boot = pub.boot_line(board)
                        lab.replies[key] = lab.replies[key].replace(boot, boot[:-16] + "0123456789abcdef")
                        yield flush

                with self.subTest(board=board), patch.object(lab, "capture", reboot), \
                        patch.object(lab, "exchange", wraps=lab.exchange) as calls:
                    with self.assertRaisesRegex(ValueError, "topology changed during discovery"):
                        lab.execute(preflight=Path(folder))
                    self.assertFalse(any(cmd.startswith("lab srp mdns ") for (_, cmd), _ in calls.call_args_list))
                    self.assertFalse(lab.queries or lab.removals or lab.active)

    def test_rotation(self):
        lab = Bench()
        result = lab.execute()
        self.assertEqual(sum(result["queries"].values()), 48)
        self.assertEqual(len(lab.queries), 9)
        # Cover an unseen 180 s refresh immediately before the first
        # prewithdrawal probe even though the observed AAAA only lasts 115 s.
        self.assertGreaterEqual(lab.query_ns[7] - lab.query_ns[5], 180 * 10**9)
        self.assertEqual(lab.queries[-1] - lab.queries[-2], 3)
        self.assertFalse(lab.active)

    def test_buffered_tap_is_bounded(self):
        lab = Bench("buffered")
        lab.execute()
        self.assertEqual((lab.preflight_flushes, lab.removals, len(lab.queries)), (3, 1, 9))
        lab = Bench("blind")
        with self.assertRaisesRegex(ValueError, "two fresh probes"):
            lab.execute()
        self.assertEqual((lab.preflight_flushes, lab.removals, len(lab.queries)), (21, 0, 7))
        self.assertFalse(lab.active)

    def test_browser_changed_before_removal(self):
        lab = Bench()
        probe = data["probe"]

        def moved(sec, **kwargs):
            return probe(sec, mac=4 if lab.withdrawing else 3, **kwargs)

        with patch.dict(data, probe=moved), self.assertRaisesRegex(ValueError, "Ethernet identity changed"):
            lab.execute()
        self.assertEqual((len(lab.queries), lab.removals), (7, 0))
        self.assertFalse(lab.active)

    def test_stale_capture_aborts_before_removal(self):
        for phase, count in (("both", 1), ("disabled", 3), ("restored", 5), ("withdrawal", 7)):
            lab = Bench(f"stale-{phase}")
            with self.subTest(phase=phase):
                with self.assertRaisesRegex(ValueError, "LAN capture outside phase"):
                    lab.execute()
                self.assertEqual((len(lab.queries), lab.removals), (count, 0))
                self.assertFalse(lab.active)

    def test_lamp_changed_during_probes(self):
        for fault in ("second-service", "different-host", "late-ttl"):
            lab = Bench()
            exchange = lab.exchange
            def changed(board, command):
                reply = exchange(board, command)
                if board == "waveshare" and len(lab.queries) == 7 and not lab.removed:
                    if fault == "different-host" and command == "ot srp client host":
                        return reply.replace('name:"right"', 'name:"other"')
                    if command == "ot srp client service":
                        if fault == "second-service":
                            return reply.replace("Done", reply.replace('instance:"lamp"', 'instance:"other"'))
                        if fault == "late-ttl":
                            lab.out.write(packet(right, second=lab.sec, ttl=181))
                return reply

            with self.subTest(fault=fault), patch.object(lab, "exchange", changed), self.assertRaises(ValueError):
                lab.execute()
            self.assertEqual((len(lab.queries), lab.removals), (7, 0))
            self.assertFalse(lab.active)

    def test_lamp_client_reads_must_finish_on_the_same_boot(self):
        lab = Bench()
        exchange = lab.exchange

        def reboot(board, command):
            reply = exchange(board, command)
            if board == "waveshare" and command == "ot srp client service" and len(lab.queries) == 7:
                # The last client read succeeds but belongs to the previous
                # boot. A serial reconnect can still present the same port.
                key = board, "lab status"
                lab.replies[key] = lab.replies[key].replace(pub.boot_line(board), "uart_boot_id=0123456789abcdef")
                lab.rebooted = True
            return reply

        with patch.object(lab, "exchange", reboot), self.assertRaisesRegex(ValueError, "topology changed"):
            lab.execute()
        self.assertTrue(lab.rebooted)
        self.assertEqual((len(lab.queries), lab.removals), (7, 0))
        self.assertFalse(lab.active)

    def test_stalled_socket_blocks_removal(self):
        lab = Bench()
        exchange = lab.console.exchange

        def stalled(board, command):
            reply = exchange(board, command)
            if board == "p4" and command == "lab srp status" and lab.console.phase == "restored":
                return reply.replace(" tx=21 ", " tx=11 ")
            return reply

        with patch.object(lab.console, "exchange", stalled), self.assertRaisesRegex(ValueError, "mDNS traffic"):
            lab.execute()
        self.assertEqual(len(lab.queries), 5)
        self.assertFalse(lab.removed or lab.active)

    def test_withdrawal_requires_traffic_and_no_rollback(self):
        for fault, removals in (("stalled-withdrawal", 0), ("rollback", 1)):
            with self.subTest(fault=fault):
                lab = Bench(fault)
                with self.assertRaisesRegex(ValueError, "mDNS traffic"):
                    lab.execute()
                self.assertEqual(lab.removals, removals)
                self.assertEqual(len(lab.queries), 7)
                self.assertFalse(lab.active)

    def test_counter_rewinds_between_wait_and_first_withdrawn_query(self):
        lab = Bench()
        exchange = lab.console.exchange
        rewound = False

        def rewind(board, command):
            nonlocal rewound
            reply = exchange(board, command)
            if (not rewound and board == "mp10" and command == "lab srp status" and
                    lab.removed and not lab.withdrawing and lab.console.phase == "withdrawn"):
                rewound = True
                return reply.replace(" tx=30 ", " tx=29 ")
            return reply

        with patch.object(lab.console, "exchange", rewind), self.assertRaisesRegex(ValueError, "mDNS traffic"):
            lab.execute()
        self.assertTrue(rewound)
        self.assertFalse(lab.active)

    def test_client_must_finish_even_after_goodbye(self):
        for fault in ("lost-ack", "new-peer"):
            with self.subTest(fault=fault):
                lab = Bench(fault)
                with self.assertRaisesRegex(ValueError, "did not complete|deadline missed|changed address"):
                    lab.execute()
                self.assertEqual(lab.removals, 1)
                self.assertEqual(len(lab.queries), 7)
                self.assertFalse(lab.active)

    def test_reboot_aborts_and_closes_both_sockets(self):
        for fault, probes in (("prewithdraw", 5), ("before-remove", 7), ("after-remove", None)):
            with self.subTest(fault=fault):
                lab = Bench(fault)
                with self.assertRaisesRegex(ValueError, "topology changed"):
                    lab.execute()
                self.assertTrue(lab.rebooted)
                if probes is not None:
                    self.assertEqual(len(lab.queries), probes)
                self.assertEqual(lab.removals, int(fault == "after-remove"))
                self.assertFalse(lab.active)

    def test_forwarding_permissions_block_enable_and_removal(self):
        faults = (
            ("s3", "manual_service=off", "manual_service=udp/5540"),
            ("p4", "manual_service_reports=0", "manual_service_reports=1"),
            ("waveshare", "manual_reverse_echo=0", "manual_reverse_echo=1"),
            ("mp10", "auto_reverse_echo=0", "auto_reverse_echo=1"),
            ("p4", "auto_matter=0", "auto_matter=1"),
            ("waveshare", "group active=0 joined=0", "group active=1 joined=1"),
        )
        for initial in (True, False):
            for target, old, new in faults:
                lab = Bench()
                exchange = lab.exchange
                injected = False
                command = "lab group status" if old.startswith("group ") else "lab status"

                def permit(board, cmd):
                    nonlocal injected
                    reply = exchange(board, cmd)
                    if board != target or cmd != command or injected:
                        return reply
                    if not initial and not (lab.withdrawing and len(lab.queries) == 7):
                        return reply
                    self.assertEqual(lab.active, set() if initial else {"mp10", "p4"})
                    self.assertIn(old, reply)
                    injected = True
                    if old == "auto_matter=0":
                        reply = reply.replace("matter_remaining_ms=0 matter_peers=0",
                                              "matter_remaining_ms=60000 matter_peers=1")
                    return reply.replace(old, new)

                with self.subTest(initial=initial, fault=old), patch.object(lab, "exchange", side_effect=permit) as calls:
                    with self.assertRaisesRegex(ValueError, "forwarding permission|group forwarding|invalid lab stats"):
                        lab.execute()
                    self.assertTrue(injected)
                    self.assertEqual((lab.removals, len(lab.queries)), (0, 0 if initial else 7))
                    self.assertFalse(lab.active)
                    if initial:
                        self.assertFalse(any(cmd.startswith("lab srp mdns ") for (_, cmd), _ in calls.call_args_list))

    def test_idle_counters_changed_before_removal(self):
        # An intervening grant or transmission can have ended by the
        # next sample. Keep the permission bits off in all replies.
        for board in pub.DIGESTS:
            for probes in (5, 7):
                for old, new in (("matter_grants=3", "matter_grants=4"),
                                 ("reverse_requests=8", "reverse_requests=9"),
                                 ("service_replies=15", "service_replies=16"),
                                 ("queued=9", "queued=10")):
                    lab = Bench()
                    exchange = lab.exchange

                    def changed(target, command):
                        reply = exchange(target, command)
                        if lab.withdrawing and len(lab.queries) == probes and target == board:
                            return reply.replace(old, new)
                        return reply

                    with self.subTest(board=board, probes=probes, counter=old), patch.object(lab, "exchange", changed):
                        with self.assertRaisesRegex(ValueError, "forwarding changed"):
                            lab.execute()
                        self.assertEqual((lab.removals, len(lab.queries)), (0, probes))
                        self.assertFalse(lab.active)

    def test_late_refresh_cannot_extend_wait_over_budget(self):
        lab = Bench("late-refresh")
        with self.assertRaisesRegex(ValueError, "withdrawal TTL budget"):
            lab.execute()
        self.assertEqual((lab.removals, len(lab.queries)), (1, 7))
        self.assertLess(lab.sec - lab.queries[-1], 10)
        self.assertFalse(lab.active)

    def test_clock_step_before_removal(self):
        lab = Bench()
        browse = lab.browse

        def step():
            browse()
            if len(lab.queries) == 7:
                lab.now += 10**9
                lab.mono_offset -= 10**9

        with patch.object(lab, "browse", step), self.assertRaisesRegex(ValueError, "withdrawal clock"):
            lab.execute()
        self.assertEqual((lab.removals, len(lab.queries)), (0, 7))
        self.assertFalse(lab.active)

    def test_withdrawal_wait_clocks(self):
        # Disturb long sleeps after observing the goodbye, leaving
        # the preflight probes and the one-shot removal on normal clocks.
        ms = 1_000_000
        for name, wall, mono, success in (
                ("wall jump", 30101 * ms, 30000 * ms, False),
                ("accumulated drift", 30060 * ms, 30000 * ms, False),
                ("suspend", 60000 * ms, 30000 * ms, False),
                ("wall lag", 29899 * ms, 30000 * ms, False),
                ("wall rollback", -ms, 30000 * ms, False),
                ("monotonic rollback", 30000 * ms, -ms, False),
                ("monotonic stalled", 30000 * ms, 0, False),
                ("both stalled", 0, 0, False),
                ("early wake", 29998 * ms, 29998 * ms, False),
                ("early within tolerance", 29999 * ms, 29999 * ms, True),
                ("offset at tolerance", 30100 * ms, 30000 * ms, True),
                ("scheduler delay and drift", 30022 * ms, 30019 * ms, True)):
            lab = Bench()
            sleep = lab.sleep
            disturbances = 2 if name == "accumulated drift" else 1
            injected = 0

            def wait(seconds):
                nonlocal injected
                if injected < disturbances and lab.removed and lab.withdrawing and seconds == 30:
                    self.assertEqual(len(lab.queries), 7)
                    self.assertEqual(lab.active, {"mp10", "p4"})
                    injected += 1
                    lab.now += wall
                    lab.mono_offset += mono - wall
                else:
                    sleep(seconds)

            with self.subTest(name=name), patch.object(lab, "sleep", wait):
                if success:
                    lab.execute()
                    self.assertGreaterEqual(lab.query_ns[7] - lab.query_ns[5], 180 * 10**9)
                else:
                    with self.assertRaises(ValueError):
                        lab.execute()
                self.assertEqual(injected, disturbances)
                self.assertEqual((lab.removals, len(lab.queries)), (1, 9 if success else 7))
                self.assertFalse(lab.active)

    def test_withdrawal_ttl_budget(self):
        for fault in ("over", "long"):
            lab = Bench(fault)
            with self.assertRaisesRegex(ValueError, "withdrawal TTL budget"):
                lab.execute()
            self.assertFalse(lab.removed or lab.active)
        lab = Bench("limit")
        lab.execute()
        self.assertTrue(lab.removed)
        # An observed 180 s answer after the second probe extends the floor.
        self.assertGreater(lab.query_ns[7], (lab.queries[6] + 1 + 180) * 10**9)

    def test_earlier_lamp_refresh_survives_shorter_withdrawal_answers(self):
        # The browser can miss both the later 115 s AAAA and the goodbye.
        for phase, index in (("both", 0), ("restored", 4)):
            for ttl in (180, 181):
                lab = Bench()
                browse = lab.browse

                def refresh():
                    browse()
                    if len(lab.queries) == index + 1:
                        lab.out.write(packet(right, (3,), ttl=ttl, second=lab.sec + 2))

                with self.subTest(phase=phase, ttl=ttl), patch.object(lab, "browse", refresh):
                    if ttl == 181:
                        with self.assertRaisesRegex(ValueError, "TTL budget"):
                            lab.execute()
                        self.assertFalse(lab.removed)
                    else:
                        lab.execute()
                        self.assertEqual((lab.removals, len(lab.queries)), (1, 9))
                        self.assertGreater(lab.queries[-2], lab.queries[index] + 2 + ttl)
                    self.assertFalse(lab.active)

    def test_registration_ttl_before_enable_and_removal(self):
        for initial in (True, False):
            lab = Bench()
            exchange = lab.exchange

            def over_budget(board, command):
                reply = exchange(board, command)
                if board == "p4" and command == "ot srp server service" and (initial or lab.active):
                    return reply.replace("ttl: 180", "ttl: 181")
                return reply

            with self.subTest(initial=initial), patch.object(lab, "exchange", side_effect=over_budget) as calls:
                with self.assertRaisesRegex(ValueError, "registration TTL"):
                    lab.execute()
                if initial:
                    self.assertFalse(any(cmd.startswith("lab srp mdns ") for (_, cmd), _ in calls.call_args_list))
                else:
                    self.assertEqual(len(lab.queries), 5)
                self.assertFalse(lab.removed or lab.active)

    def test_failures(self):
        for fault in ("partition", "lost", "drops", "drift", "blind", "initial-blind", "silent"):
            with self.subTest(fault=fault):
                lab = Bench(fault)
                with self.assertRaises(ValueError):
                    lab.execute()
                self.assertEqual(lab.removed, fault == "silent")
                self.assertFalse(lab.active)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fleet"]:
        parser = argparse.ArgumentParser(allow_abbrev=False)
        parser.add_argument("--fleet", type=Path, required=True)
        parser.add_argument("--report-sha256")
        args = parser.parse_args()
        print(framed_rotation(args.fleet.resolve(), report_sha256=args.report_sha256))
        for fault in WITHDRAWAL_FAULTS:
            framed_rotation(args.fleet.resolve(), report_sha256=args.report_sha256, fault=fault)
        print("PASS  stale tap blocked removal, lost prompt and missing SRP acknowledgement closed both gateways")
    else:
        unittest.main()
