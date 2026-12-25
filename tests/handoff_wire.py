"""Synthetic Ethernet evidence for a scheduled ICMPv6 gateway handoff."""
from datetime import datetime, timezone
from io import BytesIO
from ipaddress import IPv6Address, IPv6Network
from route_expiry_packets import ra_frame, rio_option
import json
from pathlib import Path
from runpy import run_path
from struct import pack
import subprocess
import sys
import tempfile
import unittest

# Use the same Ethernet/ICMPv6 encoding and nanosecond pcap as leader trials.
fixture = run_path(str(Path(__file__).with_name("leader_trial.py")))
HOST, PEER, MACS, A, B, BASE, MS, S, echo, pcap = (
    fixture[k] for k in ("HOST", "PEER", "MACS", "A", "B", "BASE", "MS", "S", "echo", "pcap"))
from handoff_wire import analyze, parse_returns
host_capture = run_path(str(Path(__file__).with_name("handoff_preflight.py")))["capture"]


def capture(size, start, delays):
    # The shared synthetic tap encodes reply hop limit 62.
    return host_capture(size, start, delays).replace("hlim=254", "hlim=62")


def timeline(requests="BBBAAAAA", replies="B-AB-AAA", *, size=8, step=S):
    assert len(requests) == len(replies)
    rows = {}
    for seq, pair in enumerate(zip(requests, replies)):
        data = pack("!II", BASE // S + seq, 0) + bytes(size - 8)
        for reply, path in enumerate(pair):
            if path == "-":
                continue
            raw = echo(seq, reply, gateway={"A": A, "B": B}[path], data=data)
            rows[seq, reply] = BASE + seq * step + reply * 25 * MS, raw
    return rows


def check(rows, count=8, size=8):
    return analyze(BytesIO(pcap(rows)), HOST, PEER, MACS, count, size)


def trace(rx, ok, err=0, *, size=8, ident=fixture["IDENT"]):
    return (f"peer_trace=end id={ident} payload={size} rx={rx:016x} ok={ok:016x} "
            f"err={err:016x} conflict=0\n")


def drops(mask, first=0, micros=0, *, size=8, ident=fixture["IDENT"]):
    return (f"drop_trace=armed\ndrop_trace=end id={ident} payload={size} rejected={mask:016x} "
            f"first_seq={first} first_us={micros} conflict=0\n")


def admissions(mask, size=8, elapsed=8000000):
    return (f"admit_trace=armed\nadmit_trace=end x_id={fixture['IDENT'] if mask else 0} "
            f"x_payload={size if mask else 0} x={mask:016x} y_id=0 y_payload=0 "
            f"y=0000000000000000 elapsed_us={elapsed} conflict=0\n")


def returns(seen, admitted, accepted, failed=0, *, ident=123, size=8, elapsed=9000000):
    return (f"return_trace=armed\nreturn_trace=end id={ident} payload={size} seen={seen:016x} "
            f"admitted={admitted:016x} accepted={accepted:016x} failed={failed:016x} "
            f"elapsed_us={elapsed} conflict=0\n")


class ReturnTrace(unittest.TestCase):
    def test_partial_outputs(self):
        for size in (8, 1232):
            # Seq 0 accepted, 1 ERR_IF, 2 admitted without submission, 3 denied.
            for masks in ((15, 7, 1, 2), (1, 1, 0, 1), (1, 1, 0, 0), (1, 0, 0, 0)):
                text = returns(*masks, size=size, ident=0)
                for line in (text, text.replace("\n", "\r\n")):
                    self.assertEqual(parse_returns(line, 0, size, 4), (*masks, 9000000))
            empty = returns(0, 0, 0, ident=0, size=0, elapsed=1)
            self.assertEqual(parse_returns(empty, 123, size, 1), (0, 0, 0, 0, 1))
            last = 1 << 63
            full = returns(last, last, last, ident=65535, size=size, elapsed=90000000)
            self.assertEqual(parse_returns(full, 65535, size, 64), (last, last, last, 0, 90000000))
            for count in (0, 63, 65):
                with self.assertRaises(ValueError):
                    parse_returns(full, 65535, size, count)

    def test_inconsistent_masks(self):
        for masks in ((1, 2, 0, 0), (3, 1, 2, 0), (3, 1, 0, 2), (3, 3, 1, 1), (0, 1, 0, 0)):
            with self.subTest(masks=masks), self.assertRaises(ValueError):
                parse_returns(returns(*masks), 123, 8, 2)

    def test_invalid_records(self):
        text = returns(1, 1, 1)
        arm, end = text.splitlines(keepends=True)
        for bad in (returns(0, 0, 0, size=0), returns(0, 0, 0, ident=0),
                    returns(1, 1, 1, ident=124), returns(1, 1, 1, size=1232),
                    returns(1, 1, 1, elapsed=0), returns(1, 1, 1, elapsed=90000001),
                    text.replace("conflict=0", "conflict=1"), text.replace("id=123", "id=0123"),
                    text.replace("seen=0", "seen="), arm, end, arm + text, text + end, text + text):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_returns(bad, 123, 8, 1)
        with self.assertRaises(ValueError):
            parse_returns(returns(1, 1, 1, ident=65536), 65536, 8, 1)
        with self.assertRaises(ValueError):
            parse_returns(returns(1, 1, 1, size=0), 123, 0, 1)


class Handoff(unittest.TestCase):
    def pair_command(self, tmp, data, evidence):
        tap = Path(tmp) / "pair.pcap"
        tap.write_bytes(data)
        cmd = [sys.executable, fixture["TOOLS"] / "handoff_wire.py", tap, str(HOST), str(PEER),
               "--macs", *MACS, "--count", "2", "--size", "1232", "--return-router", "new"]
        for name in ("ping", "peer_trace", "admit_trace", "return_trace"):
            path = Path(tmp) / name
            path.write_text(evidence[name])
            cmd.extend(["--" + name.replace("_", "-"), path])
        return cmd

    def test_late_reply_despite_peer_error(self):
        rows = timeline("AA", "AA", size=1232)
        for i, rtt in enumerate((1159, 238)):
            rows[i, 1] = BASE + i*S + rtt*MS, rows[i, 1][1]
        text = capture(1232, BASE // S % 86400 - 43200, [1159, 238])
        lines = text.replace("fd01::1", str(HOST)).replace("fd02::2", str(PEER)).splitlines()
        notice = datetime.fromtimestamp(BASE // S + 1, timezone.utc)
        lines.insert(1, f"{notice:%H:%M:%S.%f} Request timeout for seq 0")
        evidence = dict(diagnose_peer_error=True, ping="\n".join(lines) + "\n",
                        peer_trace=trace(3, 2, 1, size=1232), admit_trace=admissions(3, 1232),
                        return_router="new", return_trace=returns(3, 3, 3, ident=fixture["IDENT"], size=1232))

        def replay(**changes):
            return analyze(BytesIO(pcap(rows)), HOST, PEER, MACS, 2, 1232, **dict(evidence, **changes))

        result = replay()
        self.assertTrue(result["diagnostic"])
        self.assertFalse(result["sustained"])
        self.assertEqual(result["delivered_after_peer_error"], [0])
        with tempfile.TemporaryDirectory() as tmp:
            cmd = self.pair_command(tmp, pcap(rows), evidence)
            strict = subprocess.run(cmd, text=True, capture_output=True)
            self.assertEqual((strict.returncode, strict.stdout), (2, ""))
            diagnostic = subprocess.run(cmd + ["--diagnose-peer-error"], text=True, capture_output=True, check=True)
            self.assertEqual(json.loads(diagnostic.stdout), result)
        self.assertEqual(result["probes"][0]["peer_stage"], "output_error")
        self.assertEqual(result["probes"][0]["return_stage"], "output_accepted_locally")
        for changes in (dict(diagnose_peer_error=False), dict(peer_trace=trace(3, 3, 0, size=1232)),
                        dict(peer_trace=trace(3, 2, 1, size=1232, ident=fixture["IDENT"]+1)),
                        dict(ping=evidence["ping"].replace(lines[1] + "\n", "")),
                        dict(ping=evidence["ping"].replace(".000000 Request", ".120000 Request")),
                        dict(admit_trace=None), dict(return_trace=None), dict(campaign_window={}),
                        dict(return_router="old"), dict(mixed_sizes=True), dict(diagnose_gaps=True)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replay(**changes)

    def first_timeout_pair(self):
        # One active gateway admits both requests. Only sequence 1 reaches
        # the peer's lwIP hook and produces a reply on the Ethernet tap.
        rows = timeline("AA", "-A", size=1232)
        rows[1, 1] = BASE + S + 466663000, rows[1, 1][1]
        data = pcap(rows)
        text = capture(1232, BASE // S % 86400 - 43200, [None, 466.663])
        lines = text.replace("fd01::1", str(HOST)).replace("fd02::2", str(PEER)).splitlines()
        notice = datetime.fromtimestamp(BASE // S + 1, timezone.utc)
        lines.insert(1, f"{notice:%H:%M:%S.%f} Request timeout for seq 0")
        ping = "\n".join(lines) + "\n"
        ident = fixture["IDENT"]
        evidence = dict(ping=ping, peer_trace=trace(2, 2, size=1232), admit_trace=admissions(3, 1232),
                        return_router="new", return_trace=returns(2, 2, 2, ident=ident, size=1232))
        return data, evidence

    def test_fragment_timeout_pair(self):
        data, evidence = self.first_timeout_pair()
        ident = fixture["IDENT"]
        prior = "r0000000101230001aaaa0030"
        before = f"frag_timeouts total=1 entries={prior}\n"

        def snapshots(kind="r", identifier=ident, seq=0, count=1):
            entry = f"{kind}00001234{identifier:04x}{seq:04x}beef0070"
            return before, f"frag_timeouts total={1+count} entries={prior}{entry*count}\n"

        def replay(**changes):
            return analyze(BytesIO(data), HOST, PEER, MACS, 2, 1232, **dict(evidence, **changes))

        evidence["frag_snapshots"] = snapshots()
        request = replay()
        reply_peer = trace(3, 3, size=1232)
        reply = replay(frag_snapshots=snapshots("p"), peer_trace=reply_peer)
        for result, direction in ((request, "request"), (reply, "reply")):
            self.assertTrue(result["diagnostic"])
            self.assertFalse(result["sustained"])
            self.assertEqual(result["fragment_timeout"], dict(direction=direction, seq=0, offset=112))

        with tempfile.TemporaryDirectory() as tmp:
            cmd = self.pair_command(tmp, data, evidence) + ["--frag-snapshots"]
            for name, line in zip(("before", "after"), evidence["frag_snapshots"]):
                path = Path(tmp) / name
                path.write_text(line)
                cmd.append(path)
            diagnostic = subprocess.run(cmd, text=True, capture_output=True, check=True)
            self.assertEqual(json.loads(diagnostic.stdout), request)

        ping = evidence["ping"].splitlines()
        for changes in (dict(frag_snapshots=snapshots(identifier=ident ^ 1)),
                        dict(frag_snapshots=(before, snapshots()[1].replace(f"{ident:04x}", ""))),
                        dict(frag_snapshots=snapshots(seq=1)), dict(frag_snapshots=(before,)),
                        dict(frag_snapshots=snapshots(count=0)), dict(frag_snapshots=snapshots(count=2)),
                        dict(frag_snapshots=snapshots("p")), dict(peer_trace=reply_peer),
                        dict(frag_snapshots=snapshots("p"), peer_trace=trace(3, 2, 1, size=1232)),
                        dict(frag_snapshots=snapshots("p"), peer_trace=reply_peer,
                             return_trace=returns(3, 2, 2, ident=ident, size=1232)),
                        dict(admit_trace=admissions(2, 1232)), dict(return_router="old"),
                        dict(diagnose_peer_error=True), dict(campaign_window={}),
                        dict(ping=evidence["ping"].replace(".000000 Request", ".120000 Request")),
                        dict(ping="\n".join(ping[:1] + ping[2:])), dict(ping=None),
                        dict(peer_trace=None), dict(admit_trace=None), dict(return_trace=None)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replay(**changes)

    def test_full_size_pair_first_timeout(self):
        data, evidence = self.first_timeout_pair()
        ident = fixture["IDENT"]
        ping = evidence["ping"]
        lines = ping.splitlines()

        def replay(**changes):
            return analyze(BytesIO(data), HOST, PEER, MACS, 2, 1232, **dict(evidence, **changes))

        result = replay()
        single = ping.replace("/0.000 ms", "/nan ms")
        self.assertNotEqual(single, ping)
        self.assertEqual(replay(ping=single), result)
        late_notice = single.splitlines()
        late_notice[1:3] = [late_notice[2], late_notice[1].replace(".000000 ", ".500000 ")]
        for invalid in ("\n".join(late_notice), single.replace(".000000 Request", ".120000 Request"),
                        single.replace("/466.663/", "/466.664/", 1),
                        single.replace(lines[1] + "\n", "")):
            with self.assertRaises(ValueError):
                replay(ping=invalid)
        self.assertEqual((result["requests"], result["replies"], result["missing_new"]), (2, 1, [0]))
        self.assertEqual(result["paths"], {"new->new": 1})
        self.assertEqual(result["admit_trace"], dict(admitted=[0, 1], unconfirmed=[]))
        self.assertEqual(result["peer_trace"]["missing_by_stage"]["not_seen"], [0])
        self.assertEqual(result["return_trace"]["missing_by_stage"]["not_seen"], [0])
        for stage in ("seen", "admitted", "accepted"):
            self.assertEqual(result["return_trace"][stage], [1])
        self.assertEqual(result["return_trace"]["failed"], [])
        for stage in ("peer_stage", "return_stage"):
            self.assertEqual([p[stage] for p in result["probes"]], ["not_seen", "output_accepted_locally"])

        for changes in (dict(ping=ping.replace("icmp_seq=1", "icmp_seq=0")),
                        dict(peer_trace=trace(2, 2, size=1232, ident=ident+1)),
                        dict(peer_trace=trace(2, 0, 2, size=1232)),
                        dict(admit_trace=admissions(1, 1232)),
                        dict(return_trace=returns(3, 2, 2, ident=ident, size=1232)),
                        dict(return_trace=returns(2, 2, 0, 2, ident=ident, size=1232)),
                        dict(return_router="old")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replay(**changes)

    def test_active_return_stages(self):
        for size in (8, 1232):
            text = returns(0xfc, 0xf8, 0xe0, 0x10, ident=fixture["IDENT"], size=size)
            result = self.withdrawal(timeline(replies="B-----AA", size=size), 2010, size=size,
                                     return_trace=text, return_router="new", peer_trace=trace(0xff, 0xff, size=size),
                                     admit_trace=admissions(0xf8, size), drop_trace=drops(2, 1, 1000, size=size))
            self.assertEqual(result["return_trace"], dict(
                router="new", seen=[2, 3, 4, 5, 6, 7], admitted=[3, 4, 5, 6, 7], accepted=[5, 6, 7], failed=[4],
                missing_by_stage=dict(not_seen=[1], rejected_before_admission=[2], admitted_no_output=[3],
                                      output_error=[4], output_accepted_locally=[5])))
            self.assertEqual(result["probes"][6]["return_stage"], "output_accepted_locally")
            self.assertNotIn(str(fixture["IDENT"]), json.dumps(result))

    def test_reverse_path_and_elapsed_limit(self):
        # All requests entered the survivor. The old gateway returned every reply.
        data = pcap(timeline("A"*8, "B"*8))
        for elapsed in (7025000, 7024999):
            text = returns(0xff, 0xff, 0xff, elapsed=elapsed, ident=fixture["IDENT"])
            if elapsed == 7025000:
                result = analyze(BytesIO(data), HOST, PEER, MACS, 8, 8, return_router="old",
                                 return_trace=text, admit_trace=admissions(0xff))
                self.assertEqual(result["paths"], {"new->old": 8})
                self.assertEqual(result["return_trace"]["accepted"], list(range(8)))
            else:
                with self.assertRaisesRegex(ValueError, "shorter"):
                    analyze(BytesIO(data), HOST, PEER, MACS, 8, 8, return_router="old", return_trace=text)
        empty = returns(0, 0, 0, ident=0, size=0)
        result = analyze(BytesIO(data), HOST, PEER, MACS, 8, 8, return_router="new", return_trace=empty)
        self.assertEqual(result["return_trace"]["seen"], [])

    def test_return_contradictions(self):
        # New gateway emitted 2,5,6,7. Sequence 4 never reached the tap as a reply.
        def log(seen, accepted=0xe4):
            return returns(seen, seen, accepted, ident=fixture["IDENT"])

        for text, extra in ((log(0xe4, 0xe0), {}), (log(0xe5), {}),
                            (log(0xf4), dict(peer_trace=trace(0xff, 0xef, 0x10))),
                            (log(0xf4), dict(admit_trace=admissions(0xe8))),
                            (log(0xf4), dict(drop_trace=drops(0x10, 4, 1500)))):
            with self.subTest(text=text, extra=extra), self.assertRaises(ValueError):
                self.withdrawal(timeline(), 2010, return_router="new", return_trace=text, **extra)
        old = log(9, 9)
        with self.assertRaisesRegex(ValueError, "withdrawal"):
            self.withdrawal(timeline(), 2010, return_router="old", return_trace=old,
                            drop_trace=drops(0, ident=0, size=0))
        for extra in (dict(withdraw_ns=BASE + 1900 * MS), dict(diagnose_gaps=True, ping="")):
            with self.assertRaisesRegex(ValueError, "return trace"):
                analyze(BytesIO(pcap(timeline())), HOST, PEER, MACS, 8, 8,
                        return_router="old", return_trace=old, **extra)

    def test_return_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tap.pcap"
            path.write_bytes(pcap(timeline()))
            log = Path(tmp) / "return.txt"
            log.write_text(returns(0xe4, 0xe4, 0xe4, ident=fixture["IDENT"]))
            cmd = [sys.executable, fixture["TOOLS"] / "handoff_wire.py", path, str(HOST), str(PEER),
                   "--macs", *MACS, "--count", "8"]
            trace_args, router_args = ["--return-trace", log], ["--return-router", "new"]
            good = subprocess.run(cmd + trace_args + router_args, text=True, capture_output=True, check=True)
            self.assertEqual(json.loads(good.stdout)["return_trace"]["accepted"], [2, 5, 6, 7])
            for args in (trace_args, router_args, trace_args + ["--return-router", "old"], trace_args + router_args):
                if args == trace_args + router_args:
                    log.write_text(log.read_text() + "PRIVATE")
                bad = subprocess.run(cmd + args, text=True, capture_output=True)
                self.assertEqual(bad.returncode, 2)
                self.assertFalse(bad.stdout)
                for private in (*MACS, str(HOST), str(PEER), str(tmp), "PRIVATE", str(fixture["IDENT"])):
                    self.assertNotIn(private, good.stdout + good.stderr + bad.stderr)

    def test_survivor_admissions(self):
        for size in (8, 1232):
            for mask in (0xf8, 0xe8):
                text = admissions(mask, size).replace("\n", "\r\n")
                report = self.withdrawal(timeline(size=size), 2010, size=size, admit_trace=text)
                self.assertEqual(report["admit_trace"], dict(
                    admitted=[i for i in range(8) if mask & (1 << i)],
                    unconfirmed=[] if mask == 0xf8 else [4]))
        empty = timeline("B"*8, "B"*8)
        self.assertEqual(self.withdrawal(empty, 2010, admit_trace=admissions(0))["admit_trace"],
                         dict(admitted=[], unconfirmed=[]))
        rows = timeline("B"*63 + "A", "B"*63 + "A")
        report = self.withdrawal(rows, 2010, count=64, admit_trace=admissions(1 << 63, elapsed=90000000))
        self.assertEqual(report["admit_trace"]["admitted"], [63])

    def test_inconsistent_admissions(self):
        text = admissions(0xf8)
        for invalid in (admissions(0xf9), admissions(0x1f8), admissions(0xf0), admissions(0xf8, 1232),
                        admissions(0xf8, elapsed=90000001), admissions(0xf8, elapsed=6999999),
                        text.replace("conflict=0", "conflict=1"), text.replace("y_id=0", "y_id=1"),
                        text.replace("x_id=", "x_id=0"), text + text, text.splitlines()[1]):
            with self.assertRaises(ValueError):
                self.withdrawal(timeline(), 2010, admit_trace=invalid)
        for extra in (dict(peer_trace=trace(0xff, 0xff)), dict(drop_trace=drops(0x10, 4))):
            with self.assertRaisesRegex(ValueError, "downstream"):
                self.withdrawal(timeline(), 2010, admit_trace=admissions(0xe8), **extra)

    def withdrawal(self, rows, zero_ms, **kwargs):
        router = IPv6Address("fe80::b")
        prefix = IPv6Network((PEER, 64), strict=False)
        for lifetime, stamp in ((1800, BASE - S), (0, BASE + zero_ms * MS)):
            rows["ra", lifetime] = stamp, ra_frame(src=str(router), src_mac=B,
                                                   options=[rio_option(prefix, lifetime)])
        return analyze(BytesIO(pcap(rows)), HOST, PEER, MACS, kwargs.pop("count", 8), kwargs.pop("size", 8),
                       withdraw_router=router, **kwargs)

    def test_disabled_reply_drops(self):
        for size in (8, 1232):
            # Both ingresses, either side of the RIO. The peer accepted
            # both outputs and the gateway observed sequence 4 first.
            text = drops(0x12, 4, 1040, size=size)
            for line in (text, text.replace("\n", "\r\n")):
                report = self.withdrawal(timeline(size=size), 2010, size=size, drop_trace=line,
                                         peer_trace=trace(0xff, 0xff, size=size))
                self.assertEqual(report["drop_trace"], dict(rejected=[1, 4], first_seq=4, first_us=1040))
                self.assertEqual(report["peer_trace"]["missing_by_stage"]["output_accepted_locally"], [1, 4])
                self.assertNotIn(str(fixture["IDENT"]), json.dumps(report))
        empty = drops(0, size=0, ident=0)
        report = self.withdrawal(timeline(), 2010, drop_trace=empty)
        self.assertEqual(report["drop_trace"], dict(rejected=[], first_seq=0, first_us=0))
        self.assertEqual(self.withdrawal(timeline(), 2010, drop_trace=drops(2, 1))["drop_trace"]["first_us"], 0)

    def test_invalid_drop_traces(self):
        valid = drops(2, 1, 1040)
        empty = drops(0, size=0, ident=0)
        for bad in ("", valid + valid, valid + "\n", valid.rstrip(), valid.split("\n", 1)[1],
                    "Error\n" + valid, valid.replace("armed", "error"), valid.replace("conflict=0", "conflict=1"),
                    valid.replace("id=", "id=0"), valid.replace("rejected=0", "rejected="),
                    valid.replace("rejected=0", "rejected=00"), valid.replace("first_us=1040", "first_us=-1"),
                    drops(2, 1, 2**32), drops(2, 1, size=1232), drops(2, 1, ident=123),
                    drops(2, 0), drops(2, 64), drops(0x102, 1), drops(1), drops(4, 2), drops(8, 3),
                    empty.replace("id=0", "id=1"), empty.replace("payload=0", "payload=8"),
                    empty.replace("first_seq=0", "first_seq=1"), empty.replace("first_us=0", "first_us=1")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.withdrawal(timeline(), 2010, drop_trace=bad)
        for peer in (trace(0xfd, 0xfd), trace(0xff, 0xfd), trace(0xff, 0xfd, 2)):
            with self.subTest(peer=peer), self.assertRaises(ValueError):
                self.withdrawal(timeline(), 2010, drop_trace=valid, peer_trace=peer)
        with self.assertRaises(ValueError):
            analyze(BytesIO(pcap(timeline())), HOST, PEER, MACS, 8, 8, withdraw_ns=BASE + 2010 * MS, drop_trace=valid)
        rows = timeline()
        del rows[1, 0]
        log = capture(8, BASE // S % 86400 - 43200, [25, None, 25, 25, None, 25, 25, 25])
        log = log.replace("fd01::1", str(HOST)).replace("fd02::2", str(PEER))
        with self.assertRaises(ValueError):
            self.withdrawal(rows, 2010, diagnose_gaps=True, ping=log, drop_trace=valid)

    def test_drop_mask_boundary(self):
        rows = timeline("B" * 32 + "A" * 32, "B" * 32 + "A" * 30 + "--")
        text = drops(3 << 62, 63, 2**32 - 1)
        report = self.withdrawal(rows, 2010, count=64, drop_trace=text)
        self.assertEqual(report["drop_trace"]["rejected"], [62, 63])
        with self.assertRaises(ValueError):
            self.withdrawal(rows, 2010, count=64, drop_trace=text.replace("rejected=c", "rejected=C"))
        rows = timeline("B" * 32 + "A" * 33, "B" * 32 + "A" * 30 + "---")
        with self.assertRaises(ValueError):
            self.withdrawal(rows, 2010, count=65, drop_trace=text)

    def test_drop_cli(self):
        rows = timeline()
        text = drops(2, 1, 1040)
        expected = self.withdrawal(rows, 2010, drop_trace=text, admit_trace=admissions(0xf8))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tap.pcap"
            path.write_bytes(pcap(rows))
            log = Path(tmp) / "drop.txt"
            admit = Path(tmp) / "admit.txt"
            admit.write_text(admissions(0xf8))
            cmd = [sys.executable, str(fixture["TOOLS"] / "handoff_wire.py"), str(path),
                   str(HOST), str(PEER), "--macs", *MACS, "--count", "8", "--withdraw-router",
                   "fe80::b", "--drop-trace", str(log), "--admit-trace", str(admit)]
            log.write_text(text)
            good = subprocess.run(cmd, text=True, capture_output=True, check=True)
            self.assertEqual(json.loads(good.stdout), expected)
            log.write_text(text + "PRIVATE")
            bad = subprocess.run(cmd, text=True, capture_output=True)
            self.assertEqual(bad.returncode, 2)
            for private in (*MACS, str(HOST), str(PEER), "fe80::", str(tmp), "PRIVATE", str(fixture["IDENT"])):
                self.assertNotIn(private, good.stdout + good.stderr + bad.stdout + bad.stderr)

    def test_command_then_rio_then_switch(self):
        for size in (8, 1232):
            rows = timeline("BBBBAAAA", "BBAB-AAA", size=size)
            del rows[3, 1]
            result = self.withdrawal(rows, 2010, size=size, withdraw_ns=BASE + 1900 * MS,
                                     peer_trace=trace(0xff, 0xf7, 8, size=size))
            self.assertEqual(result["withdrawal_ra"], dict(
                observed_ns=2010 * MS, command_to_ra_ns=110 * MS, requests_between=[2],
                unanswered_before={"old": [], "new": []},
                old_requests_after=[3], old_replies_after=[], replies_crossing=[2],
                missing_old_after=[3], missing_new_after=[4], first_new_after_ns=1990 * MS))
            self.assertEqual(result["peer_trace"]["missing_by_stage"]["output_error"], [3])
            self.assertEqual(result["peer_trace"]["missing_by_stage"]["output_accepted_locally"], [4])

    def test_unanswered_before_excludes_late_replies_and_gaps(self):
        for size in (8, 1232):
            rows = timeline(size=size)
            # A reply via the other gateway after the withdrawal still counts.
            rows[2, 1] = BASE + 5200 * MS, rows[2, 1][1]
            ra = self.withdrawal(rows, 5010, size=size, withdraw_ns=BASE + 3900 * MS)["withdrawal_ra"]
            self.assertEqual(ra["unanswered_before"], {"old": [1], "new": [4]})
            self.assertEqual(ra["replies_crossing"], [2, 5])
            self.assertEqual(ra["missing_old_after"] + ra["missing_new_after"], [])

            rows = timeline(size=size)
            del rows[1, 0]
            log = capture(size, BASE // S % 86400 - 43200, [25, None, 25, 25, None, 25, 25, 25])
            log = log.replace("fd01::1", str(HOST)).replace("fd02::2", str(PEER))
            report = self.withdrawal(rows, 5010, size=size, diagnose_gaps=True, ping=log)
            self.assertEqual(report["unobserved_requests"], [1])
            self.assertEqual(report["withdrawal_ra"]["unanswered_before"], {"old": [], "new": [4]})

    def test_staged_switch_precedes_ra(self):
        rows = timeline()
        result = self.withdrawal(rows, 3010)
        ra = result["withdrawal_ra"]
        self.assertEqual(ra["unanswered_before"], {"old": [1], "new": []})
        self.assertEqual(ra["old_requests_after"], [])
        self.assertEqual(ra["old_replies_after"], [3])
        self.assertEqual(ra["replies_crossing"], [3])
        self.assertEqual(ra["first_new_after_ns"], 990 * MS)
        self.assertIsNone(ra["command_to_ra_ns"])
        self.assertIsNone(ra["requests_between"])
        self.assertNotIn("sent_before_withdrawal", result["probes"][0])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tap.pcap"
            path.write_bytes(pcap(rows))
            cmd = [sys.executable, str(fixture["TOOLS"] / "handoff_wire.py"), str(path),
                   str(HOST), str(PEER), "--macs", *MACS, "--count", "8", "--withdraw-router"]
            good = subprocess.run(cmd + ["fe80::b"], text=True, capture_output=True, check=True)
            self.assertEqual(json.loads(good.stdout), result)
            bad = subprocess.run(cmd + ["fe80::a"], text=True, capture_output=True)
            self.assertEqual(bad.returncode, 2)
            for private in (*MACS, str(HOST), str(PEER), "fe80::", str(path)):
                self.assertNotIn(private, good.stdout + good.stderr + bad.stdout + bad.stderr)

    def test_more_specific_route_after_withdrawal(self):
        def replay(prefix, lifetime=1800):
            rows = timeline()
            rows["late"] = BASE + 4100 * MS, ra_frame(src="fe80::b", src_mac=B,
                options=[rio_option(prefix, lifetime, length=3)])
            return self.withdrawal(rows, 2010)

        for bits in (64, 65, 80, 127, 128):
            prefix = IPv6Network((PEER, bits), strict=False)
            with self.subTest(bits=bits), self.assertRaises(ValueError):
                replay(prefix)
            # A neighboring prefix differs only in the last significant bit.
            other = IPv6Network((int(prefix.network_address) ^ (1 << (128 - bits)), bits))
            self.assertTrue(replay(other)["sustained"])
            self.assertTrue(replay(prefix, 0)["sustained"])

    def test_departing_route_must_be_live_at_launch(self):
        router = IPv6Address("fe80::b")
        prefix = IPv6Network((PEER, 64), strict=False)

        def replay(*prior):
            rows = timeline()
            # A post-launch refresh validates the zero RIO in isolation,
            # but cannot prove which route was live when probe zero left.
            for offset, lifetime in (*prior, (500 * MS, 1800), (2010 * MS, 0)):
                rows["ra", offset] = BASE + offset, ra_frame(
                    src=str(router), src_mac=B, options=[rio_option(prefix, lifetime)])
            return analyze(BytesIO(pcap(rows)), HOST, PEER, MACS, 8, 8, withdraw_router=router)

        for initial in ((), ((0, 1800),), ((-S, 1),), ((-S - 1, 1),), ((-2*S, 1800), (-S, 1))):
            with self.subTest(initial=initial), self.assertRaises(ValueError):
                replay(*initial)
        for initial in (((-S + 1, 1),), ((-2*S, 1), (-1, 1800))):
            self.assertEqual(replay(*initial)["withdrawal_ra"]["observed_ns"], 2010 * MS)

    def test_ra_outside_or_ambiguous(self):
        for ms in (-100, 2000, 2025, 7000, 7200):
            with self.subTest(ms=ms), self.assertRaises(ValueError):
                self.withdrawal(timeline(), ms)
        for ms in (2010, 2011):
            with self.assertRaises(ValueError):
                self.withdrawal(timeline(), 2010, withdraw_ns=BASE + ms * MS)
        with self.assertRaises(ValueError):
            analyze(BytesIO(pcap(timeline())), HOST, PEER, MACS, 8, 8,
                    withdraw_router=IPv6Address("fe80::b"))

    def test_peer_stages(self):
        for size in (8, 1232):
            rows = timeline("BBBAAAAA", "B----AAA", size=size)
            text = trace(0xfd, 0xf1, 0x08, size=size)
            for line in (text.rstrip(), text, text.replace("\n", "\r\n")):
                report = analyze(BytesIO(pcap(rows)), HOST, PEER, MACS, 8, size, peer_trace=line)
                stages = dict(not_seen=[1], arrived_no_output=[2], output_error=[3], output_accepted_locally=[4])
                self.assertEqual(report["peer_trace"], dict(missing_by_stage=stages, ambiguous_requests=[]))
                self.assertEqual([p["peer_stage"] for p in report["probes"][1:5]], list(stages))
                self.assertEqual(report["probes"][0]["peer_stage"], "output_accepted_locally")
                self.assertEqual((report["missing_old"], report["missing_new"]), ([1, 2], [3, 4]))
                self.assertNotIn(str(fixture["IDENT"]), json.dumps(report))

    def test_peer_trace_rejections(self):
        rows = timeline()
        valid = trace(0xff, 0xff)
        for line in ("", valid * 2, valid + "\n", "> " + valid, valid.replace("conflict=0", "conflict=1"),
                     valid.replace("ff", "FF"), valid.replace("rx=0", "rx="), valid.replace("id=", "id=0"),
                     trace(0xff, 0xff, ident=123), trace(0xff, 0xff, size=1232), trace(0x1ff, 0xff),
                     trace(0xff, 0xff, 2), trace(0xfd, 0xff), trace(0xfd, 0xfd, 2),
                     trace(0xfe, 0xfe), trace(0xff, 0xfe), trace(0xff, 0xfe, 1)):
            with self.subTest(line=line), self.assertRaises(ValueError):
                analyze(BytesIO(pcap(rows)), HOST, PEER, MACS, 8, 8, peer_trace=line)
        with self.assertRaises(ValueError):
            analyze(BytesIO(pcap(timeline(replies="--------"))), HOST, PEER, MACS, 8, 8, peer_trace=trace(0, 0))

    def test_peer_trace_mask_boundary(self):
        full = (1 << 64) - 1
        rows = timeline("B" * 32 + "A" * 32, "B" * 32 + "A" * 31 + "-")
        result = analyze(BytesIO(pcap(rows)), HOST, PEER, MACS, 64, 8,
                         peer_trace=trace(full, full >> 1, 1 << 63))
        self.assertEqual(result["peer_trace"]["missing_by_stage"]["output_error"], [63])
        rows = timeline("B" * 32 + "A" * 33, "B" * 32 + "A" * 32 + "-")
        self.assertEqual(check(rows, count=65)["requests"], 65)
        with self.assertRaises(ValueError):
            analyze(BytesIO(pcap(rows)), HOST, PEER, MACS, 65, 8, peer_trace=trace(full, full))

    def test_cli_same_host_loss_two_possible_ingresses(self):
        # Identical host observations can be consistent with two wired paths.
        with tempfile.TemporaryDirectory() as tmp:
            tap, ping = Path(tmp) / "tap.pcap", Path(tmp) / "host.ping"
            rtts = [25] * 24
            rtts[9] = None
            text = capture(8, BASE // S % 86400 - 43200, rtts)
            ping.write_text(text.replace("fd01::1", str(HOST)).replace("fd02::2", str(PEER)))
            cmd = [sys.executable, str(fixture["TOOLS"] / "handoff_wire.py"), str(tap), str(HOST), str(PEER),
                   "--macs", *MACS, "--count", "24", "--ping", str(ping),
                   "--withdraw-ns", str(BASE + 8 * S + 500 * MS)]
            for switch in (9, 10):
                paths = "B" * switch + "A" * (24 - switch)
                tap.write_bytes(pcap(timeline(paths, "B" * 9 + "-" + "A" * 14)))
                result = subprocess.run(cmd, text=True, capture_output=True, check=True)
                self.assertFalse(any(s in result.stdout + result.stderr for s in (str(HOST), str(PEER), *MACS)))
                report = json.loads(result.stdout)
                self.assertEqual(report["missing_old"], [9] if switch == 10 else [])
                self.assertEqual(report["missing_new"], [9] if switch == 9 else [])
                self.assertFalse(report["probes"][9]["sent_before_withdrawal"])
            original = ping.read_text()
            ping.write_text(original.replace("hlim=62", "hlim=254", 1))
            rejected = subprocess.run(cmd, capture_output=True)
            self.assertEqual(rejected.returncode, 2)
            self.assertFalse(rejected.stdout)
            ping.write_text(original)
            rows = timeline(paths, "B" * 9 + "-" + "A" * 14)
            del rows[9, 0]
            tap.write_bytes(pcap(rows))
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 2)
            result = subprocess.run(cmd + ["--diagnose-gaps"], text=True, capture_output=True, check=True)
            self.assertFalse(any(s in result.stdout + result.stderr for s in (str(HOST), str(PEER), *MACS)))
            report = json.loads(result.stdout)
            self.assertTrue(report["diagnostic"])
            self.assertFalse(report["sustained"])
            self.assertEqual((report["requests"], report["host_transmitted"], report["replies"]), (23, 24, 23))
            self.assertEqual(report["unobserved_requests"], [9])
            self.assertEqual(report["first_new_request"], 10)
            self.assertEqual(report["changes"], [])
            self.assertEqual(report["missing_old"] + report["missing_new"], [])
            self.assertEqual(report["probes"][9], dict(seq=9, request=None, reply=None, sent_ns=None,
                                                       rtt_ns=None, sent_before_withdrawal=None, crossed_withdrawal=None))
            path = Path(tmp) / "peer.txt"
            traced = cmd + ["--peer-trace", str(path)]
            full = (1 << 24) - 1
            for mask, stage in ((full, "output_accepted_locally"), (full ^ (1 << 9), "not_seen")):
                path.write_text(trace(mask, mask))
                self.assertEqual(subprocess.run(traced, capture_output=True).returncode, 2)
                result = subprocess.run(traced + ["--diagnose-gaps"], text=True, capture_output=True, check=True)
                report = json.loads(result.stdout)
                self.assertEqual(report["peer_trace"]["ambiguous_requests"], [9])
                self.assertFalse(any(report["peer_trace"]["missing_by_stage"].values()))
                self.assertEqual(report["probes"][9]["peer_stage"], stage)
                self.assertIsNone(report["probes"][9]["request"])
            path.write_text("private-marker\n")
            result = subprocess.run(traced + ["--diagnose-gaps"], text=True, capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("private-marker", result.stderr + result.stdout)
            result = subprocess.run(cmd + ["--diagnose-gaps", "--zone", "invalid/private-marker"],
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("private-marker", result.stderr)

    def test_gap_diagnostics(self):
        def diagnose(rows, missing=(1, 2, 3, 5, 6), size=8):
            log = None
            if missing is not None:
                log = capture(size, BASE // S % 86400 - 43200, [None if i in missing else 25 for i in range(8)])
                log = log.replace("fd01::1", str(HOST)).replace("fd02::2", str(PEER))
            return analyze(BytesIO(pcap(rows)), HOST, PEER, MACS, 8, size, ping=log, diagnose_gaps=True)

        complete = timeline("BBBBAAAA", "BBBBAAAA")
        self.assertTrue(check(complete)["sustained"])
        self.assertFalse(diagnose(complete, ())["sustained"])
        for size in (8, 1232):
            rows = timeline("BBBBAAAA", "B---A--A", size=size)
            self.assertFalse(diagnose(rows, size=size)["sustained"])
            for i in (2, 3, 5):
                del rows[i, 0]
            report = diagnose(rows, size=size)
            self.assertEqual(report["unobserved_requests"], [2, 3, 5])
            self.assertEqual(report["missing_old"], [1])
            self.assertEqual(report["missing_new"], [6])
            self.assertEqual(report["paths"], {"old->old": 1, "new->new": 2})
            self.assertEqual(report["probes"][4]["sent_ns"], 4 * S)
            for missing in (None, (1, 3, 5, 6), (1, 2, 3, 4, 5, 6)):
                with self.subTest(missing=missing), self.assertRaises(ValueError):
                    diagnose(rows, missing, size)

        rows = timeline("BBBBAAAA", "B---A--A")
        del rows[2, 0]
        self.assertEqual(diagnose(rows)["changes"], [4])
        for seq in (0, 7):
            incomplete = dict(rows)
            del incomplete[seq, 0], incomplete[seq, 1]
            with self.subTest(boundary=seq), self.assertRaises(ValueError):
                diagnose(incomplete, (1, 2, 3, 5, 6, seq))
        for packet in (echo(2, True, data=bytes(8)), rows[1, 0][1], rows[3, 0][1]):
            with self.subTest(orphan_or_duplicate=packet[:6]), self.assertRaises(ValueError):
                diagnose(dict(rows, extra=(BASE + 2 * S, packet)))
        # Only the first and last probes have replies. Shift the middle
        # request to test both edges of a three-second gap independently.
        rows = timeline("BBBBAAAA", "B------A")
        for i in (1, 2, 4, 5, 6):
            del rows[i, 0]
        for offset in (-300 * MS, 300 * MS, -300 * MS - 1, 300 * MS + 1):
            rows[3, 0] = BASE + 3 * S + offset, rows[3, 0][1]
            if abs(offset) <= 300 * MS:
                self.assertEqual(diagnose(rows, range(1, 7))["requests"], 3)
            else:
                with self.subTest(offset=offset), self.assertRaises(ValueError):
                    diagnose(rows, range(1, 7))

    def test_host_timeout_order(self):
        def compare(base, notice_us, *, gap=False):
            rows = timeline()
            if gap:
                del rows[4, 0]
            rows = {key: (stamp - BASE + base, data) for key, (stamp, data) in rows.items()}
            log = capture(8, base // S % 86400 - 43200, [25, None, 25, 25, None, 25, 25, 25])
            lines = log.replace("fd01::1", str(HOST)).replace("fd02::2", str(PEER)).splitlines()
            stamp = datetime.fromtimestamp((base + notice_us * 1000) / S, timezone.utc)
            # Insert this notice before the next recorded reply.
            index = 2 if notice_us < 2_000_000 else 4
            lines.insert(index, f"{stamp:%H:%M:%S.%f} Request timeout for seq 4")
            return analyze(BytesIO(pcap(rows)), HOST, PEER, MACS, 8, 8,
                           ping="\n".join(lines) + "\n", diagnose_gaps=gap)

        for base in (BASE, (BASE // S // 86400 * 86400 - 4) * S):
            # Normal macOS interim notice near the next send. Test the
            # clock tolerance separately, including across local midnight.
            self.assertTrue(compare(base, 5_000_000)["sustained"])
            self.assertTrue(compare(base, 3_880_000)["sustained"])
            for early in (525_000, 3_879_999):
                with self.assertRaisesRegex(ValueError, "timeout precedes"):
                    compare(base, early)
            self.assertEqual(compare(base, 5_000_000, gap=True)["unobserved_requests"], [4])

    def test_host_timeout_then_reordered_reply(self):
        rows = timeline("BBBAAAAA", "BBBAAAAA")
        rows[0, 1] = BASE + 1500 * MS, rows[0, 1][1]
        log = capture(8, BASE // S % 86400 - 43200, [1500] + [25] * 7)
        lines = log.replace("fd01::1", str(HOST)).replace("fd02::2", str(PEER)).splitlines()
        stamp = datetime.fromtimestamp(BASE // S + 1, timezone.utc)
        lines[1:3] = [f"{stamp:%H:%M:%S.%f} Request timeout for seq 0", lines[2], lines[1]]
        result = analyze(BytesIO(pcap(rows)), HOST, PEER, MACS, 8, 8, ping="\n".join(lines) + "\n")
        self.assertEqual(result["replies"], 8)
        self.assertEqual(result["probes"][0]["rtt_ns"], 1500 * MS)

    def test_host_comparison(self):
        for size in (8, 1232):
            def host_log(start=0, delay=25, missing=(1, 4)):
                rtts = [None if i in missing else delay for i in range(8)]
                text = capture(size, BASE // S % 86400 - 43200 + start, rtts)
                return text.replace("fd01::1", str(HOST)).replace("fd02::2", str(PEER))

            def compare(log, zone="UTC"):
                return analyze(BytesIO(pcap(timeline(size=size))), HOST, PEER, MACS, 8, size,
                               ping=log, zone=zone)["host_comparison"]

            with self.assertRaisesRegex(ValueError, "hop limits disagree"):
                compare(host_log().replace("hlim=62", "hlim=254", 1))
            self.assertEqual(compare(host_log()), dict(max_arrival_difference_us=0, max_rtt_difference_us=0))
            self.assertEqual(compare(host_log(-8 * 3600), "America/Los_Angeles")["max_arrival_difference_us"], 0)
            self.assertEqual(compare(host_log(.08, 45))["max_arrival_difference_us"], 100000)
            for log in (host_log(missing=(1, 5)), host_log(.101), host_log(delay=46),
                        host_log().replace(str(PEER), "fd02::123"), host_log().replace("25.000/", "26.000/")):
                with self.assertRaises(ValueError):
                    compare(log)

    def test_both_directions_with_reordered_replies(self):
        for size in (8, 1232):
            rows = timeline(size=size)
            # Reply to old ingress probe 2 arrives via new after probe 3's old return.
            rows[2, 1] = BASE + 3200 * MS, rows[2, 1][1]
            report = check(rows, size=size)
            self.assertEqual(report["first_new_request"], 3)
            self.assertEqual(report["missing_old"], [1])
            self.assertEqual(report["missing_new"], [4])
            self.assertEqual(report["paths"], {"old->old": 1, "old->new": 1, "new->old": 1, "new->new": 3})
            self.assertIs(report["sustained"], True)

    def test_no_handoff(self):
        for path, first, key in (("A", 0, "new->new"), ("B", None, "old->old")):
            for count in (1, 8):
                report = check(timeline(path * count, path * count), count)
                self.assertEqual(report["paths"], {key: count})
                self.assertEqual(report["first_new_request"], first)
                self.assertIs(report["sustained"], False)

    def test_withdrawal_between_request_and_reply(self):
        rows = timeline()
        rows[2, 1] = BASE + 3200 * MS, rows[2, 1][1]

        def observed(stamp):
            return analyze(BytesIO(pcap(rows)), HOST, PEER, MACS, 8, 8, withdraw_ns=stamp)

        report = observed(BASE + 2500 * MS)
        self.assertEqual(report["changes"], [3])
        self.assertEqual([p["seq"] for p in report["probes"] if p["sent_before_withdrawal"]], [0, 1, 2])
        self.assertEqual([p["seq"] for p in report["probes"] if p["crossed_withdrawal"]], [2])
        self.assertEqual(report["probes"][2]["rtt_ns"], 1200 * MS)
        self.assertIsNone(report["probes"][1]["rtt_ns"])
        for stamp in (BASE - MS, BASE + 8 * S, BASE + 2 * S, BASE + 3200 * MS):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                observed(stamp)

    def test_reversal_or_insufficient_final_evidence(self):
        for requests, replies in (("BBABAAAA", "BBABAAAA"), ("BBBBBBBA", "BBBBBBBA"),
                                  ("BBBBAAAA", "BBBBAA-A"), ("BBBBAAAA", "BBBBAAAB"),
                                  ("BBBBAAAA", "BBBBAABA"), ("BBBBAAAA", "BBBBAAA-")):
            with self.subTest(requests=requests, replies=replies):
                self.assertIs(check(timeline(requests, replies))["sustained"], False)

    def test_spacing_boundaries(self):
        for step in (900 * MS, 1100 * MS):
            self.assertTrue(check(timeline(step=step))["sustained"])
        for step in (900 * MS - 1, 1100 * MS + 1):
            with self.subTest(step=step), self.assertRaises(ValueError):
                check(timeline(step=step))

    def test_count_size_sequence(self):
        for count, size in ((0, 8), (65537, 8), (7, 8), (9, 8), (8, 1232), (8, 56)):
            with self.subTest(count=count, size=size), self.assertRaises(ValueError):
                check(timeline(), count, size)
        with self.assertRaises(ValueError):
            check(timeline(size=56), size=56)
        for seq in (0, 2, 7):
            rows = timeline()
            del rows[seq, 0]
            with self.subTest(missing=seq), self.assertRaises(ValueError):
                check(rows)
        for seq in (1, 8):
            rows = timeline()
            rows[2, 0] = rows[2, 0][0], echo(2, gateway=B, seq=seq, data=bytes(8))
            with self.subTest(seq=seq), self.assertRaises(ValueError):
                check(rows)

    def test_echo_integrity(self):
        for reply in (0, 1):
            key = (2, reply)
            stamp, raw = timeline()[key]
            rows = timeline()
            rows["duplicate"] = stamp + MS, raw
            with self.assertRaises(ValueError):
                check(rows)
            for changed in (raw[:-1] + bytes([raw[-1] ^ 1]),
                            echo(2, reply, gateway=B, data=bytes(8)),
                            echo(2, reply, gateway=B, data=bytes(1232)),
                            echo(2, reply, gateway=B, data=raw[-8:], ident=42),
                            echo(2, reply, gateway=bytes.fromhex("0200000000ff"), data=raw[-8:])):
                rows = timeline()
                rows[key] = stamp, changed
                with self.subTest(reply=reply, changed=changed[:14]), self.assertRaises(ValueError):
                    check(rows)


if __name__ == "__main__":
    unittest.main()
