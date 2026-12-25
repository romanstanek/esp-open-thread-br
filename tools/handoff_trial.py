"""Four-board handoff collector. Only the exclusive console owner may call run()."""
import argparse
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from ipaddress import IPv6Address, IPv6Network
import json
import os
from pathlib import Path
import re
import subprocess
import time

from endurance import BOOT_FAULT
from fleet_endurance import build_directory
from handoff_health import radio_health
from handoff_guard import guard, initial_guard, initial_polls
from handoff_peers import (BOARDS, admit_capable, boot_capable, path_capable, peer_build, qualified_candidate,
                           return_capable, snapshot as peer_snapshot, stable_peers)
from handoff_wire import check_path_traces, parse_admissions
from qualify import ROOT
from qualify_fleet import regular
from handoff_preflight import endpoints, scan, verify
from handoff_rotation import (MODES, RESTORE_FILES, check_timing, post_stop_probe, require,
                              restored_probe, review, schedule)
from handoff_topology import StaleDemotion, check_pair, ot as read_ot, parse_status, snapshot
from planned_handoff import PING, analyze


def private(path):
    return open(path, "x", opener=lambda p, flags: os.open(p, flags, 0o600))


def withdrawal_images(builds, btmf):
    """Bind receipt support to each ELF before any board can be stopped."""
    images = {}
    for label, board in BOARDS.items():
        directory = Path(builds).resolve() / build_directory(board, btmf)
        image = regular(directory, "open_br_ping.elf").read_bytes()
        require(b"withdrawal_ra=%s cleanup=%s\n\0" in image, f"{board}: missing withdrawal receipt support")
        images[label] = sha256(image).hexdigest()
    return images


class MacHost:
    def __init__(self, interface, hops):
        require(re.fullmatch(r"en[0-9]+", interface) and set(hops) == set("swmp"), "invalid host config")
        self.interface = interface
        self.labels = {IPv6Address(ip): k for k, ip in hops.items()}
        require(len(self.labels) == 4 and all(ip.is_link_local and not ip.scope_id for ip in self.labels),
                "expected four distinct unscoped link-local next hops")

    def gateway(self, target):
        raw = subprocess.check_output(["route", "-n", "get", "-inet6", target],
                                      text=True, timeout=2, stderr=subprocess.PIPE)
        # A default route through the same gateway can outlive the OMR.
        try:
            interface, hop = PING["parse_route"](raw, target)
        except (KeyError, ValueError):
            raise ValueError("missing or unusable peer route") from None
        require(interface == self.interface, "unexpected gateway scope")
        label = self.labels.get(IPv6Address(hop.partition("%")[0]))
        require(label, "unrecognized gateway")
        return label

    @contextmanager
    def ping(self, target, count, size, path):
        args = ["ping6", "--apple-time", "-n", "-B", self.interface, "-s", str(size), "-c", str(count), target]
        with private(path) as output, subprocess.Popen(args, stdout=output, stderr=subprocess.STDOUT) as proc:
            try:
                yield proc
                require(proc.wait(timeout=18) == 0, "ping failed")
            finally:
                if proc.poll() is None:
                    proc.kill()


def capture_peers(directory, exchange, baseline, prefix, builds, btmf, clock, *, health=True):
    directory.mkdir(mode=0o700)
    for k, board in BOARDS.items():
        elf, flags = peer_build(builds, board, btmf)
        require(elf == baseline[k].elf, "running board does not match build")
        require(bool(baseline[k].boot_id) == boot_capable(builds, board, btmf), "boot ID coverage mismatch")
        path = directory / (k + ".log")
        with private(path) as f:
            for cmd in ("lab status", "ot ipaddr -v", "lab status"):
                data = exchange(k, cmd)
                print(cmd, file=f)
                if cmd == "lab status":
                    status = parse_status(data)
                    require(status.router == baseline[k].router and status.enabled == baseline[k].enabled
                            and status.routes == baseline[k].routes, "unstable peer")
                    for line in data.splitlines():
                        if line.strip().startswith(("app_elf_sha256=", "host=", "thread_router ",
                                                    "uart_boot_id=", "p4_boot_id=")):
                            print(line.strip(), file=f)
                else:
                    print(data.strip(), file=f)
                    if not health:
                        continue
                    start = round(clock.monotonic() * 1e9)
                    reading = exchange(k, "lab health")
                    end = round(clock.monotonic() * 1e9)
                    with private(directory / (k + ".health")) as output:
                        print(f"monotonic_ns={start} {end}", file=output)
                        print("app_elf_sha256=" + elf, file=output)
                        print(reading.strip(), file=output)
        _, address, mesh = peer_snapshot(path.read_text(), elf, flags, prefix)
        require((address, mesh) == (baseline[k].address, baseline[k].mesh), "changed peer address")


def opening_reader(exchange, boots=None):
    """Check consecutive status reads before the first change of each pass."""
    last = {}

    def read(label, command):
        text = exchange(label, command)
        if command == "lab status":
            current = parse_status(text)
            if boots is not None:
                require(current.boot_id == boots[BOARDS[label]], "boot changed since radio preflight")
            if label in last:
                prior = last[label]
                require(current.router == prior.router and current.enabled == prior.enabled
                        and current.routes == prior.routes, "gateway or identity changed during opening")
                require(all(b >= a for a, b in zip(prior.counters, current.counters)),
                        "forwarding counter decreased during opening")
            last[label] = current
        return text

    return read


def run(directory, mode, *, alternate, exchange, preflight, host, clock=time, builds=ROOT, btmf=False,
        wired_source=None, prior_health=(), report_sha256=None, status_dir=None, _campaign=None):
    """Require an exclusive owner, no outstanding handoff traces, verified dataset,
    automatic preferences and known OMR policy.

    exchange(label, command) returns bounded, echo-free replies or raises.
    preflight() returns True only after checking these prerequisites on all four boards.
    """
    require(mode in MODES and type(alternate) is bool, "invalid rotation")
    require(btmf == (report_sha256 is not None), "select both btmf and a qualification digest")
    candidate = qualified_candidate(builds, report_sha256) if btmf else None
    images = withdrawal_images(builds, btmf)
    boots = None
    if status_dir is not None:
        from btmf_fleet import check_attachment
        require(candidate is not None, "radio preflight requires a qualified fleet")
        boots = check_attachment(Path(builds), Path(status_dir), candidate["app_elf_sha256"])
        require(all(boots.values()), "radio preflight continuity requires four boot IDs")
    root = Path(directory)
    root.mkdir(mode=0o700)
    require(preflight() is True, "owner preflight failed")
    opening = opening_reader(exchange, boots)
    if _campaign is not None:
        now = snapshot(opening)
        if not _campaign:
            _campaign.update(now)
        require(all(now[k].identity == _campaign[k].identity for k in BOARDS), "inconsistent handoff topology")
        check_pair(opening, "m", "p", _campaign)
    baseline = snapshot(opening)
    if _campaign is not None:
        require(all(baseline[k].identity == _campaign[k].identity for k in BOARDS), "inconsistent handoff topology")
    if candidate:
        require(all(baseline[k].elf == candidate["app_elf_sha256"][board] for k, board in BOARDS.items()),
                "running board differs from selected fleet")
    require(all(baseline[k].elf == images[k] for k in BOARDS), "running board does not match build")
    check_pair(opening, "m", "p", baseline)

    def check_preferences(reader):
        # Equal Thread Network Data and successful echoes can coexist
        # with a stale local route or Ethernet advertisement override.
        for label in ("m", "p"):
            for key in ("routeprf", "rioprf"):
                require(read_ot(reader, label, "ot br " + key) == ["med"],
                        f"unexpected {label} {key} preference")

    check_preferences(opening)
    peers = {k: v.address for k, v in baseline.items()}
    prefix = IPv6Network(peers["m"] + "/64", strict=False)
    mapping = root / "peers.json"
    capture_peers(root / "before", opening, baseline, prefix, builds, btmf, clock)
    radio_health([*prior_health, root / "before"], builds=builds, btmf=btmf)

    def status(k):
        s = parse_status(exchange(k, "lab status"))
        old = baseline[k]
        require(s.router == old.router, "router identity changed")
        return s

    def ready(k):
        s = status(k)
        require(s.ready and s.routes == baseline["m"].routes, "gateway unavailable")
        return s

    def ot(k, command):
        require(exchange(k, "ot br " + command).strip() == "Done", "preference command failed")

    def omr(k):
        answer = exchange(k, "ot br omrconfig").strip().splitlines()
        require(len(answer) == 2 and answer[1] == "Done", "missing OMR policy")
        if answer[0] == "auto":
            return "auto"
        match = re.fullmatch(r"custom \(([^,]+), prf:low\)", answer[0])
        require(match and IPv6Network(match[1]) == prefix, "unsupported OMR policy")
        return "custom"

    policies = {k: omr(k) for k in peers}
    require(policies["m"] == "auto" and policies["p"] == "custom", "unexpected primary OMR policy")
    modified = set()
    pending = set()

    def clear(k, key):
        try:
            ot(k, key + " clear")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            # Clearing our own override is idempotent. Retry only the
            # cleanup, and still abort the pass on a lost acknowledgement.
            ot(k, key + " clear")
            pending.remove((k, key))
            raise
        pending.remove((k, key))

    def override(cleanup, k, key):
        pending.add((k, key))
        cleanup.callback(clear, k, key)

    def stop(k):
        result = exchange(k, "lab stop")
        rows = [line.strip() for line in result.splitlines() if line.strip().startswith("withdrawal_ra=")]
        print(k, rows, file=receipts, flush=True)
        require(rows == ["withdrawal_ra=sent cleanup=ok"] and "Withdrawal incomplete" not in result
                and not any(BOOT_FAULT.match(line.lstrip()) for line in result.splitlines()),
                "incomplete local withdrawal")

    def enable(k):
        active = status(k).enabled
        expected = "auto" if k == "m" else "custom"
        current = omr(k)
        if not active and current == "auto" and expected == "custom" and policies[k] == "auto":
            # The manager retains this setting through Init. Configure it
            # while stopped so a slow console cannot publish a different /64.
            modified.add(k)
            ot(k, f"omrconfig custom {prefix} low")
            current = omr(k)
        require(current == expected, "unexpected gateway OMR policy")
        if not active:
            reply = exchange(k, "lab auto").splitlines()
            armed = "Automatic routing armed. Waiting for a stable Thread partition with a neighbor."
            rows = [line.strip() for line in reply if line.strip().startswith("lab enabled=")]
            require(reply.count(armed) == 1 and len(rows) == 1 and
                    re.fullmatch(r"lab enabled=1 requests=\d+ replies=\d+ denied=\d+", rows[0]),
                    "gateway did not acknowledge automatic routing")
        for _ in range(42):
            if status(k).routes == baseline["m"].routes:
                require(omr(k) == expected, "OMR policy changed during startup")
                return
            clock.sleep(.7)
        raise ValueError("gateway startup timed out")

    def restore_policy(k):
        # A failed return can leave a spare carrying the only working route.
        if not status(k).enabled:
            ot(k, "omrconfig auto")

    def converged(a, b, *, overlap=False, demoted=None, rollback=False):
        # Allow Thread Network Data to converge before the next train.
        for _ in range(10):
            try:
                return check_pair(exchange, a, b, baseline, overlap=overlap, demoted=demoted, rollback=rollback)
            except ValueError:
                clock.sleep(1)
        return check_pair(exchange, a, b, baseline, overlap=overlap, demoted=demoted, rollback=rollback)

    def confirm_rollback(a, b):
        waited = False
        clean_polls = 0
        for attempt in range(21):
            try:
                if attempt == 0:
                    converged(a, b, rollback=True)
                else:
                    clock.sleep(15)
                    check_pair(exchange, a, b, baseline, rollback=True)
                # The original medium route can still be visible while a
                # low publication is in flight. If the delayed check sees
                # low, require another 30 s of clean observations within
                # the remaining 15 s polls, without extending the budget.
                if not waited:
                    clock.sleep(30)
                    waited = True
                    check_pair(exchange, a, b, baseline, rollback=True)
                    return
                clean_polls += 1
                if clean_polls == 3:
                    return
            except StaleDemotion:
                clean_polls = 0
                # Only extend polling for this mismatch on an identified
                # pair. Share the retry budget with the delayed recheck.
                if attempt == 20:
                    raise
                if attempt == 0:
                    print("waiting for staged rollback", file=f, flush=True)
        raise ValueError("insufficient clean rollback observations")

    def pair(a, b, *, recovering=False):
        with ExitStack() as actions:
            # Attempt both restorations even if one console fails.
            for k in (b, a):
                actions.callback(enable, k)
        extras = [k for k in "swmp" if k not in (a, b) and status(k).enabled]
        if extras:
            # A normal rotation has only one survivor until the next
            # partner is armed. Unexpected extras require recovery.
            require(recovering and (a, b) == ("m", "p"), "unexpected active gateway")
            require(not pending, "uncleared preference during overlap")
            converged(a, b, overlap=True)
            with ExitStack() as cleanup:
                for k in extras:
                    for key in ("routeprf", "rioprf"):
                        override(cleanup, k, key)
                        ot(k, key + " low")
                while extras:
                    retire_spare(extras)
                    extras.pop(0)
        return converged(a, b)

    source = wired_source

    def large(target, path):
        nonlocal source
        with host.ping(target, 3, 1232, path):
            pass
        data = path.read_text()
        stream = scan(data, 1232, preflight=True)
        wired, peer = stream.pair
        require(peer == IPv6Address(target), "wrong preflight peer")
        require(wired in baseline["m"].routes[0] and source in (None, wired), "unexpected wired source")
        source = wired
        return data, stream

    def retire_spare(extras):
        # Even an enabled target may prefer its own external route.
        # Require every spare to advertise low preference and account
        # for both directions on the returning pair before each stop.
        spare = extras[0]
        peer = "w" if spare == "s" else "s"
        target = peers[peer]
        converged("m", "p", overlap=True, demoted=extras)
        for _ in range(22):
            if host.gateway(target) in ("m", "p"):
                break
            clock.sleep(1)
        before = check_pair(exchange, "m", "p", baseline, overlap=True, demoted=extras)
        gateway = host.gateway(target)
        require(gateway in ("m", "p"), "spare still selected")
        # Three one-second probe slots plus the same three-second
        # decision budget as staged withdrawal. Include both final lookups.
        started = clock.monotonic()
        _, stream = large(target, root / f"overlap-{spare}.large")
        after = check_pair(exchange, "m", "p", baseline, overlap=True, demoted=extras)

        def counters(states, labels):
            return [list(states[k].counters) for k in labels]

        row = [peer, str(baseline["m"].routes[0]), gateway, counters(before, "mp"),
               host.gateway(target), counters(after, "mp")]
        idle = [counters(states, extras) for states in (before, after)]
        with private(root / f"overlap-{spare}.json") as record:
            json.dump(dict(probe=row, spares=extras, counters=idle), record)
        restored_probe(row, peer, stream, source, IPv6Address(target), overlap=True)
        require(idle[0] == idle[1], "spare still forwarding")
        for board in ["m", "p", *extras]:
            require(ready(board).counters == after[board].counters, "traffic changed before spare withdrawal")
        require(host.gateway(target) == gateway, "route changed before spare withdrawal")
        # A cached host route to the retiring board can differ from the probed peer's.
        require(host.gateway(peers[spare]) in ("m", "p"), "spare still selected for its own address")
        require(0 <= clock.monotonic() - started < 6, "stale overlap probes")
        stop(spare)
        require(not status(spare).enabled, "unexpected active gateway")

    rollback_pair = None
    full_path = path_capable(builds, btmf)
    return_boards = {k for k, board in BOARDS.items() if full_path and return_capable(builds, board, btmf)}
    pending_traces = set()

    @contextmanager
    def trace(board, command, args, marker, records, suffix):
        end = f"lab {command} end"
        key = board, command

        def release():
            response = exchange(board, end).strip()
            # A prompt alone leaves command delivery as uncertain as a timeout.
            require(response, f"empty {marker} end response")
            # A conflict still closes a trace. A generic command failure
            # after a timeout cannot prove whether the first end ran.
            first = response.splitlines()[0]
            if first.startswith(f"{marker}=end ") and first.endswith((" conflict=0", " conflict=1")):
                pending_traces.discard(key)
            return response

        def close_trace():
            try:
                return release()
            except (OSError, ValueError, subprocess.TimeoutExpired):
                # The end command itself may have been lost. A retry can
                # release the trace, never recover the original evidence.
                try:
                    release()
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    pass
                raise

        # Without a firmware ownership token, only an exclusive console
        # owner can safely clean up after a lost arm acknowledgement.
        refused = False
        pending_traces.add(key)
        try:
            armed = exchange(board, f"lab {command} {args}").strip()
            refused = bool(re.fullmatch(r"Command returned non-zero error code: 0x1 \([^()\r\n]+\)", armed))
            if refused:
                pending_traces.discard(key)
            require(armed == f"{marker}=armed", f"{marker} not armed")
            yield
        except BaseException as error:
            if not refused:
                try:
                    close_trace()
                except (OSError, ValueError, subprocess.TimeoutExpired) as cleanup_error:
                    raise error from cleanup_error
            raise
        ended = close_trace()
        require(key not in pending_traces and len(ended.splitlines()) == 1,
                f"invalid {marker} end response")
        records[suffix] = f"{armed}\n{ended}\n"

    @contextmanager
    def traces(stem, a, b, c, other_label, wired):
        if not full_path and not admit_capable(builds, BOARDS[b], btmf):
            yield
            return
        target, other = peers[c], peers[other_label]
        staged = mode == "staged"
        records = {}
        with ExitStack() as active:
            active.enter_context(trace(b, "admittrace", f"{wired} {target} {other}", "admit_trace", records, ".admit"))
            if full_path:
                if b in return_boards:
                    active.enter_context(trace(b, "returntrace", f"{wired} {target}", "return_trace", records, ".return"))
                active.enter_context(trace(c, "trace", f"{wired} {target}", "peer_trace", records, ".peer"))
                if staged:
                    active.enter_context(trace(other_label, "trace", f"{wired} {other}", "peer_trace", records, ".second"))
                active.enter_context(trace(a, "droptrace", f"{wired} {target}", "drop_trace", records, ".drop"))
            require(host.gateway(other) in (a, b) and host.gateway(target) == a,
                    "route changed during admission trace setup")
            yield
        # Release every board before file I/O, validation or post-stop traffic.
        parse_admissions(records[".admit"], MODES[mode], staged)
        for suffix, text in records.items():
            with private(stem.with_suffix(suffix)) as output:
                output.write(text)
        if full_path:
            check_path_traces(stem, MODES[mode], staged)

    def trial(a, b, c, cleanup, first_pair=None):
        nonlocal rollback_pair
        target = (first_pair if first_pair is not None else pair(a, b))[c].address
        other_label = next(label for label in peers if label not in (a, b, c))
        other = peers[other_label]
        stem = root / f"session-{a}{b}"
        path = stem.with_suffix(".ping")
        prefix = b""

        def primary_log():
            nonlocal prefix
            data = path.read_bytes()
            require(data.startswith(prefix), "primary ping log changed")
            prefix = data
            return data.decode("ascii")

        secondary = stem.with_suffix(".other")
        log = stem.with_suffix(".log")
        high = host.gateway(target) != a
        if high:
            override(cleanup, a, "rioprf")
            ot(a, "rioprf high")
            for _ in range(22):
                if host.gateway(target) == a:
                    break
                clock.sleep(1)
        require(host.gateway(target) == a, "initial route unavailable")
        full, preflight_stream = large(target, stem.with_suffix(".large"))
        require(host.gateway(target) == a, "route changed during preflight")
        staged = mode == "staged"
        polls = []
        with private(log) as out, traces(stem, a, b, c, other_label, preflight_stream.pair[0]):
            start = clock.monotonic()
            unix = getattr(clock, "time_ns", None)
            timing = {"launch_ns": unix()} if unix else None

            def elapsed():
                return clock.monotonic() - start

            def record(*fields):
                stamp = elapsed()
                print(f"{stamp:.6f}", *fields, file=out, flush=True)
                return stamp

            def withdraw():
                nonlocal rollback_pair
                record("withdraw", a)
                # The flushed event log can block past the decision window.
                require(proc.poll() is None and elapsed() < (25 if staged else 9),
                        "unsafe withdrawal after log flush")
                if timing is not None:
                    timing["command_ns"] = unix()
                # A lost stop reply may mean the gateway is already off.
                rollback_pair = None
                stop(a)
                if timing is not None:
                    timing["ack_ns"] = unix()

            with host.ping(target, MODES[mode], 8, path) as proc, ExitStack() as extra:
                for i in range(MODES[mode]):
                    clock.sleep(max(0, i - elapsed()))
                    if i == 8:
                        live = ready(b)
                        initial_polls(polls, a, b, live.counters)
                        initial_guard(primary_log(), target, preflight=preflight_stream,
                                      observed_us=round(elapsed() * 1_000_000))
                        require(host.gateway(target) == a and proc.poll() is None, "missing initial traffic")
                        require(8 <= elapsed() < 9, "missed first event")
                        if staged:
                            if not high:
                                override(cleanup, a, "rioprf")
                            override(cleanup, a, "routeprf")
                            record("steer", a)
                            rollback_pair = (a, b)
                            ot(a, "routeprf low")
                            ot(a, "rioprf low")
                        else:
                            withdraw()
                    if staged and i == 14:
                        require(polls[13][1] == b and host.gateway(other) == b and 14 <= elapsed() < 14.5,
                                "second peer route unavailable or late")
                        other_launch = round(elapsed() * 1_000_000)
                        other_proc = extra.enter_context(host.ping(other, 4, 8, secondary))
                    if staged and i == 18:
                        # Do not wait for a stalled ping inside a decision window.
                        require(other_proc.poll() == 0, "second peer ping failed or still running")
                        other_finish = round(elapsed() * 1_000_000)
                        extra.close()
                        other_data = secondary.read_bytes()
                    if staged and i == 22:
                        current = check_pair(exchange, a, b, baseline, steered=True)
                        x, y, z = current[b].counters
                        require(x >= polls[-1][2] and y >= polls[-1][3] and z == polls[-1][4],
                                "survivor reset or denial during guard")
                        require(secondary.read_bytes() == other_data, "second peer ping log changed")
                        guard(polls, primary_log(), target, b, preflight=preflight_stream,
                              observed_us=round(elapsed() * 1_000_000),
                              secondary=(other_data.decode("ascii"), other),
                              secondary_window_us=(other_launch, other_finish))
                        require(host.gateway(other) == b and host.gateway(target) == b
                                and proc.poll() is None and 22 <= elapsed() < 25,
                                "unsafe staged withdrawal")
                        withdraw()
                    gateway = host.gateway(target)
                    counts = ready(b).counters
                    stamp = record(gateway, *counts)
                    polls.append((stamp, gateway, *counts))
        # Defer file I/O until the last timed poll has finished.
        if timing is not None:
            with private(stem.with_suffix(".stop")) as output:
                json.dump(timing, output)
        require(not status(a).enabled and host.gateway(target) == b, "withdrawal failed")
        small = primary_log()
        verify(full, small)
        lines = log.read_text().splitlines()
        primary = scan(small, 8)
        check_timing(lines, analyze(lines, small), primary, mode)
        if staged:
            require(secondary.read_bytes() == other_data, "second peer ping log changed")

            def survivor_counts():
                states = snapshot(exchange)
                require({k for k, state in states.items() if state.enabled} == {b} and
                        states[b].routes == baseline["m"].routes and
                        all(state.identity == baseline[k].identity for k, state in states.items()),
                        "unexpected post-stop topology")
                return list(states[b].counters)

            # The last primary reply can arrive after the final timed poll.
            # Start a new counter interval with only the survivor forwarding.
            before = survivor_counts()
            first = host.gateway(other)
            require(first == b, "unexpected post-stop route")
            _, stream = large(other, stem.with_suffix(".after"))
            record = [other_label, first, before, host.gateway(other), survivor_counts()]
            with private(stem.with_suffix(".after.json")) as output:
                json.dump(record, output)
            post_stop_probe(record, other_label, b, IPv6Address(other), primary, stream, polls[-1][2:])
        return small.splitlines()[-2]

    complete = False
    summary = root / "runner.txt"

    @contextmanager
    def runner_log():
        with private(summary) as log:
            try:
                yield log
            finally:
                # Report unresolved traces after attempting route recovery,
                # even if rollback or either restoration probe failed.
                if pending_traces:
                    for board, command in sorted(pending_traces):
                        print("trace cleanup unconfirmed", board, command, file=log)
                    print("restored False", file=log)

    with runner_log() as f, private(root / "withdrawals.txt") as receipts:
        # Validate the opening pair without arming an unexpectedly idle
        # gateway. A failure here needs no mutation or restoration.
        rotation = schedule(alternate)
        require(rotation[0][:2] == ("m", "p"), "unexpected opening pair")
        first_pair = check_pair(opening, "m", "p", baseline)
        try:
            for index, (a, b, c) in enumerate(rotation):
                print(f"{a}->{b} peer {c} arming", file=f, flush=True)
                with ExitStack() as cleanup:
                    result = trial(a, b, c, cleanup, first_pair if index == 0 else None)
                print(f"{a}{b} final {b} {[result]!r}", file=f, flush=True)
            complete = True
        finally:
            # With an unacknowledged clear, pair() can still re-enable
            # the originals but already forbids demotion during overlap.
            if rollback_pair is not None and not pending:
                try:
                    confirm_rollback(*rollback_pair)
                except (ValueError, OSError, subprocess.TimeoutExpired) as error:
                    raise ValueError("unconfirmed staged rollback") from error
            with ExitStack() as recovery:
                for k in sorted(modified):
                    recovery.callback(restore_policy, k)
                pair("m", "p", recovering=True)
            restored = check_pair(exchange, "m", "p", baseline)
            require(all(omr(k) == policy for k, policy in policies.items()), "OMR policy changed")

            def counters():
                return [list(ready(k).counters) for k in "mp"]

            previous = None
            with private(root / "restored.jsonl") as records:
                for label, filename in RESTORE_FILES.items():
                    target = restored[label].address
                    gateway = host.gateway(target)
                    require(gateway in ("m", "p"), "restored gateway missing")
                    before = counters()
                    require(previous is None or before == previous, "discontinuous restoration counters")
                    _, stream = large(target, root / filename)
                    after = counters()
                    row = [label, str(baseline["m"].routes[0]), gateway, before, host.gateway(target), after]
                    print(json.dumps(row), file=records, flush=True)
                    restored_probe(row, label, stream, source, IPv6Address(target))
                    previous = after
            check_preferences(exchange)
            # Additional diagnostics must not mask an interrupted trial.
            capture_peers(root / "after", exchange, restored, prefix, builds, btmf, clock, health=complete)
            verified = stable_peers(root / "before", root / "after", str(prefix), builds, btmf=btmf)
            require(verified == peers, "peer snapshot mismatch")
            with private(mapping) as output:
                json.dump(verified, output)
            print("transit sw radio swmp" if complete else "transit sw", file=f)
            print([(k, s.role, s.enabled) for k, s in restored.items()], file=f)
            if not pending_traces:
                print("restored", not pending, file=f)
    result = review(summary, root / "session", mode, alternate=alternate, peer_map=mapping,
                    transit=True, builds=builds, btmf=btmf)
    if candidate:
        require(candidate == qualified_candidate(builds, report_sha256), "candidate changed during rotation")
        result["candidate"] = candidate
    return result


def run_all(directory, *, exchange, preflight, host, clock=time, builds=ROOT, btmf=False, report_sha256=None,
            status_dir=None):
    """Keep one exclusive bench reservation across the four planned passes.

    Each pass restores the initial pair and checks the firmware before the
    next pass can start. Optional status_dir binds the initial snapshot to
    the saved four-board radio preflight. The aggregate describes coverage, including losses.
    """
    from handoff_matrix import matrix

    root = Path(directory)
    root.mkdir(mode=0o700)
    initial = {}
    restorations = {}
    secondary_replies = 0
    post_stop_replies = 0
    admission_trials = 0
    path_trials = 0
    return_trials = 0
    paths = []
    health = []
    mapping = None
    wired_source = None

    for mode in MODES:
        for alternate in (False, True):
            session = root / (mode + ("-alternate" if alternate else "-first"))
            if health:
                # Even back-to-back reads must have distinct uptime seconds.
                clock.sleep(1)
            result = run(session, mode, alternate=alternate, exchange=exchange, preflight=preflight,
                         host=host, clock=clock, builds=builds, btmf=btmf, wired_source=wired_source,
                         prior_health=health, report_sha256=report_sha256, _campaign=initial,
                         status_dir=None if initial else status_dir)
            health.extend((session / "before", session / "after"))
            if wired_source is None:
                wired_source, _ = endpoints((session / RESTORE_FILES["s"]).read_text())
            restorations[session.name] = result["restored_transit"]
            secondary_replies += result["secondary_replies"]
            post_stop_replies += result["post_stop_replies"]
            admission_trials += result["admission_trials"]
            path_trials += result["path_trials"]
            return_trials += result["return_trials"]
            peer_map = session / "peers.json"
            mapping = mapping or peer_map
            require(json.loads(mapping.read_text()) == json.loads(peer_map.read_text()),
                    "echo peer changed between passes")
            paths.extend(session / f"session-{a}{b}.log" for a, b, _ in schedule(alternate))
            report = matrix(paths, preflight=True, peer_map=mapping)
            if alternate:
                coverage = report[mode]["peer_coverage"]
                require(not coverage["missing"] and len(coverage["observed"]) == 24,
                        "missing handoff and peer combination")
    if btmf:
        report["candidate"] = result["candidate"]
    report["radio_health"] = radio_health(health, builds=builds, btmf=btmf)
    report["restored_transit"] = restorations
    report["secondary_replies"] = secondary_replies
    report["post_stop_replies"] = post_stop_replies
    report["admission_trials"] = admission_trials
    report["path_trials"] = path_trials
    report["return_trials"] = return_trials
    with private(root / "matrix.json") as out:
        json.dump(report, out, sort_keys=True, indent=2)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check withdrawal receipt support offline. No console access.",
                                     allow_abbrev=False)
    parser.add_argument("--build-root", type=Path, default=ROOT)
    parser.add_argument("--report-sha256", help="select a retained Backbone TMF fleet instead of baseline images")
    args = parser.parse_args()
    try:
        candidate = (qualified_candidate(args.build_root, args.report_sha256)
                     if args.report_sha256 is not None else None)
        images = withdrawal_images(args.build_root, candidate is not None)
        if candidate:
            require(all(images[k] == candidate["app_elf_sha256"][board] for k, board in BOARDS.items()),
                    "build changed during receipt check")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    print("PASS  withdrawal receipt format present in all four local ELFs (offline only)")
