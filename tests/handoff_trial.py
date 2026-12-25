"""Exercise the collector and independent offline replay without a network."""
import argparse
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import json
import subprocess
import runpy
import sys
import tempfile
import unittest

from soak_fixtures import record

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from handoff_peers import BOARDS, boot_capable, build_directory, digest, qualified_candidate
from handoff_guard import guard, initial_guard
from endurance import echo_marker, echo_outcome_layout
from fleet_endurance import extended_mac, router_history
from handoff_preflight import scan
from qualify_fleet import SCOPE
from handoff_trial import run, run_all
from handoff_rotation import MODES, review, review_campaign, schedule
from handoff_tap_fixture import _wire

capture = runpy.run_path(str(Path(__file__).with_name("handoff_preflight.py")))["capture"]
Fleet = runpy.run_path(str(Path(__file__).with_name("handoff_topology.py")))["Fleet"]
fixtures = runpy.run_path(str(Path(__file__).with_name("handoff_peers.py")))
fixture_build = fixtures["fixture_build"]
HEALTH_FAULTS = ("usb_reconnect", "rcp_fault", "mixed_usb", "clock_jump")
ADMIT_MARKER = b"admit_trace=end x_id="
RETURN_MARKER = b"return_trace=end id="
EXTRA_MARKERS = (b"peer_trace=end id=", b"drop_trace=end id=")


class Lab:
    def builds(self, root):
        self.elfs = {}
        self.combined = self.admissions == set(BOARDS)
        for k, name in BOARDS.items():
            elf, _ = fixture_build(root, name)
            if k in self.boot_ids:
                key = "p4" if k == "p" else "uart"
                elf.write_bytes(elf.read_bytes() + f"{key}_boot_id=%016llx\n\x00".encode())
            if k in self.histories:
                markers = b"\0req_seq\0reply_seq\0"
                if k in self.timed:
                    markers += b"req_ms\0reply_ms\0"
                    if k in self.router_logs:
                        markers += b" router_events=%lu router_log=\0"
                        if k in self.outcomes:
                            markers += b" echo32_attempts=%lu echo32_outcomes=\0"
                else:
                    markers += b"other_req_ms\0other_reply_ms\0"
                elf.write_bytes(elf.read_bytes() + markers)
                elf.with_suffix(".bin").write_bytes(markers)
            if k in self.extended:
                elf.write_bytes(elf.read_bytes() + b" mac_unknown=%lu mac_sec=%lu\0")
            if k in self.admissions:
                markers = EXTRA_MARKERS
                if self.fault == "legacy_drop" and k == "s":
                    markers = markers[:1]
                    self.combined = False
                elf.write_bytes(elf.read_bytes() + b"\0".join((ADMIT_MARKER, *markers)))
            if k in self.returns:
                elf.write_bytes(elf.read_bytes() + b"\0" + RETURN_MARKER)
            self.elfs[k] = digest(elf)
        if self.fault == "mismatch":
            self.elfs["p"] = "a" * 64
        return root

    def __init__(self, mode, alternate, fault=None):
        self.fleet = Fleet()
        self.mode = mode
        self.edges = iter(schedule(alternate))
        self.t = 0
        self.start = None
        self.selected = "p"
        self.rio = {}
        self.fault = fault
        self.commands = []
        self.custom = {"p"}
        self.departures = []
        self.restorations = []
        self.other_active = False
        self.other_targets = []
        self.after_targets = []
        self.health_reads = dict.fromkeys(BOARDS, 0)
        self.usb_health = True
        self.boot_ids = set()
        self.histories = set()
        self.timed = set()
        self.router_logs = set()
        self.outcomes = set()
        self.extended = set()
        self.admissions = set()
        self.returns = set()
        self.combined = False
        self.traces = {}
        self.armed = None
        self.end_timeout = False

    def extra_trace(self, k, command):
        assert self.combined
        _, name, *args = command.split()
        drop = name == "droptrace"
        returning = name == "returntrace"
        kind = "return" if returning else "drop" if drop else "peer"
        error = "Command returned non-zero error code: 0x1 (ERROR)"
        if args != ["end"]:
            assert self.start is None and k not in self.traces
            assert (k in self.fleet.enabled) == (drop or returning)
            if returning:
                assert k in self.returns and self.armed and self.armed[0] == k and not self.traces
                self.return_at = self.t
            if self.fault == kind + "_refused":
                return error
            self.traces[k] = command
            if self.fault == kind + "_timeout":
                raise TimeoutError("trace arm ack lost")
            return f"{kind}_trace=armed\n"
        if returning and self.fault == "return_end_lost":
            raise TimeoutError("both return ends undelivered")
        if returning and self.fault == "return_end_refused":
            return error
        if returning and self.fault == "return_end_blank" and not self.end_timeout:
            self.end_timeout = True
            return " \r\n"  # Prompt only. The command did not execute.
        if returning and self.fault == "return_ack_blank":
            if k not in self.traces:
                return error
            del self.traces[k]
            return ""  # The command executed but its reply was lost.
        if k == "s" and self.fault in ("second_end_lost", "second_end_and_restore_loss"):
            raise TimeoutError("both peer ends undelivered")
        if k == "s" and self.fault == "second_ack_lost":
            if k not in self.traces:
                return error
            del self.traces[k]
            raise TimeoutError("peer end executed but ack lost")
        assert self.traces[k].split()[1] == name
        if self.fault == kind + "_end_timeout" and not self.end_timeout:
            self.end_timeout = True
            raise TimeoutError("trace end not delivered")
        del self.traces[k]
        conflict = self.fault == kind + "_conflict"
        if returning:
            assert self.armed and self.armed[0] == k and k in self.fleet.enabled
            mask = ((1 << self.admit_count) - 1) & ~0x3ff
            ident = _wire["IDENT"] if mask else 0
            elapsed = round((self.t - self.return_at) * 1_000_000)
            row = (f"return_trace=end id={ident} payload={8 if mask else 0} seen={mask:016x} "
                   f"admitted={mask:016x} accepted={mask:016x} failed=0000000000000000 elapsed_us={elapsed}")
        elif drop:
            conflict |= k in self.fleet.enabled
            row = "drop_trace=end id=0 payload=0 rejected=0000000000000000 first_seq=0 first_us=0"
        else:
            assert k not in self.fleet.enabled
            secondary = bool(self.admit_count and k != self.primary)
            count = (4 if self.other else 0) if secondary else self.admit_count
            mask = (1 << count) - 1
            ident = _wire["IDENT"] + 2 * secondary if count else 0
            row = (f"peer_trace=end id={ident} payload={8 if count else 0} "
                   f"rx={mask:016x} ok={mask:016x} err=0000000000000000")
        return f"{row} conflict={int(conflict)}\n" + (error if conflict else "")

    def admit(self, k, command):
        assert k in self.admissions and k in self.fleet.enabled
        error = "Command returned non-zero error code: 0x1 (ERROR)"
        if command != "lab admittrace end":
            assert self.armed is None and self.start is None
            if self.fault == "admit_refused":
                return error
            self.armed = k, command
            self.armed_at = self.t
            self.admit_count = 0
            if self.fault == "admit_timeout":
                raise TimeoutError("arm ack lost")
            return "admit_trace=armed\n"
        assert self.armed and self.armed[0] == k
        if self.fault == "end_timeout" and not self.end_timeout:
            self.end_timeout = True
            raise TimeoutError("end not delivered")
        self.armed = None
        # Match the synthetic tap's seq 10 switch and independent secondary train.
        ident = _wire["IDENT"]
        x = ((1 << self.admit_count) - 1) & ~0x3ff
        y = 15 if self.admit_count and self.other else 0
        elapsed = round((self.t - self.armed_at) * 1_000_000)
        conflict = self.fault == "admit_conflict"
        return (f"admit_trace=end x_id={ident if x else 0} x_payload={8 if x else 0} x={x:016x} "
                f"y_id={ident + 2 if y else 0} y_payload={8 if y else 0} y={y:016x} "
                f"elapsed_us={elapsed} conflict={int(conflict)}\n" + (error if conflict else ""))

    def health(self, k):
        self.health_reads[k] += 1
        n = self.health_reads[k]
        uptime = int(self.t) + 3600
        if self.fault == "clock_jump" and k == "s" and n > 1:
            uptime += 300
        formatted = f"{uptime//86400}d{uptime//3600%24:02}h{uptime//60%60:02}m{uptime%60:02}s"
        text = record(BOARDS[k], n, 0).replace("role=router", "role=" + self.fleet.roles[k])
        text = text.replace("uptime_s=0 uptime=0d00h00m00s", f"uptime_s={uptime} uptime={formatted}")
        text = text.replace("sample_s=0", f"sample_s={uptime}")
        if self.fault == "legacy_health":
            return text
        if k == "p" and self.usb_health and not (self.fault == "mixed_usb" and n > 1):
            usb = (" usb_ready=1 usb_fault=0 usb_halted=0 usb_disconnects=0 usb_errors=0"
                   " usb_overflows=0 usb_tx_failures=0 usb_attempts=0 usb_reopens=0 usb_restore_requests=0")
            if self.fault == "usb_not_ready":
                usb = usb.replace("usb_ready=1", "usb_ready=0")
            if self.fault == "usb_reconnect" and n > 1:
                # Transport looks healthy at both polls despite the intervening loss.
                for key in ("usb_disconnects", "usb_attempts", "usb_reopens"):
                    usb = usb.replace(key + "=0", key + "=1")
            text = text.replace("alloc_blocks=20", "alloc_blocks=20" + usb)
        mac = " mac_counters=unavailable"
        if k in self.extended or (k == "m" and self.fault == "unexpected_mac"):
            mac = (f" mac_tx={100*n} mac_rx={100*n} mac_ack_req={90*n} mac_acked={90*n}"
                   " mac_direct_exp=0 mac_indirect_exp=0 mac_cca=0 mac_abort=0 mac_busy=0 mac_dup=0 mac_fcs=0")
            if not (k == "m" and self.fault == "missing_mac"):
                delta = 0 if k == "s" else n
                mac += f" mac_unknown={8+delta} mac_sec={9+2*delta}"
            if k == "m" and self.fault == "unavailable_mac" and n > 1:
                mac = " mac_counters=unavailable"
        radio = mac + " rcp_timeout=0 rcp_reset=0 rcp_restore=0 spinel_parse=0"
        if k == "w" and self.fault == "rcp_fault" and n > 1:
            radio = radio.replace("rcp_reset=0", "rcp_reset=1")
        if k in self.histories and not (k == "m" and self.fault == "no_history"):
            history = " echo32_req=2 echo32_reply=0 req_seq=ffff0000 reply_seq=-"
            ticks = "0035000000360000"
            if k == "m" and n > 1:
                if self.fault == "changed_history":
                    history = history.replace("ffff0000", "fffe0000")
                elif self.fault == "reset_history":
                    history = history.replace("req=2", "req=1").replace("ffff0000", "0000")
                    ticks = ticks[8:]
                elif self.fault == "new_history":
                    history = history.replace("req=2", "req=3").replace("ffff0000", "ffff00000001")
                    ticks += "00370000"
                elif self.fault == "changed_time":
                    ticks = "0035000100360000"
            if k in self.timed and not (k == "m" and self.fault == "no_times"):
                replies = "-"
                if k == "m" and self.fault == "changed_reply_time":
                    history = history.replace("reply=0", "reply=1").replace("reply_seq=-", "reply_seq=fffe")
                    replies = "0035002a" if n == 1 else "0035002b"
                history += f" req_ms={ticks} reply_ms={replies}"
                if k in self.router_logs:
                    if k == "m" and self.fault == "changed_router" and n > 1:
                        history += " router_events=2 router_log=-0100350001+0100360000"
                    elif k != "m" or self.fault != "missing_router":
                        history += " router_events=2 router_log=-0100350000+0100360000"
                    if k in self.outcomes and not (k == "m" and self.fault == "missing_outcomes"):
                        status = "s" if k == "m" and n > 1 and self.fault == "changed_outcomes" else "q"
                        history += f" echo32_attempts=2 echo32_outcomes=ffffq0000{status}"
            radio += history
        return text.replace(" sample_s=", radio + " sample_s=")

    def time_ns(self):
        # Same synthetic 2026-01-01 noon UTC as the ping fixture.
        return 1767268800 * 10**9 + round(self.t * 10**9)

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds
        if self.start is None:
            return
        i = round(self.t - self.start)
        if self.fault == "early_reset" and i == 5:
            self.fleet.counts[self.b] = (1, 1, 0)
        if self.fault == "early_reset" and i == 6:
            self.fleet.counts[self.b] = (0, 0, 0)
        if self.fault == "early_late" and i == 4:
            self.t += 1.1
        if i >= 10:
            self.selected = self.b
            n = i - 10
            if self.other:
                n += min(3 if self.fault == "other_missing" else 4, i - 14)
            req, rep, deny = self.survivor_base
            self.fleet.counts[self.b] = (req + n, rep + n, deny)
        if self.fault == "staged_source" and i == 20:
            self.data = self.data.replace("fd11::1", "fd11::9")
        lines = self.data.splitlines()[:1+i]
        if i in (8, 22) and self.fault == f"future_{i}":
            # A plausible 990 ms RTT and +500 ms send jitter put the
            # last required reply 490 ms beyond the scheduled guard.
            future = capture(8, self.start + .5, [40]*(i-1) + [990]).splitlines()[i]
            lines[-1] = future.replace("fd02::2", lines[0].split()[-1])
        if i == 22 and self.fault == "truncated_guard":
            lines = lines[:2] + lines[-4:]
        if i == 22 and self.fault == "changed_guard":
            lines[2] = lines[2].replace("hlim=254", "hlim=253")
        if (i, self.fault) in ((20, "other_changed"), (24, "other_changed_final")):
            other = self.path.with_suffix(".other")
            other.write_text(other.read_text().replace("hlim=254", "hlim=253", 1))
        if i == 14 and self.fault == "other_short_window":
            self.t += .4
        self.path.write_text("\n".join(lines) + "\n")

    def exchange(self, k, command):
        self.commands.append((k, command))
        if command in ("ot br routeprf", "ot br rioprf"):
            # Only the local getter drifts. Published routes and probe results stay healthy.
            key = command.split()[-1]
            if self.fault == f"opening_{key}_{k}":
                return "high\nDone"
            if self.fault == f"restored_{key}_{k}" and len(self.restorations) == 2:
                return "low\nDone"
        if command.startswith("lab admittrace "):
            return self.admit(k, command)
        if command.startswith(("lab trace ", "lab droptrace ", "lab returntrace ")):
            return self.extra_trace(k, command)
        if command == "lab health":
            return self.health(k)
        if self.start is not None and command == "lab status":
            self.t += .015625
        if command == "ot br omrconfig":
            return ("custom (fd22::/64, prf:low)" if k in self.custom else "auto") + "\nDone"
        if command == "ot br omrconfig auto":
            self.custom.discard(k)
        elif command.startswith("ot br omrconfig custom "):
            assert k not in self.fleet.enabled
            if self.fault == "ignored":
                return "Done"
            self.custom.add(k)
            if self.fault == "timeout":
                raise TimeoutError("OMR acknowledgement lost")
        elif command == "lab stop":
            if self.start is not None:
                self.departures.append(k)
            self.fleet.enabled.remove(k)
            if self.fault == "withdrawal":
                return "withdrawal_ra=output_failed cleanup=failed"
            return "withdrawal_ra=sent cleanup=ok"
        elif command == "lab auto":
            assert (k in self.custom) == (k != "m")
            self.fleet.enabled.add(k)
            if self.fault == "arm" and k == "w":
                return "Automatic routing failed (InvalidState)."
            if self.fault == "reset" and k == "w":
                self.custom.remove(k)
            return ("Automatic routing armed. Waiting for a stable Thread partition with a neighbor.\n"
                    "lab enabled=1 requests=0 replies=0 denied=0")
        elif command == "ot br routeprf low":
            self.fleet.low.add(k)
        elif command == "ot br routeprf clear":
            self.fleet.low.discard(k)
        elif command == "ot br rioprf":
            return self.rio.get(k, "med") + "\nDone"
        elif command == "ot br rioprf high":
            self.rio[k] = "high"
            self.selected = k
        elif command == "ot br rioprf low":
            if self.fault != "ignored-rio" or self.start is None:
                self.rio[k] = "low"
            if self.start is None:
                self.selected = "m"
            elif self.fault == "console":
                raise TimeoutError()
        elif command == "ot br rioprf clear":
            self.rio.pop(k, None)
        else:
            if self.fault == "slow" and self.start is not None and 22 <= self.t - self.start < 23:
                self.t += 3
            if self.fault == "denial" and self.start is not None and self.t - self.start >= 22:
                self.fleet.counts[self.b] = (12, 12, 1)
            data = self.fleet.exchange(k, command)
            if command == "lab status":
                data = data.replace(str("swmp".index(k) + 1) * 64, self.elfs[k])
                if (self.fault == "after_partition" and self.after_targets
                        and k == "w" and self.fleet.enabled == {"p"}):
                    data = data.replace("partition=17", "partition=18")
                if k in self.boot_ids:
                    key = "p4" if k == "p" else "uart"
                    value = "swmp".index(k) + 1
                    if self.fault == "reboot_" + k and self.departures:
                        value += 16
                    data = data.replace("partition=17\n", f"partition=17\n{key}_boot_id={value:016x}\n")
            return data
        return "Done"

    def gateway(self, target):
        if (self.fault in ("after_route", "after_drift") and self.start is None
                and self.departures and self.fleet.enabled == {self.b} and target == self.other
                and (self.fault == "after_route" or self.after_targets)):
            return self.a
        if self.fault == "other_initial" and self.start is not None and target == self.expected_other:
            return self.a
        if (self.fault == "other_route" and self.start is not None
                and self.t - self.start >= 22 and target == self.other):
            return self.a
        if self.selected not in self.fleet.enabled and self.start is None:
            self.selected = "m"
        return self.selected

    def poll(self):
        return 1 if self.fault == "dead" and self.t - self.start >= 22 else None

    @contextmanager
    def ping(self, target, count, size, path):
        times = [40] * count
        if path.suffix == ".other":
            assert (count, size) == (4, 8) and self.start is not None
            assert path == self.path.with_suffix(".other") and target == self.expected_other
            assert 14 <= self.t - self.start < 14.5 and self.other is None
            self.other = target
            self.other_targets.append(target)
            self.other_active = True
            launch = self.t

            def poll():
                if self.t - launch < 3.04 or self.fault == "other_hang":
                    return None
                return 1 if self.fault == "other_exit" else 0

            try:
                yield SimpleNamespace(poll=poll)
                assert 18 <= self.t - self.start < 19 and poll() == 0
                if self.fault == "other_loss":
                    times[1] = None
                if self.fault in ("other_future", "other_short_window"):
                    # The final reply precedes primary seq 18, but either
                    # postdates exit or spans more than the process lifetime.
                    launch += .4 if self.fault == "other_future" else -.4
                    times[-1] = 800
                source = "fd11::9" if self.fault == "other_source" else "fd11::1"
                text = capture(size, launch, times).replace("fd02::2", target).replace("fd01::1", source)
                path.write_text(text)
            finally:
                self.other_active = False
            return
        if path.suffix == ".after":
            assert not self.traces and self.armed is None
            assert (count, size) == (3, 1232) and self.start is None
            assert path == self.path.with_suffix(".after") and target == self.other
            assert self.fleet.enabled == {self.b} and self.selected == self.b
            self.after_targets.append(target)
            req, rep, deny = self.fleet.counts[self.b]
            req += 2 if self.fault == "after_requests" else 3
            rep += 2 if self.fault == "after_replies" else 3
            deny += int(self.fault == "after_denial")
            self.fleet.counts[self.b] = (req, rep, deny)
            if self.fault == "after_loss":
                times[1] = None
        if path.match("overlap-*.large"):
            assert (count, size) == (3, 1232)
            gateway = self.gateway(target)
            req, rep, deny = self.fleet.counts[gateway]
            self.fleet.counts[gateway] = (req + 3, rep + 3, deny)
        if path.name in ("restored.large", "restored-w.large"):
            second = path.name == "restored-w.large"
            assert (target, count, size) == ("fd22::2" if second else "fd22::1", 3, 1232)
            self.restorations.append(target)
            if self.fault == ("late_restore_w" if second else "late_restore_s"):
                times[2] = 1000
            gateway = self.gateway(target)
            other = "p" if gateway == "m" else "m"
            # Replies can legitimately return via a different border router.
            ingress = other if self.fault == "wrong_ingress" else gateway
            egress = gateway if second else other
            for k in ("m", "p"):
                req, rep, deny = self.fleet.counts[k]
                if k == ingress and self.fault != "missing_requests":
                    req += 3
                if k == egress and not (second and self.fault == "missing_replies"):
                    rep += 3
                if k == other and self.fault == "restore_denial":
                    deny += 1
                self.fleet.counts[k] = (req, rep, deny)
            if ((second and self.fault == "restore_loss") or
                    (not second and self.fault == "second_end_and_restore_loss")):
                times[2] = None
        if size == 8 and self.fault == "loss":
            times[19] = None
        if path.suffix == ".ping" and self.fault in ("primary_tail_loss", "primary_tail_late"):
            times[-2] = None if self.fault == "primary_tail_loss" else 1000
        start = self.t
        if size == 8 and self.fault == "stale_large":
            start += 6
        if size == 8 and self.fault == "overlap_large":
            start -= 1
        text = capture(size, start, times).replace("fd02::2", target).replace("fd01::1", "fd11::1")
        if path.suffix == ".ping" and self.fault == "other_future":
            normal = text.splitlines()[19].split()[0]
            late = capture(size, start + .4, times).splitlines()[19].split()[0]
            text = text.replace(normal, late)
        if self.fault == "after_source" and path.suffix == ".after":
            text = text.replace("fd11::1", "fd11::9")
        if self.fault == "off_link" and path.name == "session-mp.large":
            text = text.replace("fd11::1", "fd13::1")
        if self.fault == "pass_source":
            text = text.replace("fd11::1", "fd11::9")
        if self.fault == "new_source" and path.name == "restored.large":
            text = text.replace("fd11::1", "fd11::9")
        if size == 8 and self.fault == "small_source":
            text = text.replace("fd11::1", "fd11::9")
        if size == 8:
            self.a, self.b, c = next(self.edges)
            self.primary = c
            self.other = None
            d, = set(BOARDS) - {self.a, self.b, c}
            self.expected_other = f"fd22::{'swmp'.index(d) + 1}"
            expected = {}
            if self.combined:
                expected = {self.a: f"lab droptrace fd11::1 {target}", c: f"lab trace fd11::1 {target}"}
                if self.b in self.returns:
                    expected[self.b] = f"lab returntrace fd11::1 {target}"
                if count == MODES["staged"]:
                    expected[d] = f"lab trace fd11::1 {self.expected_other}"
            assert self.traces == expected
            if self.b in self.admissions:
                assert self.armed == (self.b, f"lab admittrace fd11::1 {target} {self.expected_other}")
                self.admit_count = count
            else:
                assert self.armed is None
            self.survivor_base = self.fleet.counts[self.b]
            self.start, self.data, self.path = self.t, text, path
        try:
            yield self
            if self.fault == "changed_final" and path.suffix == ".ping":
                text = text.replace("hlim=254", "hlim=253", 1)
            path.write_text(text)
            self.t += 3
        finally:
            self.start = None


def prepare_report(root, lab):
    rows = []
    for k, board in BOARDS.items():
        build = root / build_directory(board, True)
        (root / build_directory(board)).rename(build)
        (build / "CMakeCache.txt").write_text(fixtures["profile"](board, True))
        rows.append(dict(board=board, profile="btmf", layout="factory", app_elf_sha256=lab.elfs[k]))
    report = root / "build-fleet-qualification/report.json"
    report.parent.mkdir()

    def publish():
        report.write_text(json.dumps(dict(scope=SCOPE, checkout=dict(dirty=False, commit="1"*40), builds=rows)))
        return digest(report)

    return rows, publish


def attachment_logs(root, lab):
    status_dir = root / "attachment"
    status_dir.mkdir()
    for k, board in BOARDS.items():
        rows = lab.exchange(k, "lab status") + "Next boot: idle\not txpower\n8 dBm\nDone\n"
        if k == "p":
            rows += ("lab usb\nusb ready=1 fault=0 halted=0 disconnects=0 errors=0 overflows=0 "
                     "tx_failures=0 attempts=0 reopens=0 restore_requests=0\n")
        (status_dir / (board + ".log")).write_text(rows)
    return status_dir


def all_passes(root, *, builds=None, fault=None, boot_ids=(), histories=(), extended=(), admissions=(),
               returns=(), report_sha256=None):
    lab = Lab("immediate", False)
    lab.boot_ids = set(boot_ids)
    lab.histories = set(histories)
    lab.timed = set(histories)
    lab.extended = set(extended)
    lab.admissions = set(admissions)
    lab.returns = set(returns)
    lab.edges = iter(edge for mode in MODES for alt in (False, True) for edge in schedule(alt))
    if builds is None:
        build_root = lab.builds(root)
    else:
        from btmf_fleet import verify_fleet
        build_root = builds
        elfs = verify_fleet(build_root)
        # A retained fleet may predate USB health reporting.
        lab.usb_health = b"usb_restore_requests=" in (build_root / "build-p4-btmf/open_br_ping.bin").read_bytes()
        lab.histories.clear()
        lab.timed.clear()
        lab.combined = True
        for k, name in BOARDS.items():
            build = build_root / build_directory(name, True)
            elf = (build / "open_br_ping.elf").read_bytes()
            lab.combined &= all(marker in elf for marker in (ADMIT_MARKER, *EXTRA_MARKERS))
            if ADMIT_MARKER in elf:
                lab.admissions.add(k)
            if RETURN_MARKER in elf:
                lab.returns.add(k)
            image = (build / "open_br_ping.bin").read_bytes()
            if extended_mac(image):
                lab.extended.add(k)
            if router_history(image):
                lab.router_logs.add(k)
            if echo_outcome_layout(image):
                lab.outcomes.add(k)
            for group, fields in ((lab.histories, ("req_seq", "reply_seq")), (lab.timed, ("req_ms", "reply_ms"))):
                if all(echo_marker(image, key) for key in fields):
                    group.add(k)
        lab.elfs = {k: elfs[name] for k, name in BOARDS.items()}
        lab.boot_ids = {k for k, name in BOARDS.items() if boot_capable(build_root, name, True)}

    status_dir = None
    if builds is not None and lab.boot_ids == set(BOARDS):
        status_dir = attachment_logs(root, lab)

    reservations = []

    def preflight():
        reservations.append(len(lab.departures))
        if len(reservations) == 2:
            if fault == "busy":
                return False
            if fault == "pass_source" or fault in HEALTH_FAULTS:
                lab.fault = fault
            if fault == "identity":
                lab.fleet.roles.update(s="router", w="leader")
        return True

    try:
        report = run_all(root / "campaign", exchange=lab.exchange, preflight=preflight, status_dir=status_dir,
                         host=lab, clock=lab, builds=build_root, btmf=builds is not None, report_sha256=report_sha256)
    finally:
        assert lab.armed is None and not lab.traces
        assert lab.fleet.enabled == set("mp") and lab.custom == {"p"}
        if fault:
            assert len(lab.departures) == 12
            if fault in HEALTH_FAULTS:
                assert reservations == [0, 12]
                assert max(lab.health_reads.values()) == 3
    assert reservations == [0, 12, 24, 36]
    assert len(lab.departures) == 48
    assert report["admission_trials"] == 12 * len(lab.admissions)
    assert report["path_trials"] == (48 if lab.combined else 0)
    assert report["return_trials"] == (12 * len(lab.returns) if lab.combined else 0)
    assert report["secondary_replies"] == 96
    assert report["post_stop_replies"] == 72
    assert lab.health_reads == dict.fromkeys(BOARDS, 8)
    assert report["radio_health"]["p4"]["usb_intervals_observed"] == (7 if lab.usb_health else 0)
    assert all(report["radio_health"][board]["rcp_intervals_observed"] == 7 for board in BOARDS.values())
    assert all(report["radio_health"][board]["boot_id_checked"] == (label in lab.boot_ids)
               for label, board in BOARDS.items())
    assert all(report["radio_health"][board]["echo_history_samples"] == (8 if label in lab.histories else 0)
               for label, board in BOARDS.items())
    for label, board in BOARDS.items():
        delta = 0 if label == "s" else 7
        errors = dict(mac_unknown=delta, mac_sec=2*delta) if label in lab.extended else None
        assert report["radio_health"][board]["mac_errors"] == errors
        step = int(label != "s")
        change = dict(mac_unknown=step, mac_sec=2*step) if label in lab.extended else None
        assert report["radio_health"][board]["pass_mac_errors"] == [change] * 4
        assert report["radio_health"][board]["gap_mac_errors"] == [change] * 3
    assert len(report["restored_transit"]) == 4
    assert all(set(peers) == {"s", "w"} and sum(sum(peer["replies"].values()) for peer in peers.values()) == 6
               for peers in report["restored_transit"].values())
    for mode, count in MODES.items():
        assert report[mode]["totals"]["received"] == 24 * count
        assert all(row["received"] == 6 * count for row in report[mode]["peer_coverage"]["by_peer"].values())
    return report


class Collector(unittest.TestCase):
    def test_mac_errors_between_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            all_passes(root, extended="m")
            campaign = root / "campaign"
            # Move the first increment to the gap before pass two.
            path = campaign / "immediate-first" / "after" / "m.health"
            text = path.read_text()
            self.assertIn("mac_unknown=10 mac_sec=13", text)
            path.write_text(text.replace("mac_unknown=10 mac_sec=13", "mac_unknown=9 mac_sec=11"))
            health = review_campaign(campaign, root)["radio_health"]["mp10"]
            self.assertEqual(health["pass_mac_errors"][0], dict(mac_unknown=0, mac_sec=0))
            self.assertEqual(health["gap_mac_errors"][0], dict(mac_unknown=2, mac_sec=4))
            self.assertEqual(health["mac_errors"], dict(mac_unknown=7, mac_sec=14))
            # A missing boundary invalidates only the two adjacent deltas.
            row = text.split(" mac_tx=")[0] + " mac_counters=unavailable rcp_timeout=" + text.split(" rcp_timeout=")[1]
            path.write_text(row)
            health = review_campaign(campaign, root)["radio_health"]["mp10"]
            self.assertIsNone(health["mac_errors"])
            self.assertIsNone(health["pass_mac_errors"][0])
            self.assertIsNone(health["gap_mac_errors"][0])
            self.assertEqual(health["pass_mac_errors"][1:], [dict(mac_unknown=1, mac_sec=2)] * 3)

    def test_second_peer_replay(self):
        self.collect(mode="staged", alternate=False)
        path = self.root / "session-mp.other"
        original = path.read_text()
        for modified in (original.replace("fd22::2", "fd22::1"), original.replace("fd22::2", "fd22::3"),
                         (self.root / "session-pw.other").read_text(), ""):
            path.write_text(modified)
            with self.assertRaises(ValueError):
                review(self.root / "runner.txt", self.root / "session", "staged", peer_map=self.root / "peers.json")

    def test_post_stop_replay(self):
        self.collect(mode="staged", alternate=False)

        def replay():
            return review(self.root / "runner.txt", self.root / "session", "staged",
                          peer_map=self.root / "peers.json")

        probe = self.root / "session-mp.after"
        original = probe.read_text()
        # The next preflight targets S3. Substitute the expected Waveshare
        # address so only the timestamp gives the copied train away.
        late = (self.root / "session-pw.large").read_text().replace("fd22::1", "fd22::2")
        for change in (original.replace("fd22::2", "fd22::1"), original.replace("fd11::1", "fd11::9"),
                       original.replace("fd22::2", "fd22::4"), late, ""):
            probe.write_text(change)
            with self.assertRaises(ValueError):
                replay()
        probe.write_text(original)
        path = self.root / "session-mp.after.json"
        peer, first, before, last, after = json.loads(path.read_text())
        self.assertEqual((peer, first, last), ("w", "p", "p"))
        self.assertEqual([y - x for x, y in zip(before, after)], [3, 3, 0])
        for row in (["s", first, before, last, after], [peer, "m", before, last, after],
                    [peer, first, before, "m", after], [peer, first, after, last, before],
                    [peer, first, before, last, [after[0], after[1], after[2] + 1]],
                    [peer, first, before, last, [after[0], after[1] - 1, after[2]]]):
            path.write_text(json.dumps(row))
            with self.subTest(row=row), self.assertRaises(ValueError):
                replay()
        path.unlink()
        with self.assertRaises(ValueError):
            replay()

    def test_campaign_history_omission(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            all_passes(root, boot_ids=BOARDS, histories=BOARDS)
            campaign = root / "campaign"
            files = list(campaign.glob("*/*/p.health"))
            self.assertEqual(len(files), 8)
            for path in files:
                path.write_text(path.read_text().replace(" req_seq=ffff0000 reply_seq=- req_ms=0035000000360000 reply_ms=-", ""))
            # Removing every suffix leaves the same format across all
            # polls, so only checking against the ELF detects the loss.
            last = campaign / "staged-alternate"
            def replay(builds):
                return review(last / "runner.txt", last / "session", "staged", alternate=True,
                              peer_map=last / "peers.json", builds=builds)
            self.assertFalse(replay(None)["radio_health"]["p4"]["echo_image_checked"])
            with self.assertRaisesRegex(ValueError, "echo history disagrees"):
                replay(root)
            with self.assertRaisesRegex(ValueError, "echo history disagrees"):
                review_campaign(campaign, root)

    def test_cross_pass_reboot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            all_passes(root, boot_ids=BOARDS)
            last = root / "campaign" / "staged-alternate"
            for side in ("before", "after"):
                path = last / side / "p.log"
                path.write_text(path.read_text().replace("p4_boot_id=0000000000000004",
                                                         "p4_boot_id=0000000000000014"))
            # This pass alone remains internally consistent.
            review(last / "runner.txt", last / "session", "staged", alternate=True,
                   peer_map=last / "peers.json", transit=True)
            with self.assertRaisesRegex(ValueError, "identity changed"):
                review_campaign(root / "campaign", root)

    def test_four_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = all_passes(root)
            campaign = root / "campaign"
            self.assertEqual((campaign / "matrix.json").stat().st_mode & 0o077, 0)
            (campaign / "matrix.json").write_text("{}")
            tool = Path(__file__).resolve().parents[1] / "tools/handoff_rotation.py"
            out = subprocess.check_output([sys.executable, tool, "campaign", campaign, "--build-root", root])
            self.assertEqual(json.loads(out), json.loads(json.dumps(original)))
            for private in (b"fd22:", b"fd11:", b"app_elf_sha256=", b"thread_router"):
                self.assertNotIn(private, out)
            # An entire pass with a different stable baseline can look
            # clean alone. The cross-pass replay must catch the change.
            last = campaign / "staged-alternate"
            for side in ("before", "after"):
                for label in BOARDS:
                    log = last / side / (label + ".log")
                    log.write_text(log.read_text().replace("partition=17", "partition=18"))
            with self.assertRaisesRegex(ValueError, "identity changed"):
                review_campaign(campaign, root)
            for side in ("before", "after"):
                for label in BOARDS:
                    log = last / side / (label + ".log")
                    log.write_text(log.read_text().replace("partition=18", "partition=17"))
            for side in ("before", "after"):
                path = last / side / "p.health"
                path.write_text(path.read_text().replace("usb_reopens=0", "usb_reopens=1"))
            review(last / "runner.txt", last / "session", "staged", alternate=True,
                   peer_map=last / "peers.json", transit=True)
            with self.assertRaisesRegex(ValueError, "usb_reopens_increased"):
                review_campaign(campaign, root)
        for fault in ("busy", "identity", "pass_source", *HEALTH_FAULTS):
            with tempfile.TemporaryDirectory() as tmp, self.subTest(fault=fault):
                with self.assertRaises(ValueError):
                    all_passes(Path(tmp), fault=fault)
                self.assertFalse((Path(tmp) / "campaign/matrix.json").exists())

    def collect(self, mode="staged", alternate=True, fault=None, *, boot_ids=(), histories=(), timed=True,
                extended=(), admissions=(), returns=(), router_logs=(), outcomes=()):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "session"
        self.lab = Lab(mode, alternate, fault)
        self.lab.boot_ids = set(boot_ids)
        self.lab.histories = set(histories)
        self.lab.timed = set(histories) if timed else set()
        self.lab.router_logs = set(router_logs)
        self.lab.outcomes = set(outcomes)
        self.lab.extended = set(extended)
        self.lab.admissions = set(admissions)
        self.lab.returns = set(returns)
        return run(self.root, mode, alternate=alternate, exchange=self.lab.exchange,
                   host=self.lab, clock=self.lab, builds=self.lab.builds(self.root.parent),
                   preflight=lambda: fault != "unsafe")

    def test_opening_preferences_before_mutation(self):
        changes = ("ot br routeprf ", "ot br rioprf ", "ot br omrconfig ", "lab auto", "lab stop")
        for board in "mp":
            for key in ("routeprf", "rioprf"):
                with self.subTest(board=board, key=key):
                    with self.assertRaisesRegex(ValueError, f"unexpected {board} {key} preference"):
                        self.collect(fault=f"opening_{key}_{board}")
                    self.assertFalse(any(cmd.startswith(changes) for _, cmd in self.lab.commands))

    def test_restored_preferences_after_both_probes(self):
        for board in "mp":
            for key in ("routeprf", "rioprf"):
                with self.subTest(board=board, key=key):
                    with self.assertRaisesRegex(ValueError, f"unexpected {board} {key} preference"):
                        self.collect(fault=f"restored_{key}_{board}")
                    self.assertEqual(self.lab.restorations, ["fd22::1", "fd22::2"])
                    self.assertEqual(len((self.root / "restored.jsonl").read_text().splitlines()), 2)
                    self.assertNotIn("restored True", (self.root / "runner.txt").read_text())

    def test_ignored_rio_override(self):
        with self.assertRaises(ValueError):
            self.collect(fault="ignored-rio")
        self.assertFalse(self.lab.departures)
        self.assertEqual(self.lab.fleet.enabled, {"m", "p"})
        self.assertFalse(self.lab.rio or self.lab.fleet.low)

    def test_admission_survivor(self):
        for mode, count in MODES.items():
            for alt in (False, True):
                with self.subTest(mode=mode, alternate=alt):
                    result = self.collect(mode, alt, admissions="p")
                    self.assertEqual(result["admission_trials"], 3)
                    self.assertIsNone(self.lab.armed)
                    self.assertFalse(any(cmd.startswith(("lab trace ", "lab droptrace "))
                                         for _, cmd in self.lab.commands))
                    for a, b, _ in schedule(alt):
                        path = self.root / f"session-{a}{b}.admit"
                        self.assertEqual(path.exists(), b == "p")
                        if b == "p":
                            self.assertEqual(path.stat().st_mode & 0o077, 0)
                            text = path.read_text()
                            self.assertIn(f"x_id={_wire['IDENT']} x_payload=8 x={(1<<count)-(1<<10):016x}", text)
                            self.assertIn(f"y_id={_wire['IDENT'] + 2} y_payload=8 y=000000000000000f"
                                          if mode == "staged" else "y_id=0 y_payload=0 y=0000000000000000", text)
                    self.assertNotIn("x_id=", json.dumps(result))

    def test_admission_cleanup(self):
        for fault, error, ends, stopped in (
                ("admit_refused", ValueError, 0, False),
                ("admit_timeout", TimeoutError, 1, False),
                ("other_hang", ValueError, 1, False),
                ("end_timeout", TimeoutError, 2, True),
                ("admit_conflict", ValueError, 1, True)):
            with self.subTest(fault=fault):
                with self.assertRaises(error):
                    self.collect(fault=fault, admissions=BOARDS)
                commands = [(k, cmd) for k, cmd in self.lab.commands if cmd.startswith("lab admittrace ")]
                self.assertEqual(commands, [("p", "lab admittrace fd11::1 fd22::2 fd22::1")]
                                 + [("p", "lab admittrace end")] * ends)
                self.assertIsNone(self.lab.armed)
                self.assertFalse(self.lab.traces)
                self.assertFalse((self.root / "session-mp.admit").exists())
                self.assertEqual(self.lab.departures, ["m"] if stopped else [])
                self.assertEqual(self.lab.fleet.enabled, set("mp"))
                self.assertFalse(self.lab.fleet.low)
                self.assertEqual(self.lab.custom, {"p"})

    def test_combined_traces(self):
        for mode, count in MODES.items():
            with self.subTest(mode=mode):
                result = self.collect(mode, admissions=BOARDS)
                self.assertEqual(result["admission_trials"], 12)
                self.assertEqual(result["path_trials"], 12)
                self.assertFalse(self.lab.traces)
                self.assertIsNone(self.lab.armed)
                for suffix in ("peer", "second", "drop"):
                    paths = list(self.root.glob(f"session-*.{suffix}"))
                    self.assertEqual(len(paths), 0 if suffix == "second" and mode == "immediate" else 12)
                    for path in paths:
                        self.assertEqual(path.stat().st_mode & 0o077, 0)
                        if suffix == "drop":
                            self.assertIn("rejected=0000000000000000 first_seq=0 first_us=0", path.read_text())
                        else:
                            mask = (1 << count) - 1 if suffix == "peer" else 15
                            ident = _wire["IDENT"] + (2 if suffix == "second" else 0)
                            self.assertIn(f"id={ident} payload=8 rx={mask:016x} ok={mask:016x}", path.read_text())

    def test_combined_requires_all_markers(self):
        result = self.collect(fault="legacy_drop", admissions=BOARDS, returns=BOARDS)
        self.assertEqual(result["admission_trials"], 12)
        self.assertEqual(result["path_trials"], 0)
        self.assertEqual(result["return_trials"], 0)
        self.assertFalse(any(cmd.startswith(("lab trace ", "lab droptrace ", "lab returntrace "))
                             for _, cmd in self.lab.commands))

    def test_return_trace(self):
        for mode, count in MODES.items():
            with self.subTest(mode=mode):
                result = self.collect(mode, admissions=BOARDS, returns="sp")
                self.assertEqual(result["return_trials"], 6)
                self.assertEqual(result["path_trials"], 12)
                for a, b, c in schedule(True):
                    path = self.root / f"session-{a}{b}.return"
                    self.assertEqual(path.exists(), b in "sp")
                    if b in "sp":
                        self.assertEqual(path.stat().st_mode & 0o077, 0)
                        rows = path.read_text().splitlines()
                        self.assertEqual(len(rows), 2)
                        self.assertEqual(rows[0], "return_trace=armed")
                        mask = ((1 << count) - 1) & ~0x3ff
                        self.assertIn(f"id={_wire['IDENT']} payload=8 seen={mask:016x} "
                                      f"admitted={mask:016x} accepted={mask:016x}", rows[1])
                self.assertFalse(self.lab.traces)
                self.assertIsNone(self.lab.armed)

    def test_return_cleanup(self):
        for fault, error, ends, stopped in (
                ("return_refused", ValueError, 0, False), ("return_timeout", TimeoutError, 1, False),
                ("peer_timeout", TimeoutError, 1, False), ("return_end_timeout", TimeoutError, 2, True),
                ("return_end_blank", ValueError, 2, True), ("return_ack_blank", ValueError, 2, True),
                ("return_end_refused", ValueError, 1, True),
                ("return_conflict", ValueError, 1, True), ("return_end_lost", TimeoutError, 2, True)):
            with self.subTest(fault=fault):
                with self.assertRaises(error):
                    self.collect(fault=fault, admissions=BOARDS, returns=BOARDS)
                commands = [cmd for k, cmd in self.lab.commands if k == "p" and
                            cmd.startswith(("lab returntrace ", "lab admittrace "))]
                self.assertEqual(commands, ["lab admittrace fd11::1 fd22::2 fd22::1",
                                            "lab returntrace fd11::1 fd22::2"] +
                                 ["lab returntrace end"] * ends + ["lab admittrace end"])
                self.assertIsNone(self.lab.armed)
                still_armed = fault in ("return_end_lost", "return_end_refused")
                self.assertEqual(set(self.lab.traces), {"p"} if still_armed else set())
                self.assertFalse((self.root / "session-mp.return").exists())
                self.assertEqual(self.lab.departures, ["m"] if stopped else [])
                self.assertEqual(self.lab.fleet.enabled, set("mp"))
                self.assertFalse(self.lab.fleet.low)
                self.assertEqual(self.lab.custom, {"p"})
                runner = (self.root / "runner.txt").read_text().splitlines()
                uncertain = still_armed or fault == "return_ack_blank"
                self.assertEqual("trace cleanup unconfirmed p returntrace" in runner, uncertain)
                self.assertEqual(runner[-1], f"restored {not uncertain}")

    def test_combined_cleanup(self):
        for kind in ("peer", "drop"):
            for fault, error, stopped in (("refused", ValueError, False), ("timeout", TimeoutError, False),
                                          ("end_timeout", TimeoutError, True), ("conflict", ValueError, True)):
                with self.subTest(kind=kind, fault=fault):
                    with self.assertRaises(error):
                        self.collect(fault=f"{kind}_{fault}", admissions=BOARDS)
                    cmd = "lab trace end" if kind == "peer" else "lab droptrace end"
                    ends = sum(command == cmd for _, command in self.lab.commands)
                    expected = 2 if kind == "peer" and stopped else 1
                    self.assertEqual(ends, 0 if fault == "refused" else expected + (fault == "end_timeout"))
                    self.assertFalse(self.lab.traces)
                    self.assertIsNone(self.lab.armed)
                    self.assertEqual(self.lab.departures, ["m"] if stopped else [])
                    self.assertEqual(self.lab.fleet.enabled, set("mp"))
                    self.assertFalse(self.lab.fleet.low)
                    self.assertEqual(self.lab.custom, {"p"})
                    self.assertEqual(self.lab.restorations, ["fd22::1", "fd22::2"])

    def test_uncertain_peer_cleanup(self):
        for fault in ("second_end_lost", "second_ack_lost", "peer_end_timeout"):
            with self.subTest(fault=fault):
                with self.assertRaises(TimeoutError):
                    self.collect(fault=fault, admissions=BOARDS)
                self.assertEqual(self.lab.commands.count(("s", "lab trace end")), 2)
                self.assertEqual(set(self.lab.traces), {"s"} if fault == "second_end_lost" else set())
                self.assertIsNone(self.lab.armed)
                self.assertEqual(self.lab.departures, ["m"])
                self.assertEqual(self.lab.fleet.enabled, set("mp"))
                self.assertEqual(self.lab.custom, {"p"})
                self.assertFalse(self.lab.fleet.low)
                self.assertEqual(self.lab.restorations, ["fd22::1", "fd22::2"])
                self.assertFalse((self.root / "session-mp.admit").exists())
                runner = (self.root / "runner.txt").read_text().splitlines()
                # A generic refusal on retry cannot prove the first close ran.
                confirmed = fault == "peer_end_timeout"
                self.assertEqual(runner[-1], f"restored {confirmed}")
                self.assertEqual("trace cleanup unconfirmed s trace" in runner, not confirmed)

    def test_uncertain_peer_cleanup_and_failed_restoration(self):
        with self.assertRaisesRegex(ValueError, "invalid handoff preflight"):
            self.collect(fault="second_end_and_restore_loss", admissions=BOARDS)
        self.assertEqual(set(self.lab.traces), {"s"})
        self.assertIsNone(self.lab.armed)
        self.assertEqual(self.lab.fleet.enabled, set("mp"))
        self.assertFalse(self.lab.fleet.low)
        self.assertEqual(self.lab.restorations, ["fd22::1"])
        runner = (self.root / "runner.txt").read_text().splitlines()
        self.assertEqual(runner[-2:], ["trace cleanup unconfirmed s trace", "restored False"])

    def test_full_rotation(self):
        for mode, count in MODES.items():
            for alt in (True, False):
                with self.subTest(mode=mode, alternate=alt):
                    result = self.collect(mode, alt)
                    self.assertEqual(result["totals"]["received"], 12 * count)
                    self.assertEqual(result["local_withdrawals"], 12)
                    expected = [f"fd22::{'swmp'.index(c) + 1}" for _, _, c in schedule(not alt)]
                    self.assertEqual(self.lab.other_targets, expected if mode == "staged" else [])
                    self.assertEqual(self.lab.after_targets, self.lab.other_targets)
                    self.assertFalse(self.lab.other_active)
                    self.assertEqual(self.lab.health_reads, dict.fromkeys(BOARDS, 2))
                    for i, (k, command) in enumerate(self.lab.commands):
                        if command == "lab health":
                            self.assertEqual(self.lab.commands[i-1], (k, "ot ipaddr -v"))
                            self.assertEqual(self.lab.commands[i+1], (k, "lab status"))
                    self.assertEqual(result["radio_health"]["p4"]["usb_intervals_observed"], 1)
                    for side in ("before", "after"):
                        path = self.root / side / "p.health"
                        self.assertIn("usb_ready=1", path.read_text())
                        self.assertEqual(path.stat().st_mode & 0o077, 0)
                    self.assertEqual(set(result["restored_transit"]), {"s", "w"})
                    self.assertEqual(self.lab.departures, [a for a, b, c in schedule(alt)])
                    self.assertEqual(self.lab.fleet.enabled, set("mp"))
                    self.assertFalse(self.lab.fleet.low)
                    self.assertEqual(self.lab.custom, {"p"})
                    self.assertEqual((self.root / "peers.json").stat().st_mode & 0o077, 0)
                    self.assertTrue((self.root / "restored.large").exists())
                    self.assertTrue((self.root / "restored-w.large").exists())
                    self.assertEqual(self.lab.restorations, ["fd22::1", "fd22::2"])

    def test_changed_boot_during_handoff(self):
        result = self.collect(boot_ids=BOARDS)
        for label in BOARDS:
            key = "p4" if label == "p" else "uart"
            value = "swmp".index(label) + 1
            for side in ("before", "after"):
                text = (self.root / side / f"{label}.log").read_text()
                self.assertEqual(text.count(f"partition=17\n{key}_boot_id={value:016x}\n"), 2)
            self.assertNotIn(f"{value:016x}", json.dumps(result))
        # Preserve the firmware, topology, health clock and counters. Only
        # a new boot identity exposes the simulated restart.
        for k in BOARDS:
            with self.subTest(board=k):
                with self.assertRaises(ValueError):
                    self.collect(fault="reboot_" + k, boot_ids=BOARDS)
                self.assertTrue(self.lab.departures)

    def test_radio_faults_during_pass(self):
        for fault in HEALTH_FAULTS:
            with self.subTest(fault=fault):
                with self.assertRaises(ValueError):
                    self.collect(fault=fault)
                self.assertEqual(len(self.lab.departures), 12)
                self.assertEqual(self.lab.fleet.enabled, set("mp"))
                self.assertEqual(self.lab.custom, {"p"})

    def test_echo_history(self):
        report = self.collect(boot_ids=BOARDS, histories=BOARDS, fault="new_history")
        for health in report["radio_health"].values():
            self.assertEqual(health["echo_history_samples"], 2)
        self.assertNotIn("ffff0000", json.dumps(report))
        self.assertNotIn("00350000", json.dumps(report))
        self.collect(boot_ids=BOARDS, histories=BOARDS, fault="new_history", timed=False)
        for fault in ("changed_time", "changed_reply_time"):
            with self.subTest(fault=fault), self.assertRaisesRegex(ValueError, "echo timestamps changed"):
                self.collect(boot_ids=BOARDS, histories=BOARDS, fault=fault)
        with self.assertRaisesRegex(ValueError, "echo history disagrees"):
            self.collect(boot_ids=BOARDS, histories=BOARDS, fault="no_times")
        self.assertFalse(self.lab.departures)
        for fault in ("changed_history", "reset_history"):
            with self.subTest(fault=fault), self.assertRaisesRegex(ValueError, "echo (history changed|counter decreased)"):
                self.collect(boot_ids=BOARDS, histories=BOARDS, fault=fault)
            self.assertEqual(self.lab.fleet.enabled, set("mp"))
            self.assertEqual(self.lab.custom, {"p"})
        with self.assertRaisesRegex(ValueError, "echo history disagrees"):
            self.collect(boot_ids=BOARDS, histories=BOARDS, fault="no_history")
        self.assertFalse(self.lab.departures)
        self.assertFalse(any(cmd.startswith(("ot br routeprf ", "ot br rioprf ", "ot br omrconfig ",
                                             "lab auto", "lab stop")) for _, cmd in self.lab.commands))

    def test_router_history(self):
        self.collect(boot_ids=BOARDS, histories=BOARDS, router_logs=BOARDS)
        for fault in ("missing_router", "changed_router"):
            with self.subTest(fault=fault), self.assertRaisesRegex(ValueError, "router event"):
                self.collect(boot_ids=BOARDS, histories=BOARDS, router_logs=BOARDS, fault=fault)

    def test_echo_outcomes(self):
        options = dict(boot_ids=BOARDS, histories=BOARDS, router_logs=BOARDS, outcomes=BOARDS)
        self.collect(**options)
        for fault in ("missing_outcomes", "changed_outcomes"):
            with self.subTest(fault=fault), self.assertRaisesRegex(ValueError, "echo outcome"):
                self.collect(fault=fault, **options)

    def test_mac_error_coverage(self):
        report = self.collect(extended="smp", fault="unavailable_mac")
        health = report["radio_health"]
        self.assertEqual(health["p4"]["mac_errors"], dict(mac_unknown=1, mac_sec=2))
        self.assertIsNone(health["mp10"]["mac_errors"])
        self.assertEqual(health["s3"]["mac_errors"], dict(mac_unknown=0, mac_sec=0))
        self.assertIsNone(health["waveshare"]["mac_errors"])
        for fault, extended in (("missing_mac", "m"), ("unexpected_mac", "")):
            with self.subTest(fault=fault):
                with self.assertRaisesRegex(ValueError, "MAC"):
                    self.collect(extended=extended, fault=fault)
                self.assertFalse(self.lab.departures)
                self.assertFalse(any(cmd == "lab stop" for _, cmd in self.lab.commands))

    def test_initial_usb_fault_prevents_mutation(self):
        with self.assertRaises(ValueError):
            self.collect(fault="usb_not_ready")
        self.assertEqual(self.lab.health_reads["p"], 1)
        self.assertEqual(self.lab.departures, [])
        self.assertFalse(any(cmd.startswith(("ot br routeprf ", "ot br rioprf ", "ot br omrconfig ",
                                             "lab auto", "lab stop")) for _, cmd in self.lab.commands))

    def test_legacy_health_has_unknown_usb_coverage(self):
        result = self.collect(fault="legacy_health")
        self.assertEqual(result["radio_health"]["p4"]["usb_intervals_observed"], 0)
        for board in BOARDS.values():
            self.assertEqual(result["radio_health"][board]["rcp_intervals_observed"], 0)

    def test_health_replay(self):
        original = self.collect()
        summary = self.root / "runner.txt"

        def replay():
            return review(summary, self.root / "session", "staged", alternate=True,
                          peer_map=self.root / "peers.json", builds=self.root.parent)

        self.assertEqual(replay()["radio_health"], original["radio_health"])
        path = self.root / "after/p.health"
        saved = path.read_text()
        for change in ("", saved.replace("usb_errors=0", "usb_errors=1"),
                       saved.replace("mle_detached=0", "mle_detached=1"),
                       saved.replace(self.lab.elfs["p"], self.lab.elfs["s"]),
                       saved.replace("usb_ready=1", "usb_ready=0"),
                       saved + "UART RCP reset failed.\n",
                       (self.root / "before/p.health").read_text()):
            path.write_text(change)
            with self.assertRaises(ValueError):
                replay()
        # IP errors during planned withdrawals remain visible in the result.
        path.write_text(saved.replace("ip_tx_err=0", "ip_tx_err=2"))
        self.assertEqual(replay()["radio_health"]["p4"]["ip_errors"], {"ip_tx_err": 2, "ip_rx_err": 0})
        path.write_text(saved)
        summary.write_text(summary.read_text().replace("transit sw radio swmp", "transit sw"))
        with self.assertRaisesRegex(ValueError, "marker"):
            replay()

    def test_local_withdrawal_receipts(self):
        self.collect()
        summary = self.root / "runner.txt"
        path = self.root / "withdrawals.txt"

        def replay():
            return review(summary, self.root / "session", "staged", alternate=True,
                          peer_map=self.root / "peers.json")["local_withdrawals"]

        saved = path.read_text()
        rows = saved.splitlines(keepends=True)
        self.assertEqual(len(rows), 12)
        for change in ("", saved[:-1], "".join(rows[1:]), saved + rows[0],
                       "".join([rows[1], rows[0], *rows[2:]]),
                       saved.replace("withdrawal_ra=sent", "withdrawal_ra=output_failed", 1),
                       saved.replace("cleanup=ok", "cleanup=failed", 1),
                       saved.replace("cleanup=ok", "cleanup=ok', 'withdrawal_ra=sent cleanup=ok", 1)):
            path.write_text(change)
            with self.subTest(change=change[:64]), self.assertRaisesRegex(ValueError, "withdrawal"):
                replay()
        path.unlink()
        with self.assertRaisesRegex(ValueError, "withdrawal"):
            replay()
        copy = self.root / "copy.txt"
        copy.write_text(saved)
        path.symlink_to(copy)
        with self.assertRaisesRegex(ValueError, "withdrawal"):
            replay()
        path.unlink()

        # Older runner transcripts may lack receipts, but a supplied file
        # must agree with the same ordered rotation.
        summary.write_text(summary.read_text().replace("transit sw radio swmp", "transit sw"))
        for side in ("before", "after"):
            for label in BOARDS:
                (self.root / side / f"{label}.health").unlink()
        self.assertIsNone(replay())
        path.write_text(saved)
        self.assertEqual(replay(), 12)
        path.write_text(saved + "\n")
        with self.assertRaisesRegex(ValueError, "withdrawal"):
            replay()

    def test_incomplete_restoration(self):
        for fault in ("missing_requests", "missing_replies", "restore_denial", "wrong_ingress", "restore_loss",
                      "late_restore_s", "late_restore_w", "new_source"):
            with self.subTest(fault=fault):
                with self.assertRaises(ValueError):
                    self.collect(fault=fault)
                self.assertEqual(len(self.lab.departures), 12)
                self.assertEqual(self.lab.fleet.enabled, set("mp"))
                self.assertNotIn("restored True", (self.root / "runner.txt").read_text())
                reached_second = fault in ("missing_replies", "restore_loss", "late_restore_w")
                expected = ["fd22::1", "fd22::2"] if reached_second else ["fd22::1"]
                self.assertEqual(self.lab.restorations, expected)

    def test_off_link_source_aborts_before_withdrawal(self):
        with self.assertRaisesRegex(ValueError, "unexpected wired source"):
            self.collect(fault="off_link")
        self.assertEqual(self.lab.departures, [])
        self.assertEqual(self.lab.fleet.enabled, set("mp"))

    def test_stale_initial_evidence_never_changes_the_pair(self):
        for mode in MODES:
            for fault in ("small_source", "stale_large", "overlap_large", "early_reset", "early_late"):
                with self.subTest(mode=mode, fault=fault):
                    with self.assertRaises(ValueError):
                        self.collect(mode=mode, fault=fault)
                    self.assertEqual(self.lab.departures, [])
                    self.assertFalse(any(cmd.endswith("prf low") for _, cmd in self.lab.commands))
                    self.assertEqual(self.lab.fleet.enabled, set("mp"))

    def test_live_clock_tolerance(self):
        # The read may finish later than the nominal guard slot. Use
        # elapsed time, including across a midnight rollover.
        stream = capture(8, 43196, [40]*8 + [250]).split("\n\n")[0] + "\n"
        initial_guard(stream, "fd02::2", observed_us=8_400_000)
        initial_guard(stream, "fd02::2", observed_us=8_245_000)
        with self.assertRaisesRegex(ValueError, "future ping event"):
            initial_guard(stream, "fd02::2", observed_us=8_244_999)

    def test_live_primary_evidence(self):
        for mode in MODES:
            cases = [("future_8", "future ping event")]
            if mode == "staged":
                cases += [("future_22", "future ping event"), ("truncated_guard", "ping log changed"),
                          ("changed_guard", "ping log changed")]
            for fault, reason in cases:
                with self.subTest(mode=mode, fault=fault):
                    with self.assertRaisesRegex(ValueError, reason):
                        self.collect(mode=mode, fault=fault)
                    self.assertEqual(self.lab.departures, [])
                    self.assertEqual(self.lab.fleet.enabled, set("mp"))
                    self.assertFalse(self.lab.fleet.low)
            with self.subTest(mode=mode, fault="changed_final"):
                with self.assertRaisesRegex(ValueError, "ping log changed"):
                    self.collect(mode=mode, fault="changed_final")
                self.assertEqual(self.lab.departures, ["m"])
                self.assertEqual(self.lab.fleet.enabled, set("mp"))

    def test_withdrawal_flush_rechecks_deadline_and_ping(self):
        from unittest.mock import patch

        for mode in MODES:
            for fault in ("deadline", "exit"):
                with self.subTest(mode=mode, fault=fault):
                    def flush_event(*fields, **kwargs):
                        print(*fields, **kwargs)
                        if fields[1:3] == ("withdraw", "m"):
                            self.assertTrue(kwargs["flush"])
                            if fault == "deadline":
                                self.lab.t = self.lab.start + (25 if mode == "staged" else 9)
                            else:
                                self.lab.poll = lambda: 0

                    with patch("handoff_trial.print", flush_event), self.assertRaisesRegex(
                            ValueError, "unsafe withdrawal after log flush"):
                        self.collect(mode=mode)
                    self.assertFalse(any(cmd == "lab stop" for _, cmd in self.lab.commands))
                    self.assertEqual(self.lab.fleet.enabled, set("mp"))
                    self.assertFalse(self.lab.fleet.low)
                    if mode == "staged":
                        for key in ("routeprf", "rioprf"):
                            self.assertIn(("m", f"ot br {key} clear"), self.lab.commands)

    def test_abort_before_withdrawal(self):
        for fault in ("loss", "slow", "dead", "console", "denial", "staged_source"):
            with self.subTest(fault=fault):
                with self.assertRaises((ValueError, TimeoutError)):
                    self.collect(fault=fault)
                self.assertEqual(self.lab.departures, [])
                self.assertFalse(self.lab.fleet.low)
                self.assertEqual(self.lab.fleet.enabled, set("mp"))
                for key in ("routeprf", "rioprf"):
                    self.assertIn(("m", f"ot br {key} clear"), self.lab.commands)

    def test_secondary_abort_before_withdrawal(self):
        cases = {"other_initial": "second peer route unavailable",
                 "other_source": "incomplete or misdirected second peer",
                 "other_hang": "second peer ping failed or still running",
                 "other_changed": "second peer ping log changed",
                 "other_future": "second peer ping outside process window",
                 "other_short_window": "second peer ping outside process window",
                 "other_exit": "second peer ping failed or still running",
                 "other_loss": "incomplete or misdirected second peer",
                 "other_route": "unsafe staged withdrawal",
                 "other_missing": "missing paired traffic during second peer probes"}
        for fault, reason in cases.items():
            with self.subTest(fault=fault):
                with self.assertRaisesRegex(ValueError, reason):
                    self.collect(fault=fault)
                self.assertEqual(self.lab.other_targets, [] if fault == "other_initial" else ["fd22::1"])
                self.assertFalse(self.lab.other_active)
                self.assertIsNone(self.lab.start)
                self.assertFalse(any(cmd == "lab stop" for _, cmd in self.lab.commands))
                self.assertFalse(self.lab.fleet.low)
                self.assertEqual(self.lab.fleet.enabled, set("mp"))
                self.assertEqual(self.lab.restorations, ["fd22::1", "fd22::2"])

    def test_failed_second_peer_after_stop_restores_pair(self):
        for fault in ("other_changed_final", "after_route", "after_drift", "after_source", "after_loss",
                      "after_requests", "after_replies", "after_denial", "after_partition"):
            with self.subTest(fault=fault):
                with self.assertRaises(ValueError):
                    self.collect(fault=fault)
                self.assertEqual(self.lab.departures, ["m"])
                self.assertEqual(self.lab.after_targets, [] if fault in ("other_changed_final", "after_route")
                                 else ["fd22::1"])
                self.assertEqual(self.lab.fleet.enabled, set("mp"))
                self.assertFalse(self.lab.fleet.low)
                self.assertEqual(self.lab.custom, {"p"})
                self.assertEqual(self.lab.restorations, ["fd22::1", "fd22::2"])
                runner = (self.root / "runner.txt").read_text()
                self.assertEqual(runner.count(" arming"), 1)
                self.assertIn("restored True", runner)

    def test_failed_primary_tail_after_stop_restores_pair(self):
        for fault in ("primary_tail_loss", "primary_tail_late"):
            with self.subTest(fault=fault):
                with self.assertRaisesRegex(ValueError, "primary recovery"):
                    self.collect(fault=fault)
                self.assertEqual(self.lab.departures, ["m"])
                self.assertEqual(self.lab.fleet.enabled, set("mp"))
                self.assertFalse(self.lab.fleet.low)
                self.assertEqual(self.lab.restorations, ["fd22::1", "fd22::2"])

    def test_lagging_non_target_aborts_staged_withdrawal(self):
        self.retry_after_rollback(reboot=False)

    def test_retry_after_survivor_reboot_requires_a_fresh_baseline(self):
        self.retry_after_rollback(reboot=True)

    def retry_after_rollback(self, *, reboot):
        lab = Lab("staged", False)
        lab.boot_ids = set(BOARDS)
        # The first attempt consumes just the MP10 -> P4 edge. A new
        # invocation must start its own full rotation on the same simulated lab.
        edges = schedule(False)
        lab.edges = iter([edges[0], *edges])
        stale = []
        restarted = False

        def exchange(board, command):
            answer = lab.exchange(board, command)
            if restarted and board == "p" and command == "lab status":
                # Change only the boot witness. Routes, uptime and nonzero
                # counters still look continuous across the two attempts.
                return answer.replace("p4_boot_id=0000000000000004", "p4_boot_id=0000000000000014")
            if not stale and board == "w" and command == "ot netdata show" and lab.fleet.low == {"m"}:
                # Only Waveshare missed the demotion. Keep the current OMR
                # publishers, identities and P4's medium route intact.
                self.assertIn("fc00::/7 sa low 0c00", answer)
                stale.append(lab.t - lab.start)
                return answer.replace("fc00::/7 sa low 0c00", "fc00::/7 sa med 0c00")
            return answer

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "session"
        builds = lab.builds(root.parent)

        def attempt(path, *, prior_health=()):
            return run(path, "staged", alternate=False, exchange=exchange, host=lab, clock=lab,
                       builds=builds, preflight=lambda: True, prior_health=prior_health)

        with self.subTest(attempt="cancel"):
            with self.assertRaisesRegex(ValueError, "inconsistent handoff topology"):
                attempt(root)
            self.assertEqual(len(stale), 1)
            self.assertTrue(22 <= stale[0] < 25)
            # Both echo streams and survivor counters alone would pass.
            polls = []
            for line in (root / "session-mp.log").read_text().splitlines():
                elapsed, gateway, *values = line.split()
                if gateway != "steer":
                    polls.append((float(elapsed), gateway, *map(int, values)))
            guard(polls, (root / "session-mp.ping").read_text(), "fd22::1", "p",
                  preflight=scan((root / "session-mp.large").read_text(), 1232, preflight=True),
                  secondary=((root / "session-mp.other").read_text(), "fd22::2"))
            self.assertEqual((root / "withdrawals.txt").read_text(), "")
            self.assertEqual(list(root.glob("session-*.log")), [root / "session-mp.log"])
            self.assertIn("restored True", (root / "runner.txt").read_text())
        self.assertFalse(any(command == "lab stop" for _, command in lab.commands))
        for key in ("routeprf", "rioprf"):
            self.assertLess(lab.commands.index(("m", f"ot br {key} low")),
                            lab.commands.index(("m", f"ot br {key} clear")))
        self.assertFalse(lab.fleet.low)
        self.assertEqual(lab.fleet.enabled, set("mp"))
        self.assertEqual(lab.restorations, ["fd22::1", "fd22::2"])

        retry = root.parent / "retry"
        baseline = lab.fleet.counts["p"]
        self.assertGreater(min(baseline[:2]), 0)
        # A cancelled pass preserves its opening health samples only.
        prior = (root / "before",)
        if reboot:
            restarted = True
            start = len(lab.commands)
            with self.assertRaisesRegex(ValueError, "p4: handoff identity changed"):
                attempt(root.parent / "continuity", prior_health=prior)
            self.assertFalse(any(command == "lab stop" or command.endswith((" low", " high"))
                                 for _, command in lab.commands[start:]))
            self.assertEqual(lab.fleet.counts["p"], baseline)
            # A separate attempt can establish its own post-reboot baseline.
            prior = ()
        result = attempt(retry, prior_health=prior)
        first = (retry / "session-mp.log").read_text().splitlines()[0].split()
        self.assertEqual(tuple(map(int, first[2:])), baseline)
        self.assertEqual(result["local_withdrawals"], 12)
        self.assertEqual(result["totals"]["received"], 12 * MODES["staged"])
        self.assertEqual(lab.departures, [a for a, _, _ in edges])
        self.assertEqual(lab.fleet.enabled, set("mp"))
        self.assertFalse(lab.fleet.low)
        self.assertEqual(lab.restorations, ["fd22::1", "fd22::2"] * 2)
        self.assertEqual((root / "withdrawals.txt").read_text(), "")

    def test_failed_spare_steering_requires_clear_in_every_view(self):
        # The third edge demotes Waveshare. A later overlap check on MP10
        # and P4 alone can miss stale low preference on this extra publisher.
        cases = ((False, "persistent"), (False, "stable"), (True, "persistent"),
                 (True, "stable"), (True, "relapse"), (True, "too_late"), (True, "split"))
        for delayed, outcome in cases:
            with tempfile.TemporaryDirectory() as tmp, self.subTest(delayed=delayed, outcome=outcome):
                lab = Lab("staged", False)
                root = Path(tmp) / "session"
                reads = []

                def exchange(board, command):
                    if reads and (command == "lab stop" or command.endswith("prf low")):
                        self.assertGreaterEqual(lab.t - reads[0], 299)
                    answer = lab.exchange(board, command)
                    if board == "w" and command == "ot br rioprf low" and lab.start is not None:
                        raise TimeoutError("lost steering acknowledgement")
                    if (board == "p" and command == "ot netdata show" and
                            ("w", "ot br rioprf clear") in lab.commands and "w" in lab.fleet.enabled
                            and "w" not in lab.fleet.low):
                        self.assertIn("fc00::/7 sa med 0800", answer)
                        # The first snapshot takes half a second on the console.
                        if not reads:
                            lab.t += .5
                        reads.append(lab.t)
                        elapsed = reads[-1] - reads[0]
                        if delayed and elapsed < 30:
                            return answer
                        # A transient clean view at 300 s must not authorize
                        # a fresh demotion if low returns at the next poll.
                        until = {"too_late": 315, "split": 270}.get(outcome, 299)
                        if (outcome == "persistent" or elapsed < until or
                                (outcome == "relapse" and elapsed >= 315) or
                                (outcome == "split" and elapsed == 300)):
                            return answer.replace("fc00::/7 sa med 0800", "fc00::/7 sa low 0800")
                    return answer

                unresolved = outcome != "stable"
                error = ValueError if unresolved else TimeoutError
                reason = "unconfirmed staged rollback" if unresolved else "lost steering acknowledgement"
                with self.assertRaisesRegex(error, reason):
                    run(root, "staged", alternate=False, exchange=exchange, host=lab, clock=lab,
                        builds=lab.builds(root.parent), preflight=lambda: True)
                self.assertEqual(lab.departures, ["m", "p"])
                self.assertFalse(lab.fleet.low)
                self.assertGreaterEqual(len(reads), 2)
                if delayed or not unresolved:
                    first = 0 if delayed else next(i for i, t in enumerate(reads) if t - reads[0] >= 299)
                    self.assertEqual(reads[first+1] - reads[first], 30)
                    self.assertEqual(sum(b - a >= 30 for a, b in zip(reads, reads[1:])), 1)
                if delayed:
                    self.assertEqual([t - reads[0] for t in reads[19:22]], [300, 315, 330])
                runner = (root / "runner.txt").read_text()
                if unresolved:
                    self.assertEqual(len(reads), (2 if delayed else 11) + 20)
                    self.assertGreaterEqual(reads[-1] - reads[0], 300)
                    self.assertEqual(lab.fleet.enabled, set("ws"))
                    cleared = lab.commands.index(("w", "ot br rioprf clear"))
                    self.assertFalse(any(cmd == "lab stop" or cmd.endswith("prf low")
                                         for _, cmd in lab.commands[cleared+1:]))
                    self.assertNotIn("restored True", runner)
                else:
                    self.assertEqual(lab.fleet.enabled, set("mp"))
                    self.assertIn("restored True", runner)

    def test_rollback_rechecks_local_routes_before_retiring_spares(self):
        for board in "ws":
            for query in ("ot br routeprf", "ot br rioprf", "ot netdata show local", "ot br onlinkprefix favored",
                          "ot br omrprefix favored"):
                with tempfile.TemporaryDirectory() as tmp, self.subTest(board=board, query=query):
                    lab = Lab("staged", False)
                    root = Path(tmp) / "session"
                    reads = []
                    rollback = False

                    def exchange(key, command):
                        nonlocal rollback
                        answer = lab.exchange(key, command)
                        if key == "w" and command == "ot br rioprf low" and lab.start is not None:
                            rollback = True
                            raise TimeoutError("lost steering acknowledgement")
                        if rollback and (key, command) == (board, query):
                            reads.append(lab.t)
                            if len(reads) == 2:
                                return answer.replace("med", "low").replace("fd11::/64", "::/0").replace("fd22", "fd33")
                        return answer

                    with self.assertRaisesRegex(ValueError, "unconfirmed staged rollback"):
                        run(root, "staged", alternate=False, exchange=exchange, host=lab, clock=lab,
                            builds=lab.builds(root.parent), preflight=lambda: True)
                    self.assertEqual(len(reads), 2)
                    self.assertGreaterEqual(reads[1] - reads[0], 30)
                    self.assertEqual(lab.departures, ["m", "p"])
                    self.assertEqual(lab.fleet.enabled, set("ws"))
                    self.assertFalse(lab.fleet.low)

    def test_failed_local_cleanup(self):
        with self.assertRaisesRegex(ValueError, "incomplete local withdrawal"):
            self.collect(fault="withdrawal")
        self.assertEqual(self.lab.departures, ["m"])
        self.assertEqual(self.lab.fleet.enabled, set("mp"))
        self.assertIn("output_failed", (self.root / "withdrawals.txt").read_text())

    def test_spare_startup(self):
        for fault in ("ignored", "timeout", "arm", "reset"):
            with self.subTest(fault=fault):
                with self.assertRaises((ValueError, TimeoutError)):
                    self.collect(fault=fault)
                self.assertEqual(self.lab.departures, ["m"])
                self.assertEqual(self.lab.fleet.enabled, set("mp"))
                self.assertEqual(self.lab.custom, {"p"})
                if fault in ("ignored", "timeout"):
                    self.assertNotIn(("w", "lab auto"), self.lab.commands)

    def test_candidate_required_before_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lab = Lab("staged", True)
            lab.builds(root)
            rows, publish = prepare_report(root, lab)

            def attempt(pin, btmf=True):
                return run(root / "pass", "staged", alternate=True, exchange=lab.exchange,
                           preflight=lambda: True, host=lab, clock=lab, builds=root, btmf=btmf, report_sha256=pin)

            pin = publish()
            for bad, enabled in ((None, True), (pin, False), ("0"*64, True)):
                with self.assertRaises(ValueError):
                    attempt(bad, enabled)
            # Live boards and local files agree, but a different fleet was selected.
            for k, row in zip(BOARDS, rows):
                row["app_elf_sha256"] = "f"*64
                with self.assertRaisesRegex(ValueError, "selected fleet"):
                    attempt(publish())
                row["app_elf_sha256"] = lab.elfs[k]
            self.assertFalse(lab.commands)
            self.assertEqual(publish(), pin)
            lab.elfs["w"] = "b"*64
            with self.assertRaisesRegex(ValueError, "running board differs"):
                attempt(pin)
            self.assertTrue(lab.commands)
            self.assertFalse(any(cmd.startswith(("ot br ", "lab auto", "lab stop")) for _, cmd in lab.commands))

    def test_restart_before_first_campaign_poll(self):
        with tempfile.TemporaryDirectory() as tmp:
            lab = Lab("staged", False)
            lab.boot_ids = set(BOARDS)
            root = Path(tmp)
            lab.builds(root)
            _, publish = prepare_report(root, lab)
            pin = publish()
            saved = attachment_logs(root, lab)
            lab.commands.clear()
            for k, board in BOARDS.items():
                path = saved / (board + ".log")
                original = path.read_text()
                old = f"{'swmp'.index(k) + 1:016x}"
                path.write_text(original.replace("_boot_id=" + old, "_boot_id=00000000000000ff"))
                with self.subTest(board=board), self.assertRaisesRegex(ValueError, "since radio preflight"):
                    run_all(root / board, exchange=lab.exchange, preflight=lambda: True, host=lab,
                            clock=lab, builds=root, btmf=True, report_sha256=pin, status_dir=saved)
                path.write_text(original)
            self.assertFalse(lab.departures)
            self.assertFalse(any(cmd.startswith(("ot br ", "lab auto", "lab stop")) for _, cmd in lab.commands))

    def test_restart_between_campaign_and_pass_opening(self):
        for fault in ("changed", "missing", "idle", "requests", "replies", "denied"):
            for read_at in range(2, 8):
                with self.subTest(fault=fault, read_at=read_at), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    lab = Lab("immediate", False)
                    lab.boot_ids = set(BOARDS)
                    lab.fleet.counts["p"] = (5, 5, 5)
                    seen = 0

                    def exchange(k, cmd):
                        nonlocal seen
                        data = lab.exchange(k, cmd)
                        if k == "p" and cmd == "lab status":
                            seen += 1
                            if seen >= read_at:
                                tag = "p4_boot_id=0000000000000004\n"
                                if fault == "changed":
                                    return data.replace(tag, "p4_boot_id=0000000000000014\n")
                                if fault == "missing":
                                    return data.replace(tag, "")
                                if fault == "idle":
                                    lab.fleet.enabled.discard("p")
                                    return lab.exchange(k, cmd)
                                return data.replace(f"{fault}=5", f"{fault}=4")
                        return data

                    with self.assertRaisesRegex(ValueError, "during opening"):
                        run_all(root / "campaign", exchange=exchange, preflight=lambda: True,
                                host=lab, clock=lab, builds=lab.builds(root))
                    self.assertEqual(seen, read_at)
                    self.assertFalse(lab.departures)
                    changes = ("lab auto", "lab stop", "ot br routeprf ", "ot br rioprf ", "ot br omrconfig ")
                    self.assertFalse(any(cmd.startswith(changes) for _, cmd in lab.commands))

    def test_offline_receipt_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            Lab("staged", False).builds(root)
            cmd = [sys.executable, "-B", Path(__file__).resolve().parents[1] / "tools/handoff_trial.py",
                   "--build-root", root]
            self.assertIn("offline only", subprocess.check_output(cmd, text=True))
            (root / build_directory("p4") / "open_br_ping.elf").write_bytes(b"old")
            result = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("p4: missing withdrawal receipt support", result.stderr)

    def test_missing_withdrawal_receipt_before_owner_access(self):
        for board in BOARDS.values():
            with self.subTest(board=board), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                lab = Lab("staged", False)
                lab.builds(root)
                image = root / build_directory(board) / "open_br_ping.elf"
                image.write_bytes(image.read_bytes().replace(b" cleanup=%s", b""))
                with self.assertRaisesRegex(ValueError, f"{board}: missing withdrawal receipt support"):
                    run(root / "pass", "staged", alternate=False, exchange=lab.exchange,
                        preflight=lambda: self.fail("owner accessed"), host=lab, clock=lab, builds=root)
                self.assertFalse(lab.commands)
                self.assertFalse((root / "pass").exists())

    def test_build_mismatch(self):
        with self.assertRaisesRegex(ValueError, "does not match build"):
            self.collect(fault="mismatch")
        self.assertFalse(any(cmd.startswith(("ot br ", "lab auto", "lab stop"))
                             for _, cmd in self.lab.commands))

    def test_owner_preflight(self):
        with self.assertRaises(ValueError):
            self.collect(fault="unsafe")
        self.assertEqual(self.lab.commands, [])


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fleet"]:
        parser = argparse.ArgumentParser(allow_abbrev=False)
        parser.add_argument("--fleet", type=Path, required=True)
        parser.add_argument("--report-sha256")
        args = parser.parse_args()
        builds = args.fleet.resolve()
        pin = args.report_sha256
        if pin is None:
            pin = digest(builds / "build-fleet-qualification/report.json")
        else:
            qualified_candidate(builds, pin)
        with tempfile.TemporaryDirectory() as tmp:
            report = all_passes(Path(tmp), builds=builds, report_sha256=pin)
            assert report["candidate"]["report_sha256"] == pin
            assert review_campaign(Path(tmp) / "campaign", builds, btmf=True, report_sha256=pin) == report
            print("Simulated P4 USB intervals:", report["radio_health"]["p4"]["usb_intervals_observed"])
        print("PASS  retained BTMF fleet with 48 simulated handoffs and four verified restorations")
    else:
        unittest.main()
