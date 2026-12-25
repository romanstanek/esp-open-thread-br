"""Synthetic campaign and simultaneous tap evidence. Never access a device."""
import json
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
from handoff_taps import (concurrent_secondary, survivor_window, inspect_edge, inspect_restoration,
                          inventory, low_through_stop, review_taps, withdrawal_counts)
from handoff_peers import BOARDS, build_directory, digest
from qualify_fleet import SCOPE
from handoff_rotation import MODES, RESTORE_FILES, review_campaign, schedule
from handoff_preflight import scan
from mdns_pcap import _frames
from handoff_tap_fixture import INVENTORY, _midnight, _wire, make_tap

all_passes = runpy.run_path(str(HERE / "handoff_trial.py"))["all_passes"]


def check_trace_coverage(result, local):
    """The fixture switches at sequence 10 and has no missing or rejected replies."""
    edges = local["admission_trials"]
    paths = local["path_trials"]
    assert result["admission_trials"] == edges and result["path_trials"] == paths
    assert result["return_trials"] == local["return_trials"]
    # Every supported survivor appears equally often in 24- and 36-ping trains.
    assert result["admitted_primary"] == 20 * edges
    assert result["admitted_secondary"] == 2 * edges
    assert result["peer_outputs"] == 32 * paths and result["rejected_replies"] == 0
    assert len(result["events"]) == 48
    assert sum("admit_trace" in row for row in result["events"].values()) == edges
    assert sum("return_trace" in row for row in result["events"].values()) == result["return_trials"]
    for key, row in result["events"].items():
        mode = key.split("/")[0]
        if "admit_trace" in row:
            assert row["admit_trace"] == dict(admitted=list(range(10, MODES[mode])), unconfirmed=[])
        assert ("peer_trace" in row) == ("drop_trace" in row) == bool(paths)
        if paths:
            assert row["peer_outputs"] == MODES[mode] + (4 if mode == "staged" else 0)
            assert row["missing_paths"] == [] and row["peer_trace"]["ambiguous_requests"] == []
            assert not any(row["peer_trace"]["missing_by_stage"].values())
            assert row["drop_trace"] == dict(rejected=[], first_seq=0, first_us=0)
        if "return_trace" in row:
            trace = row["return_trace"]
            assert paths and trace["router"] == "new"
            assert trace["seen"] == trace["admitted"] == trace["accepted"] == list(range(10, MODES[mode]))
            assert trace["failed"] == [] and not any(trace["missing_by_stage"].values())


def write_taps(campaign, taps):
    taps.mkdir()
    (taps / "inventory.json").write_text(json.dumps(INVENTORY))
    for mode in MODES:
        for alternate in (False, True):
            session = mode + ("-alternate" if alternate else "-first")
            (taps / session).mkdir()
            for a, b, _ in schedule(alternate):
                stem = campaign / session / ("session-" + a + b)
                data = make_tap(stem.with_suffix(".ping").read_text(), a, b, staged=mode == "staged",
                                other=stem.with_suffix(".other").read_text() if mode == "staged" else None,
                                after=stem.with_suffix(".after").read_text() if mode == "staged" else None,
                                large=stem.with_suffix(".large").read_text())
                (taps / session / (stem.name + ".pcap")).write_bytes(data)

            # Include both MTU trains on one tap. The return gateway may
            # differ from the selected ingress, as in the synthetic counters.
            rows = {}
            records = (campaign / session / "restored.jsonl").read_text().splitlines()
            macs = {k: bytes.fromhex(v["mac"].replace(":", "")) for k, v in INVENTORY["routers"].items()}
            for i, line in enumerate(records):
                peer, _, ingress, before, _, after = json.loads(line)
                log = scan((campaign / session / RESTORE_FILES[peer]).read_text(), 1232, preflight=True)
                returns = [k for k, old, new in zip("mp", before, after) for _ in range(new[1] - old[1])]
                assert len(returns) == log.sent == 3
                for seq, egress in enumerate(returns):
                    send = _midnight * 1_000_000 + log.sends_us[seq]
                    arrival = send + round(log.rtts_ms[seq] * 1000)
                    opts = dict(host=log.pair[0], peer=log.pair[1], ident=_wire["IDENT"] + 2 + i,
                                data=struct.pack("!II", *divmod(send, 1_000_000)) + bytes(1232 - 8))
                    rows[i, seq, False] = send * 1000, _wire["echo"](seq, gateway=macs[ingress], **opts)
                    rows[i, seq, True] = arrival * 1000, _wire["echo"](
                        seq, True, gateway=macs[egress], hops=log.hop_limits[seq], **opts)
            (taps / session / "restored.pcap").write_bytes(_wire["pcap"](rows))


class CampaignTap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        cls.local = all_passes(cls.root)
        cls.campaign, cls.taps = cls.root / "campaign", cls.root / "taps"
        write_taps(cls.campaign, cls.taps)
        cls.stem = cls.campaign / "staged-first/session-mp"
        cls.large = cls.stem.with_suffix(".large").read_text()
        cls.ping = cls.stem.with_suffix(".ping").read_text()

    def edge(self, data):
        path = self.root / "test.pcap"
        path.write_bytes(data)
        return inspect_edge(self.stem, path, INVENTORY, "staged", "m", "p", "UTC")[0]

    def test_campaign(self):
        result = review_taps(self.campaign, self.taps, self.root, zone="UTC")
        check_trace_coverage(result, self.local)
        self.assertEqual((result["trials"], result["sustained"], result["final_on_survivor"],
                          result["staged_guard_on_survivor"]), (48, 48, 48, 24))
        self.assertEqual((result["preflight_replies"], result["small_requests"], result["small_replies"]),
                         (144, 1440, 1440))
        self.assertEqual(result["uninterrupted_after_stop"], 24)
        for name, event in result["events"].items():
            staged = name.startswith("staged/")
            window = event["survivor_window"]
            self.assertEqual(window["requests"], 13 if staged else 15)
            self.assertEqual(window["exceptions"], [] if staged else [9])
            self.assertEqual(window["final_streak"], 13 if staged else 14)
            self.assertEqual(window["final_start_seq"], 23 if staged else 10)
        self.assertEqual(result["staged_overlap_on_survivor"], 24)
        self.assertEqual(result["concurrent_secondary_replies"], 96)
        self.assertEqual(result["staged_low_rio_before_overlap"], 24)
        self.assertEqual(result["stale_forwarding"], 24)
        self.assertEqual(result["secondary_replies"], 96)
        self.assertEqual(result["post_stop_replies"], 72)
        self.assertEqual(len(result["restored_transit"]), 4)
        for peers in result["restored_transit"].values():
            self.assertEqual(peers, {"s": dict(gateway="m", replies=dict(m=0, p=3)),
                                     "w": dict(gateway="m", replies=dict(m=3, p=0))})
        for mode, counts in result["withdrawal_counts"].items():
            self.assertEqual(counts["trials"], 24)
            self.assertEqual(counts["old_requests_after"], 24 if mode == "immediate" else 0)
            self.assertEqual(counts["old_replies_after"], counts["old_requests_after"])
            self.assertEqual(counts["replies_crossing"], 0)
            self.assertFalse(any(n for k, n in counts.items() if k.startswith("missing_")))
        output = subprocess.check_output([sys.executable, HERE.parent / "tools/handoff_taps.py",
                                          self.campaign, self.taps, "--build-root", self.root, "--zone", "UTC"])
        self.assertEqual(json.loads(output), result)
        for key, row in result["events"].items():
            self.assertEqual(row["secondary_replies"], 4 if key.startswith("staged") else 0)
            self.assertEqual(row["concurrent_secondary_seqs"], [0, 1, 2, 3] if key.startswith("staged") else None)
            self.assertEqual(row["post_stop_replies"], 3 if key.startswith("staged") else 0)
            self.assertEqual(row["first_new_request"], 10)
            self.assertEqual(row["preflight_paths"], {"old->old": 3})
            self.assertGreater(row["withdrawal_ra"]["command_to_ra_ns"], 0)
            self.assertEqual(row["withdrawal_ra"]["old_requests_after"],
                             [] if key.startswith("staged") else [9])
        for private in ("fe80:", "fd11:", "fd22:", INVENTORY["host"], str(self.root), "17672688"):
            self.assertNotIn(private, json.dumps(result))

    def test_partial_admission_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            local = all_passes(root, admissions="p")
            campaign, taps = root / "campaign", root / "taps"
            write_taps(campaign, taps)
            result = review_taps(campaign, taps, root, zone="UTC")
            check_trace_coverage(result, local)
            for key, row in result["events"].items():
                self.assertEqual("admit_trace" in row, "->p@" in key)

    def test_survivor_admissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            local = all_passes(root, admissions=tuple(BOARDS))
            campaign, taps = root / "campaign", root / "taps"
            write_taps(campaign, taps)

            def review():
                return review_taps(campaign, taps, root, zone="UTC")

            result = review()
            check_trace_coverage(result, local)
            self.assertEqual(result["admission_trials"], 48)
            self.assertEqual(result["admitted_primary"], 960)
            self.assertEqual(result["admitted_secondary"], 96)
            self.assertEqual(result["path_trials"], 48)
            self.assertEqual(result["peer_outputs"], 1536)
            ident = _wire["IDENT"]
            path = campaign / "staged-first/session-mp.admit"
            text = path.read_text()

            def reject(sidecar, changed):
                original = sidecar.read_text()
                self.assertNotEqual(changed, original)
                try:
                    if changed is None:
                        sidecar.unlink()
                    else:
                        sidecar.write_text(changed)
                    with self.assertRaises(ValueError):
                        review()
                finally:
                    sidecar.write_text(original)

            for suffix, count, stream in ((".peer", 36, ident), (".second", 4, ident + 2)):
                peer = path.with_suffix(suffix)
                record = peer.read_text()
                mask = (1 << count) - 1
                with self.subTest(peer=suffix):
                    reject(peer, None)
                    reject(peer, record.removeprefix("peer_trace=armed\n"))
                    reject(peer, record.replace(f"id={stream} ", f"id={stream + 1} "))
                    # Shift both masks together, preserving their cardinality.
                    reject(peer, record.replace(f"{mask:016x}", f"{mask << 1:016x}"))
                    reject(peer, record.replace(f"ok={mask:016x}", f"ok={mask - 1:016x}"))
                    # The two console records agree with each other but the
                    # packet identifier still has to match the Ethernet tap.
                    path.write_text(text.replace(f"id={stream} ", f"id={stream + 1} "))
                    try:
                        reject(peer, record.replace(f"id={stream} ", f"id={stream + 1} "))
                    finally:
                        path.write_text(text)

            drop = path.with_suffix(".drop")
            reject(drop, None)
            # Sequence 24 was answered after withdrawal, so a rejection of
            # that same reply would contradict the wire observation.
            reject(drop, f"drop_trace=armed\ndrop_trace=end id={ident} payload=8 "
                         f"rejected={1 << 24:016x} first_seq=24 first_us=1800000 conflict=0\n")

            # Only sequences 10..35 entered the survivor. The secondary
            # train uses its own identifier and all four sequences.
            bits = (1 << 36) - (1 << 10)
            for field, replacement in (
                    (f"x={bits:016x}", f"x={bits >> 1:016x}"),
                    (f"x={bits:016x}", f"x={bits ^ (1 << 10):016x}"),
                    ("y=000000000000000f", "y=000000000000000e"),
                    ("y=000000000000000f", "y=000000000000001f"),
                    (f"x_id={ident}", f"x_id={ident + 1}"),
                    (f"y_id={ident + 2}", f"y_id={ident + 3}"),
                    ("y_payload=8", "y_payload=1232"),
                    ("conflict=0", "conflict=1"),
                    ("admit_trace=armed\n", "")):
                with self.subTest(field=field, replacement=replacement):
                    self.assertIn(field, text)
                    reject(path, text.replace(field, replacement))
            reject(path, None)
            immediate = campaign / "immediate-first/session-mp.admit"
            idle = "y_id=0 y_payload=0 y=0000000000000000"
            active = f"y_id={ident + 2} y_payload=8 y=000000000000000f"
            self.assertIn(idle, immediate.read_text())
            reject(immediate, immediate.read_text().replace(idle, active))
            # An immediate handoff never issues a secondary train.
            extra = immediate.with_suffix(".second")
            self.assertFalse(extra.exists())
            extra.write_bytes(path.with_suffix(".second").read_bytes())
            with self.assertRaises(ValueError):
                review()

    def test_survivor_return_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            local = all_passes(root, admissions=BOARDS, returns=BOARDS)
            campaign, taps = root / "campaign", root / "taps"
            write_taps(campaign, taps)
            result = review_taps(campaign, taps, root, zone="UTC")
            check_trace_coverage(result, local)
            self.assertEqual(result["return_trials"], 48)
            path = campaign / "staged-first/session-mp.return"
            text = path.read_text()
            # A missing observation of a reply on B or a claim on A's
            # reply can be locally consistent until compared with the tap.
            mask = (1 << 36) - (1 << 10)
            for bit in (9, 24):
                changed = text.replace(f"{mask:016x}", f"{mask ^ (1 << bit):016x}")
                self.assertNotEqual(text, changed)
                path.write_text(changed)
                with self.subTest(bit=bit), self.assertRaises(ValueError):
                    review_taps(campaign, taps, root, zone="UTC")
            path.unlink()
            with self.assertRaises(ValueError):
                review_taps(campaign, taps, root, zone="UTC")

    def test_same_wire_loss_different_peer_evidence(self):
        # Keep the host log and tap identical while changing only the
        # observations at the three boards handling the primary train.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            all_passes(root, admissions=tuple(BOARDS))
            stem = root / "campaign/staged-first/session-mp"
            ping = stem.with_suffix(".ping")
            text = "".join(line for line in ping.read_text().splitlines(keepends=True)
                           if "icmp_seq=24 " not in line)
            ping.write_text(text.replace("36 packets received, 0.0%", "35 packets received, 2.8%"))
            tap = root / "edge.pcap"
            tap.write_bytes(make_tap(ping.read_text(), "m", "p", staged=True,
                                     large=stem.with_suffix(".large").read_text(),
                                     other=stem.with_suffix(".other").read_text(),
                                     after=stem.with_suffix(".after").read_text()))
            admit, peer, drop = (stem.with_suffix(ext) for ext in (".admit", ".peer", ".drop"))
            original, empty = admit.read_text(), drop.read_text()
            ident = _wire["IDENT"]
            bit, full = 1 << 24, (1 << 36) - 1
            bits = full & ~0x3ff
            returning = stem.with_suffix(".return")

            def observe_return(seen, admitted, accepted, failed):
                returning.write_text(f"return_trace=armed\nreturn_trace=end id={ident} payload=8 "
                                     f"seen={seen:016x} admitted={admitted:016x} accepted={accepted:016x} "
                                     f"failed={failed:016x} elapsed_us=36000000 conflict=0\n")
                return inspect_edge(stem, tap, INVENTORY, "staged", "m", "p", "UTC", secondary=True)[0]

            for stage, admitted, rejected in (
                    ("not_seen", False, False), ("not_seen", True, False),
                    ("arrived_no_output", True, False), ("output_error", True, False),
                    ("output_accepted_locally", True, False), ("output_accepted_locally", True, True)):
                with self.subTest(stage=stage, admitted=admitted, rejected=rejected):
                    returning.unlink(missing_ok=True)
                    admit.write_text(original if admitted else
                                     original.replace(f"x={bits:016x}", f"x={bits ^ bit:016x}"))
                    rx = full ^ bit if stage == "not_seen" else full
                    ok = full if stage == "output_accepted_locally" else full ^ bit
                    err = bit if stage == "output_error" else 0
                    peer.write_text(f"peer_trace=armed\npeer_trace=end id={ident} payload=8 "
                                    f"rx={rx:016x} ok={ok:016x} err={err:016x} conflict=0\n")
                    drop.write_text(empty if not rejected else
                                    f"drop_trace=armed\ndrop_trace=end id={ident} payload=8 "
                                    f"rejected={bit:016x} first_seq=24 first_us=2100000 conflict=0\n")
                    event, _, _ = inspect_edge(stem, tap, INVENTORY, "staged", "m", "p", "UTC", secondary=True)
                    self.assertEqual(event["missing_paths"], [
                        dict(seq=24, ingress="new", peer=stage, survivor_admitted=admitted,
                             departing_rejected=rejected)])
                    self.assertEqual(event["peer_outputs"], 39 + (stage == "output_accepted_locally"))
                    if stage != "output_accepted_locally" or rejected:
                        with self.assertRaises(ValueError):
                            observe_return(bits, bits, bits, 0)
                    else:
                        absent = bits ^ bit
                        for name, masks in (
                                ("not_seen", (absent, absent, absent, 0)),
                                ("rejected_before_admission", (bits, absent, absent, 0)),
                                ("admitted_no_output", (bits, bits, absent, 0)),
                                ("output_error", (bits, bits, absent, bit)),
                                ("output_accepted_locally", (bits, bits, bits, 0))):
                            with self.subTest(return_stage=name):
                                observed = observe_return(*masks)
                                self.assertEqual(observed["missing_paths"],
                                                 [dict(event["missing_paths"][0], return_stage=name)])
                                self.assertEqual(observed["return_trace"]["missing_by_stage"][name], [24])
                    returning.unlink(missing_ok=True)
                    if rejected:
                        # Seq 24 was sent about two seconds after stop. A
                        # rejection cannot precede that request or occur
                        # after the enclosing survivor trace has closed.
                        valid = drop.read_text()
                        for delay in (1, 20_000_000, 4294967295):
                            with self.subTest(first_us=delay):
                                drop.write_text(valid.replace("first_us=2100000", f"first_us={delay}"))
                                with self.assertRaises(ValueError):
                                    inspect_edge(stem, tap, INVENTORY, "staged", "m", "p", "UTC", secondary=True)

    def test_pin_requires_selected_fleet(self):
        fixtures = runpy.run_path(str(HERE / "handoff_peers.py"))
        root = self.root / "qualified"
        rows = []
        for board in BOARDS.values():
            elf, _ = fixtures["fixture_build"](root, board)
            build = root / build_directory(board, True)
            rows.append(dict(board=board, profile="btmf", layout="factory", app_elf_sha256=digest(elf)))
            elf.parent.rename(build)
            (build / "CMakeCache.txt").write_text(fixtures["profile"](board, True))
        report = root / "build-fleet-qualification/report.json"
        report.parent.mkdir()
        report.write_text(json.dumps(dict(scope=SCOPE, checkout=dict(dirty=False, commit="1"*40), builds=rows)))
        pin = digest(report)
        result = review_taps(self.campaign, self.taps, root, zone="UTC", btmf=True, report_sha256=pin)
        self.assertEqual(result["candidate"]["report_sha256"], pin)
        for enabled, value in ((False, pin), (True, "0"*64)):
            with self.subTest(btmf=enabled), self.assertRaises(ValueError):
                review_taps(self.campaign, self.taps, root, zone="UTC", btmf=enabled, report_sha256=value)

    def test_reply_in_flight_at_withdrawal(self):
        # Request 23 leaves on the old path 20 ms before withdrawal.
        row = self.edge(make_tap(self.ping, "m", "p", staged=True, large=self.large,
                                 switch_seq=24, zero_ms=23020))
        counts = withdrawal_counts([row])
        self.assertEqual(counts["replies_crossing"], 1)
        self.assertEqual(counts["old_replies_after"], 1)
        self.assertEqual(counts["old_requests_after"], 0)
        self.assertEqual(counts["missing_old_before"], 0)
        self.assertFalse(row["guard_on_survivor"])

    def test_lost_reply_after_withdrawal(self):
        # Sequence 24 leaves through the survivor after the zero RIO.
        # The host and tap both miss its reply, then see normal traffic.
        ping = "".join(line for line in self.ping.splitlines(keepends=True) if "icmp_seq=24 " not in line)
        ping = ping.replace("36 packets received, 0.0%", "35 packets received, 2.8%")
        path = self.stem.with_suffix(".ping")
        self.addCleanup(path.write_text, self.ping)
        path.write_text(ping)
        row = self.edge(make_tap(ping, "m", "p", staged=True, large=self.large))
        self.assertEqual(row["missing_old"], [])
        self.assertEqual(row["missing_new"], [24])
        self.assertEqual(row["withdrawal_ra"]["missing_new_after"], [24])
        counts = withdrawal_counts([row])
        self.assertEqual(counts["missing_new_after"], 1)
        self.assertEqual(counts["missing_new_before"], 0)
        self.assertTrue(row["guard_on_survivor"])
        self.assertTrue(row["final_on_survivor"])
        with self.assertRaises(ValueError):
            self.edge(make_tap(self.ping, "m", "p", staged=True, large=self.large))

    def test_restored_paths(self):
        directory = self.campaign / "immediate-first"
        with (self.taps / directory.name / "restored.pcap").open("rb") as stream:
            rows = dict(enumerate(_frames(stream)))
        expected = {"s": dict(gateway="m", replies=dict(m=0, p=3)),
                    "w": dict(gateway="m", replies=dict(m=3, p=0))}

        def check(records, last=rows[0][0] - 1):
            capture = self.root / "test.pcap"
            capture.write_bytes(_wire["pcap"](records))
            return inspect_restoration(directory, capture, INVENTORY, "UTC", expected, last)

        stamp, request = rows[0]
        _, reply = rows[1]
        with self.assertRaisesRegex(ValueError, "request path"):
            check({**rows, 0: (stamp, reply[6:12] + request[6:])})
        with self.assertRaisesRegex(ValueError, "unordered"):
            check(rows, stamp)
        with self.assertRaisesRegex(ValueError, "stale restoration"):
            check({i: (t + 86400 * 10**9, f) for i, (t, f) in rows.items()})
        log = scan((directory / RESTORE_FILES["s"]).read_text(), 1232, preflight=True)
        extra = _wire["echo"](0, host=log.pair[0], peer=log.pair[1], gateway=request[:6],
                              data=bytes(8), ident=_wire["IDENT"] + 2)
        with self.assertRaisesRegex(ValueError, "unexpected payload size"):
            check({**rows, 12: (stamp - 1, extra)})
        with self.assertRaisesRegex(ValueError, "mixed restoration VLANs"):
            check({i: (t, f if i < 6 else f[:12] + bytes.fromhex("81000001") + f[12:])
                   for i, (t, f) in rows.items()})
        with self.assertRaisesRegex(ValueError, "missing sequences"):
            check({i: row for i, row in rows.items() if i != 11})
        split = {**rows, 1: (rows[1][0], reply[:6] + request[:6] + reply[12:])}
        with self.assertRaisesRegex(ValueError, "reply paths"):
            check(split)
        expected["s"]["replies"] = dict(m=1, p=2)
        self.assertEqual(check(split), (expected, rows[11][0]))

    def test_restored_final_reply_deadline(self):
        directory = self.campaign / "immediate-first"
        with (self.taps / directory.name / "restored.pcap").open("rb") as stream:
            rows = dict(enumerate(_frames(stream)))
        expected = {"s": dict(gateway="m", replies=dict(m=0, p=3)),
                    "w": dict(gateway="m", replies=dict(m=3, p=0))}
        path = directory / RESTORE_FILES["w"]
        self.addCleanup(path.write_bytes, path.read_bytes())
        log = scan(path.read_text(), 1232, preflight=True)
        capture = runpy.run_path(str(HERE / "handoff_preflight.py"))["capture"]
        text = capture(1232, log.sends_us[0] / 1e6 - 43200, [40, 40, 999])
        path.write_text(text.replace("fd01::1", str(log.pair[0])).replace("fd02::2", str(log.pair[1])))

        # Both variants agree with the host within clock tolerance. The
        # actual final reply still has to beat the wire deadline.
        def delayed(rtt_ns):
            tap = self.root / "restored-deadline.pcap"
            tap.write_bytes(_wire["pcap"]({**rows, 11: (rows[10][0] + rtt_ns, rows[11][1])}))
            return inspect_restoration(directory, tap, INVENTORY, "UTC", expected, rows[0][0] - 1)

        self.assertEqual(delayed(999_999_999), (expected, rows[10][0] + 999_999_999))
        with self.assertRaisesRegex(ValueError, "late restored reply"):
            delayed(1_000_000_000)

        text = capture(1232, log.sends_us[0] / 1e6 - 43200, [40, 40, 1000])
        path.write_text(text.replace("fd01::1", str(log.pair[0])).replace("fd02::2", str(log.pair[1])))
        with self.assertRaisesRegex(ValueError, "late restored reply"):
            delayed(999_999_999)

    def test_campaign_rejects_reuse_and_day_shift(self):
        a, b, _ = schedule(True)[-1]
        name = "staged-alternate/session-" + a + b
        capture = (self.taps / name).with_suffix(".pcap")
        timing = (self.campaign / name).with_suffix(".stop")
        restored = capture.with_name("restored.pcap")
        saved = restored.read_bytes()
        original, stop = capture.read_bytes(), timing.read_text()
        try:
            capture.unlink()
            capture.hardlink_to(self.taps / "staged-first" / capture.name)
            with self.assertRaisesRegex(ValueError, "reused tap"):
                review_taps(self.campaign, self.taps, self.root, zone="UTC")
            capture.unlink()
            shifted = bytearray(original)
            offset = 24
            while offset < len(shifted):
                sec, _, size, _ = struct.unpack_from("<4I", shifted, offset)
                struct.pack_into("<I", shifted, offset, sec + 86400)
                offset += 16 + size
            capture.write_bytes(shifted)
            with restored.open("rb") as stream:
                rows = {i: (t + 86400 * 10**9, f) for i, (t, f) in enumerate(_frames(stream))}
            restored.write_bytes(_wire["pcap"](rows))
            timing.write_text(json.dumps({k: t + 86400 * 10**9 for k, t in json.loads(stop).items()}))
            with self.assertRaisesRegex(ValueError, "exceeds board uptime"):
                review_taps(self.campaign, self.taps, self.root, zone="UTC")
        finally:
            capture.unlink(missing_ok=True)
            capture.write_bytes(original)
            restored.write_bytes(saved)
            timing.write_text(stop)

    def test_survivor_window(self):
        second = 10**9
        probes = [dict(seq=i, sent_ns=i * second, request="new", reply="new", rtt_ns=10, host_rtt_us=1)
                  for i in range(10)]
        # A crossing reply and a send exactly on the ACK margin do not count.
        probes[0]["rtt_ns"] = 900_000_000
        probes[3].update(reply=None, rtt_ns=None)
        probes[4]["request"] = "old"
        probes[5]["reply"] = "old"
        probes[6]["rtt_ns"] = second
        probes[7]["rtt_ns"] = second - 1
        window = survivor_window(probes, second // 2, 900_000_000)
        self.assertEqual(window, dict(requests=8, first_timely_seq=2, exceptions=[3, 4, 5, 6],
                                      final_streak=3, final_start_seq=7,
                                      final_first_reply_after_ra_ns=7_499_999_999))
        probes[7]["host_rtt_us"] = 1_000_000
        window = survivor_window(probes, second // 2, 900_000_000)
        self.assertEqual(window["exceptions"], [3, 4, 5, 6, 7])
        self.assertEqual(window["final_streak"], 2)
        # An advertisement later than the ACK sets the lower bound instead.
        probes[-1]["reply"] = "old"
        window = survivor_window(probes, 8 * second + 1, second)
        self.assertEqual(window, dict(requests=1, first_timely_seq=None, exceptions=[9],
                                      final_streak=0, final_start_seq=None, final_first_reply_after_ra_ns=None))
        self.assertEqual(survivor_window(probes, second, 9 * second)["requests"], 0)

    def test_staged_paths(self):
        delayed = self.edge(make_tap(self.ping, "m", "p", staged=True, large=self.large, switch_seq=23))
        self.assertFalse(delayed["guard_on_survivor"])
        self.assertTrue(delayed["final_on_survivor"])
        failed = self.edge(make_tap(self.ping, "m", "p", staged=True, large=self.large, switch_seq=36))
        self.assertFalse(failed["sustained"])
        self.assertFalse(failed["final_on_survivor"])

    def check_secondary_train(self, size, count):
        with (self.taps / "staged-first/session-mp.pcap").open("rb") as stream:
            rows = dict(enumerate(_frames(stream)))
        other = scan(self.stem.with_suffix(".other").read_text(), 8).pair[1].packed
        indexes = [i for i, (_, f) in rows.items() if len(f) == 62 + size and other in (f[22:38], f[38:54])]
        self.assertEqual(len(indexes), count * 2)

        def check(records):
            path = self.root / "secondary.pcap"
            path.write_bytes(_wire["pcap"](records))
            return inspect_edge(self.stem, path, INVENTORY, "staged", "m", "p", "UTC", secondary=True)

        for i in indexes[:2]:
            stamp, frame = rows[i]
            offset = 0 if frame[54] == 128 else 6
            old = bytes.fromhex(INVENTORY["routers"]["m"]["mac"].replace(":", ""))
            with self.subTest(index=i), self.assertRaisesRegex(ValueError, "survivor"):
                check({**rows, i: (stamp, frame[:offset] + old + frame[offset+6:])})
        with self.assertRaises(ValueError):
            check({i: row for i, row in rows.items() if i not in indexes})
        with self.assertRaises(ValueError):
            check({i: row for i, row in rows.items() if i != indexes[-1]})
        with self.assertRaisesRegex(ValueError, "VLAN"):
            check({i: (t, f[:12] + bytes.fromhex("81000001") + f[12:] if i in indexes else f)
                   for i, (t, f) in rows.items()})
        return check, rows, indexes

    def test_low_rio_freshness(self):
        second = 10**9

        def observed(*updates):
            return low_through_stop(updates, 8*second, 14*second, 22*second)

        self.assertFalse(observed((14*second, 30, 24)))
        self.assertFalse(observed((11*second, 11, 24)))
        self.assertFalse(observed((11*second, 30, 0), (11*second, 30, 24)))
        early = (11*second, 5, 24)
        self.assertFalse(observed(early, (16*second, 30, 24)))
        self.assertTrue(observed(early, (16*second-1, 30, 24)))

    def test_concurrent_secondary(self):
        first = dict(seq=14, sent_ns=14_000_000_000, rtt_ns=40_000_000, host_rtt_us=40_000,
                     request="new", reply="new")
        second = dict(first, seq=0, sent_ns=0)
        origin = 10**18
        start = origin + first["sent_ns"]
        for skew in (-50_000_000, -40_000_000, 40_000_000, 50_000_000):
            self.assertEqual(concurrent_secondary([first], origin, [second], start + skew), [])
        for skew in (-39_999_999, 0, 39_999_999):
            self.assertEqual(concurrent_secondary([first], origin, [second], start + skew), [0])
        for change in (dict(request="old"), dict(reply="old"), dict(reply=None, rtt_ns=None),
                       dict(host_rtt_us=1_000_000), dict(rtt_ns=1_000_000_000), dict(rtt_ns=0)):
            self.assertEqual(concurrent_secondary([dict(first, **change)], origin, [second], start), [])
            self.assertEqual(concurrent_secondary([first], origin, [dict(second, **change)], start), [])
        # A long secondary can overlap adjacent primary exchanges.
        next_ping = dict(first, seq=15, sent_ns=15_000_000_000)
        long_ping = dict(second, rtt_ns=990_000_000, host_rtt_us=990_000)
        self.assertEqual(concurrent_secondary([first, next_ping], origin, [long_ping], start + 20_000_000), [0])

    def test_steering_and_overlap(self):
        def replay(updates, switch=10):
            path = self.root / "steering.pcap"
            path.write_bytes(make_tap(self.ping, "m", "p", staged=True, large=self.large,
                                      other=self.stem.with_suffix(".other").read_text(),
                                      after=self.stem.with_suffix(".after").read_text(),
                                      updates=updates, switch_seq=switch))
            return inspect_edge(self.stem, path, INVENTORY, "staged", "m", "p", "UTC", secondary=True)[0]

        # A correct host path does not prove when or whether the RA was sent.
        for updates in ((), ((7000, 3),), ((11000, 0),), ((15000, 3),),
                        ((11000, 3), (17000, 0), (19000, 3))):
            with self.subTest(updates=updates):
                row = replay(updates)
                self.assertFalse(row["low_rio_before_overlap"])
                self.assertTrue(row["overlap_on_survivor"])
        row = replay(((11000, 3),), switch=15)
        self.assertTrue(row["low_rio_before_overlap"])
        self.assertFalse(row["overlap_on_survivor"])
        self.assertEqual(row["concurrent_secondary_seqs"], [1, 2, 3])
        self.assertTrue(row["guard_on_survivor"])

    def test_secondary_tap(self):
        check, rows, indexes = self.check_secondary_train(8, 4)
        self.assertEqual(check(rows)[0]["secondary_replies"], 4)
        with self.assertRaisesRegex(ValueError, "staged window"):
            check({i: (t + 86400 * 10**9 if i in indexes else t, f) for i, (t, f) in rows.items()})

    def test_post_stop_tap(self):
        check, rows, indexes = self.check_secondary_train(1232, 3)
        event, _, end = check(rows)
        self.assertEqual(event["post_stop_replies"], 3)
        self.assertEqual(end, rows[indexes[-1]][0])
        for shift in (-86400, 86400):
            with self.subTest(shift=shift), self.assertRaisesRegex(ValueError, "post-stop probes outside"):
                check({i: (t + shift * 10**9 if i in indexes else t, f) for i, (t, f) in rows.items()})
        path = self.stem.with_suffix(".after")
        self.addCleanup(path.write_bytes, path.read_bytes())
        path.write_text(self.large)
        with self.assertRaisesRegex(ValueError, "wrong post-stop endpoints"):
            check(rows)

    def test_post_stop_tap_deadline(self):
        check, rows, indexes = self.check_secondary_train(1232, 3)
        path = self.stem.with_suffix(".after")
        self.addCleanup(path.write_bytes, path.read_bytes())
        stream = scan(path.read_text(), 1232)
        capture = runpy.run_path(str(HERE / "handoff_preflight.py"))["capture"]
        # The host passes its deadline. All tap variants are within the
        # host comparison tolerance, so the wire deadline must stand alone.
        text = capture(1232, stream.sends_us[0] / 1e6 - 43200, [40, 40, 999])
        path.write_text(text.replace("fd01::1", str(stream.pair[0])).replace("fd02::2", str(stream.pair[1])))
        request, reply = indexes[-2:]

        def delayed(rtt_ns):
            return check({**rows, reply: (rows[request][0] + rtt_ns, rows[reply][1])})

        self.assertEqual(delayed(999_999_999)[0]["post_stop_replies"], 3)
        for rtt in (1_000_000_000, 1_001_000_000):
            with self.subTest(rtt=rtt), self.assertRaisesRegex(ValueError, "late post-stop reply"):
                delayed(rtt)

        text = capture(1232, stream.sends_us[0] / 1e6 - 43200, [40, 40, 1000])
        path.write_text(text.replace("fd01::1", str(stream.pair[0])).replace("fd02::2", str(stream.pair[1])))
        with self.assertRaisesRegex(ValueError, "late post-stop reply"):
            delayed(999_999_999)

    def test_conflicts(self):
        for data in (make_tap(self.ping, "m", "p", staged=True),
                     make_tap(self.ping, "m", "p", staged=True, large=self.large, preflight_days=-1),
                     make_tap(self.ping, "p", "m", staged=True, large=self.large),
                     make_tap(self.ping, "m", "p", zero_ms=21000, large=self.large),
                     make_tap(self.ping, "m", "p", staged=True, large=self.large)[:-1],
                     make_tap(self.ping.replace("hlim=254", "hlim=253"), "m", "p", staged=True,
                              large=self.large)):
            with self.assertRaises(ValueError):
                self.edge(data)

    def test_invalid_clocks(self):
        path = self.stem.with_suffix(".stop")
        original = path.read_text()
        timing = json.loads(original)
        data = make_tap(self.ping, "m", "p", staged=True, large=self.large)
        try:
            for bad in (dict(timing, command_ns=True), dict(timing, ack_ns=timing["launch_ns"]),
                        dict(timing, command_ns=timing["command_ns"] - 10**9),
                        {k: v + 86400 * 10**9 for k, v in timing.items()}):
                path.write_text(json.dumps(bad))
                with self.assertRaises(ValueError):
                    self.edge(data)
        finally:
            path.write_text(original)

    def test_inventory(self):
        path = self.root / "private.json"
        text = json.dumps(INVENTORY)
        for key in ("mac", "link_local"):
            path.write_text(text.replace(INVENTORY["routers"]["s"][key], INVENTORY["routers"]["m"][key]))
            with self.assertRaises(ValueError):
                inventory(path)
        script = HERE.parent / "tools/handoff_taps.py"
        proc = subprocess.run([sys.executable, script, self.campaign, self.root, "--zone", "UTC"],
                              text=True, capture_output=True)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn(str(self.root), proc.stderr)
        self.assertFalse(proc.stdout)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--fleet" and sys.argv[3] == "--report-sha256":
        builds, pin = Path(sys.argv[2]).resolve(), sys.argv[4]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            local = all_passes(root, builds=builds, report_sha256=pin)
            campaign, taps = root / "campaign", root / "taps"
            assert review_campaign(campaign, builds, btmf=True, report_sha256=pin) == local
            write_taps(campaign, taps)
            command = [sys.executable, HERE.parent / "tools/handoff_taps.py", campaign, taps,
                       "--build-root", builds, "--zone", "UTC", "--btmf", "--report-sha256"]
            result = json.loads(subprocess.check_output(command + [pin]))
            check_trace_coverage(result, local)
            assert result["candidate"] == local["candidate"]
            assert result["candidate"]["report_sha256"] == pin
            assert result["restored_transit"] == {
                session: {peer: dict(gateway=row["gateway"], replies=row["replies"])
                          for peer, row in peers.items()}
                for session, peers in local["restored_transit"].items()}
            assert result["radio_health"] == local["radio_health"]
            assert result["sustained"] == result["final_on_survivor"] == 48
            assert result["staged_guard_on_survivor"] == 24 and result["small_replies"] == 1440
            assert result["staged_overlap_on_survivor"] == result["staged_low_rio_before_overlap"] == 24
            assert result["uninterrupted_after_stop"] == 24
            assert result["stale_forwarding"] == 24
            assert result["secondary_replies"] == 96
            assert result["concurrent_secondary_replies"] == 96
            assert result["post_stop_replies"] == 72
            assert result["withdrawal_counts"]["immediate"]["old_requests_after"] == 24
            assert result["withdrawal_counts"]["staged"]["old_requests_after"] == 0
            bad = subprocess.run(command + ["0" * 64], capture_output=True)
            assert bad.returncode == 2 and not bad.stdout
            print(f"PASS  pinned fleet, 48 simulated handoffs, {result['admission_trials']} admission and "
                  f"{result['path_trials']} full path and {result['return_trials']} return trials, "
                  f"{result['peer_outputs']} peer outputs, "
                  "1440 primary, 96 secondary, 72 post-stop and 24 restored replies, wrong digest rejected")
    else:
        unittest.main()
