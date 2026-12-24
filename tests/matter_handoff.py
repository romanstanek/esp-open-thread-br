"""Synthetic, single-timeline Ethernet evidence for a two-peer Matter handoff."""
from hashlib import sha256
from io import BytesIO
from ipaddress import IPv6Address
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_mdns_pcap import ARP, frame, header, record

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from matter_handoff import verify

HOST, FIRST, SECOND = map(IPv6Address, ("fd00:1::2", "fd00:2::3", "fd00:2::4"))
MACS = ("02:00:00:00:00:01", "02:00:00:00:00:02", "02:00:00:00:00:AB")
LOCAL, A, B = (bytes.fromhex(value.replace(":", "")) for value in MACS)
PORT = 5550
S = 1_000_000_000
BASE = 1_700_000_000 * S
CUT, RESTORE = BASE + 10*S, BASE + 40*S


def secured(session, counter=1):
    # Synthetic unicast envelope only. No authentication is implied.
    return bytes((0, session, 0, 0)) + counter.to_bytes(4, "little") + b"private-marker".ljust(22, b".")


LEFT, RIGHT = secured(1), secured(2)


def packet(peer, inbound=False, gateway=A, payload=secured(3), port=PORT, **opts):
    src, dst, ports = (peer, HOST, (5540, port)) if inbound else (HOST, peer, (port, 5540))
    raw = frame(payload, src, dst, ports, **opts)
    return (LOCAL + gateway if inbound else gateway + LOCAL) + raw[12:]


def timeline(*, repeat_setup=False):
    rows = []
    for start, gateway, times in ((0, B, (3, 4)), (10, A, (13, 14)), (40, B, (45, 47))):
        counter = 100 if start == 40 else 1
        outbound = 0 if start == 0 else counter
        if start == 0 and not repeat_setup:
            counter = 0
        rows.extend([(start + 1, packet(FIRST, payload=secured(3, outbound))),
                     (start + 2, packet(SECOND, payload=secured(4, outbound))),
                     (times[0], packet(FIRST, True, gateway, secured(1, counter))),
                     (times[1], packet(SECOND, True, gateway, secured(2, counter)))])
    return [(BASE + seconds*S, data) for seconds, data in rows]


def pcap(rows):
    return header(nano=True) + b"".join(record(data, stamp % S, stamp // S) for stamp, data in rows)


MS = 1_000_000


def observations():
    binding = sha256(HOST.packed + FIRST.packed + SECOND.packed + PORT.to_bytes(2, "big")).hexdigest()
    common = dict(transport="node-udp6", role="both", fabric="abcdef0123456789", port=PORT, binding=binding,
                  started_ms=BASE // MS, ready_ms=CUT // MS - 2000)
    states = [dict(role=name, endpoint=i + 1, before=bool(i), interruptions=0) for i, name in enumerate(("always_on", "sleepy"))]
    end = [dict(state, on=not state["before"], changed_ms=CUT // MS + delay)
           for state, delay in zip(states, (3001, 4001))]
    return (dict(common, waitingForChange=True, states=states),
            dict(common, action="watch", subscribed=True, states=end, completed_ms=RESTORE // MS - 1))


def serialize(*records):
    return "".join(json.dumps(record) + "\n" for record in records)


def controls(*, order=(0, 1, 1, 0), replacements=None):
    ready, done = observations()
    done["completed_ms"] = BASE // MS + 15000
    rows = timeline()[:8]  # setup and watch, then only the four control commands
    commands = []
    for i, (seconds, index) in enumerate(zip((20, 24, 44, 48), order)):
        state = done["states"][index]
        peer = (FIRST, SECOND)[index]
        before = state["on"] if i < 2 else not state["on"]
        start = (BASE + seconds*S) // MS
        command = {key: done[key] for key in ("fabric", "binding", "port", "transport", "subscribed")}
        command.update(role=state["role"], endpoint=state["endpoint"], before=before, on=not before,
                       action="off" if before else "on", transitioned=True, started_ms=start, completed_ms=start+100)
        for j, direction in enumerate(("outbound", "inbound")):
            data = (replacements or {}).get((i, j), secured(11 + index + j*2, i + 1))
            gateway = B if j and i >= 2 else A
            rows.append(((start + 10 + j*20)*MS, packet(peer, bool(j), gateway, data)))
            command[direction] = dict(count=1, sha256=sha256(len(data).to_bytes(2, "big") + data).hexdigest())
        commands.append(command)
    return [(BASE-1, ARP), *rows, (BASE+49*S, ARP)], serialize(ready, done), commands


def paired(*, port=PORT, tags=(), end=BASE // MS - 1, transport="node-udp6", fabric="abcdef0123456789"):
    binding = sha256(HOST.packed + FIRST.packed + SECOND.packed + port.to_bytes(2, "big")).hexdigest()
    commands, frames = [], []
    for i, (role, peer) in enumerate((("always_on", FIRST), ("sleepy", SECOND))):
        for action in ("pair", "on", "off"):
            n = len(commands)
            start = end - 590 + n * 100
            row = dict(transport=transport, role=role, action=action, subscribed=True,
                       before=action == "off", on=action == "on", fabric=fabric, binding=binding,
                       port=port, endpoint=i + 1, started_ms=start, completed_ms=start + 90)
            packets = []
            if action == "pair":
                # Matching public PBKDF request and response before the encrypted exchange.
                packets.extend(bytes((flag,)) + bytes(15) + bytes((1-j, 0x20+j, i, 0, 0, 0, 0x15, 0x18))
                               for j, flag in enumerate((4, 1)))
            else:
                row["transitioned"] = True
            packets.extend((secured(3+i, 200+n), secured(1+i, 200+n)))
            for j, data in enumerate(packets):
                raw = packet(peer, j % 2 == 1, B if j % 2 else A, data, port, tags=tags)
                frames.append(((start + j + 1)*MS, raw))
            for j, direction in enumerate(("outbound", "inbound")):
                bodies = packets[j::2]
                digest = sha256(b"".join(len(data).to_bytes(2, "big") + data for data in bodies))
                row[direction] = dict(count=len(bodies), sha256=digest.hexdigest())
            commands.append(row)
    return dict(paired_commands=serialize(*commands), paired_capture=BytesIO(pcap(frames)), paired_path=("a", "b"))


def retry_timeline():
    rows = timeline()
    for i, peer in enumerate((FIRST, SECOND)):
        rows.insert(4+i, (CUT - S + i*MS, packet(peer, True, B, secured(1+i))))
    return rows


def symmetric_timeline():
    return [(stamp, B + data[6:] if data[:6] == A and not CUT < stamp < RESTORE else data)
            for stamp, data in retry_timeline()]


def check(rows, *, watch=None, strict=False, cut=CUT, restore=RESTORE, macs=MACS, second=SECOND,
          path_mode="split", **pair):
    return verify(BytesIO(pcap(rows)), HOST, FIRST, second, macs, cut, restore, require_retries=strict, watch_log=watch,
                  path_mode=path_mode, **pair)


class MatterHandoff(unittest.TestCase):
    def test_control_transitions(self):
        for order in ((0, 1, 1, 0), (1, 0, 0, 1), (0, 1, 0, 1)):
            rows, watch, commands = controls(order=order)
            result = check(rows, watch=watch, control_log=serialize(*commands))
            self.assertEqual([(row["role"], row["action"]) for row in result["controls"]],
                             [(row["role"], row["action"]) for row in commands])
            check(rows, watch=watch, control_log=serialize(*commands), **paired())
            symmetric = [(stamp, B + data[6:] if data[:6] == A and not CUT < stamp < RESTORE else data)
                         for stamp, data in rows]
            check(symmetric, path_mode="symmetric", watch=watch, control_log=serialize(*commands))
        rows, watch, commands = controls(order=(0, 0, 1, 1))
        with self.assertRaises(ValueError):
            check(rows, watch=watch, control_log=serialize(*commands))
        rows, watch, commands = controls()
        with self.assertRaises(ValueError):
            check(rows, control_log=serialize(*commands))
        for invalid in ([], commands[1:], commands + commands[-1:], commands[::-1]):
            with self.assertRaises(ValueError):
                check(rows, watch=watch, control_log=serialize(*invalid))
        for i, row in enumerate(commands):
            for patch in (dict(binding="0"*64), dict(port=PORT+1), dict(transport="ipc"),
                          dict(fabric="a"*16), dict(endpoint=3), dict(transitioned=False),
                          dict(subscribed=False), dict(extra=True), dict(action="pair"),
                          dict(before=row["on"], on=row["before"], action="on" if row["before"] else "off"),
                          dict(outbound=dict(row["outbound"], count=2)),
                          dict(inbound=dict(row["inbound"], sha256="a"*64))):
                changed = commands.copy()
                changed[i] = dict(row, **patch)
                with self.subTest(i=i, patch=patch), self.assertRaises(ValueError):
                    check(rows, watch=watch, control_log=serialize(*changed))
        # Keep actual packet times inside their windows. Only the claimed
        # command span touches another operation or a handoff boundary.
        for i, patch in ((0, dict(started_ms=BASE//MS+15000)), (1, dict(started_ms=commands[0]["completed_ms"])),
                         (1, dict(completed_ms=RESTORE//MS)), (2, dict(started_ms=RESTORE//MS))):
            changed = commands.copy()
            changed[i] = dict(changed[i], **patch)
            with self.subTest(i=i, patch=patch), self.assertRaises(ValueError):
                check(rows, watch=watch, control_log=serialize(*changed))

    def test_control_capture_bounds(self):
        rows, watch, commands = controls()
        end = (commands[-1]["completed_ms"] + 1) * MS
        def replay(frames):
            check(frames, watch=watch, control_log=serialize(*commands))
        replay([*rows[:-1], (end, ARP)])
        for shortened in (rows[1:], rows[:-1], [(BASE, ARP), *rows[1:]], [*rows[:-1], (end-1, ARP)]):
            with self.assertRaisesRegex(ValueError, "bracket"):
                replay(shortened)

    def test_control_wire_evidence(self):
        rows, watch, commands = controls()
        # A retry within a command and a trailing packet outside the
        # command both occur on the survivor. Only the former is counted.
        sent, out = rows[9]
        data = secured(11)
        digest = sha256((len(data).to_bytes(2, "big") + data)*2).hexdigest()
        repeated = [dict(commands[0], outbound=dict(count=2, sha256=digest)), *commands[1:]]
        check(rows[:10] + [(sent+MS, out)] + rows[10:13] + [(sent+5*S, out)] + rows[13:],
              watch=watch, control_log=serialize(*repeated))
        # Both commands within one phase form a closed evidence window.
        for i in (9, 13):
            stamp, request = rows[i]
            with self.subTest(gap=i), self.assertRaises(ValueError):
                check(rows[:i+2] + [(stamp+S, request)] + rows[i+2:], watch=watch, control_log=serialize(*commands))
        # A prior packet in the gap makes the first outbound a retry.
        with self.assertRaises(ValueError):
            check(rows[:9] + [(sent-S, out)] + rows[9:], watch=watch, control_log=serialize(*commands))
        for i in range(9, len(rows)-1, 2):
            sent, out = rows[i]
            received, incoming = rows[i+1]
            for replacement in ([(sent, incoming), (received, out)], [(sent, out)], [(received, incoming)],
                                [(sent, out), (received, incoming), (received+1, incoming)],
                                [(sent, out), (received+S, incoming)]):
                with self.subTest(index=i, count=len(replacement)), self.assertRaises(ValueError):
                    check(rows[:i] + replacement + rows[i+2:], watch=watch, control_log=serialize(*commands))
        # Match the digests to prior watch and commissioning ciphertext.
        # The remaining fresh exchanges cannot satisfy the first command.
        for j, session in enumerate((3, 1)):
            for counter in (0, 1, 200):
                rows, watch, commands = controls(replacements={(0, j): secured(session, counter)})
                with self.subTest(direction=j, counter=counter), self.assertRaises(ValueError):
                    check(rows, watch=watch, control_log=serialize(*commands), **paired())

    def test_control_cli(self):
        rows, watch, commands = controls()
        with tempfile.TemporaryDirectory() as tmp:
            capture, log, control = (Path(tmp) / name for name in ("wire.pcap", "watch.jsonl", "control.jsonl"))
            capture.write_bytes(pcap(rows))
            log.write_text(watch)
            control.write_text(serialize(*commands))
            cmd = [sys.executable, str(TOOLS / "matter_handoff.py"), str(capture),
                   str(HOST), str(FIRST), str(SECOND), "--macs", *MACS, "--cut-ns", str(CUT),
                   "--restore-ns", str(RESTORE), "--control-log", str(control)]
            for args, code in ((cmd, 2), (cmd + ["--watch-log", str(log)], 0)):
                result = subprocess.run(args, capture_output=True, text=True)
                self.assertEqual(result.returncode, code, result.stderr)
                if not code:
                    self.assertEqual(len(json.loads(result.stdout)["controls"]), 4)
                for secret in (commands[0]["fabric"], commands[0]["binding"], commands[0]["outbound"]["sha256"]):
                    self.assertNotIn(secret, result.stdout + result.stderr)

    def test_paired_watch(self):
        watch = serialize(*observations())
        result = check(retry_timeline(), watch=watch, strict=True, **paired())
        self.assertIs(result["paired_capture_verified"], True)
        self.assertIs(check(timeline(), watch=watch)["paired_capture_verified"], False)
        for patch in (dict(port=PORT+1), dict(fabric="a"*16), dict(transport="ipc"),
                      dict(end=BASE//MS), dict(end=BASE//MS+1), dict(tags=(0x8100,))):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                check(timeline(), watch=watch, **paired(**patch))
        tagged = [(stamp, raw[:12] + b"\x81\x00\x00\x2a" + raw[12:]) for stamp, raw in timeline()]
        check(tagged, watch=watch, **paired(tags=(0x8100,)))
        other_vlan = [(stamp, raw[:15] + b"\x2b" + raw[16:]) for stamp, raw in tagged]
        with self.assertRaises(ValueError):
            check(other_vlan, watch=watch, **paired(tags=(0x8100,)))
        early = [(BASE - 1, packet(FIRST, payload=secured(3, 99)))] + timeline()
        check(early, watch=watch, **paired(end=BASE//MS-2))
        with self.assertRaises(ValueError):
            check(early, watch=watch, **paired())
        setup = bytes([4]) + bytes(15) + bytes((1, 0x20, 1, 0, 0, 0, 0x15, 0x18))
        prewatch = [(BASE - 1, packet(FIRST, payload=setup))] + timeline()
        check(prewatch, watch=watch)
        with self.assertRaises(ValueError):
            check(prewatch, watch=watch, **paired(end=BASE//MS-2))
        for key in paired():
            partial = paired()
            del partial[key]
            with self.subTest(missing=key), self.assertRaises(ValueError):
                check(timeline(), watch=watch, **partial)
        with self.assertRaises(ValueError):
            check(timeline(), **paired())
        with self.assertRaises(ValueError):
            check(timeline(), watch=watch, **dict(paired(), paired_path=("b", "a")))
        bad = paired()
        bad["paired_commands"] = bad["paired_commands"].replace(observations()[0]["binding"], "0"*64)
        with self.assertRaises(ValueError):
            check(timeline(), watch=watch, **bad)
        bad = paired()
        commands = list(map(json.loads, bad["paired_commands"].splitlines()))
        commands[-1]["inbound"]["sha256"] = "0"*64
        bad["paired_commands"] = serialize(*commands)
        with self.assertRaises(ValueError):
            check(timeline(), watch=watch, **bad)

    def test_watch_endpoints(self):
        for i in range(2):
            for endpoint in (0, True, 1.0, 65535, None):
                ready, done = observations()
                for row in (ready, done):
                    row["states"][i]["endpoint"] = endpoint
                with self.subTest(peer=i, endpoint=endpoint), self.assertRaises(ValueError):
                    check(timeline(), watch=serialize(ready, done))
            ready, done = observations()
            done["states"][i]["endpoint"] = 65534
            with self.assertRaises(ValueError):
                check(timeline(), watch=serialize(ready, done))
            ready["states"][i]["endpoint"] = 65534
            check(timeline(), watch=serialize(ready, done))
            with self.assertRaises(ValueError):
                check(timeline(), watch=serialize(ready, done), **paired())
            for row in (ready, done):
                del row["states"][i]["endpoint"]
            with self.assertRaises(ValueError):
                check(timeline(), watch=serialize(ready, done))

    def test_paired_bytes_cannot_establish_watch(self):
        watch = serialize(*observations())
        for i, peer in enumerate((FIRST, SECOND)):
            for inbound in (False, True):
                rows = timeline()
                index = 2 * inbound + i
                stamp, fresh = rows[index]
                repeated = secured((1 if inbound else 3)+i, 200+3*i)
                rows[index] = stamp, packet(peer, inbound, B if inbound else A, repeated)
                check(rows, watch=watch)
                with self.subTest(role=i, inbound=inbound), self.assertRaises(ValueError):
                    check(rows, watch=watch, **paired())
                check(sorted(rows + [(stamp+1, fresh)]), watch=watch, **paired())

    def test_paths_and_measurements(self):
        rows = timeline(repeat_setup=True)
        rows.insert(4, (CUT - 1, ARP))
        rows.insert(5, (CUT + 1, packet(IPv6Address("fd00:2::5"), True, B, LEFT, PORT + 1)))
        result = check(rows, strict=True)
        self.assertEqual((result["controller_port"], result["peer_port"]), (PORT, 5540))
        self.assertEqual(result["phases"], {
            phase: {role: dict(inbound=1, outbound=1) for role in ("always_on", "sleepy")}
            for phase in ("before", "survivor", "restored")})
        self.assertEqual(result["retries"], dict(always_on=1, sleepy=1))
        self.assertEqual(result["first_inbound_ns"], {
            "cut": dict(always_on=3*S, sleepy=4*S), "restore": dict(always_on=5*S, sleepy=7*S)})
        self.assertEqual(result["inbound_gap_ns"], {
            "cut": dict(always_on=10*S, sleepy=10*S), "restore": dict(always_on=32*S, sleepy=33*S)})

    def test_symmetric_handoff(self):
        rows = symmetric_timeline()
        options = dict(watch=serialize(*observations()), strict=True, path_mode="symmetric")
        result = check(rows, **options)
        self.assertEqual(result["path_mode"], "symmetric")
        self.assertEqual(result["retries"], dict(always_on=1, sleepy=1))
        with self.assertRaises(ValueError):
            check(rows)
        with self.assertRaises(ValueError):
            check(retry_timeline(), **options)
        with self.assertRaises(ValueError):
            check(rows, path_mode="guess")
        for i, (stamp, data) in enumerate(rows):
            pos = 6 if data[:6] == LOCAL else 0
            wrong = A if data[pos:pos+6] == B else B
            changed = rows.copy()
            changed[i] = (stamp, data[:pos] + wrong + data[pos+6:])
            with self.subTest(index=i), self.assertRaises(ValueError):
                check(changed, **options)

    def test_each_direction_and_peer_required_in_each_phase(self):
        rows = timeline()
        for i, (stamp, data) in enumerate(rows):
            with self.subTest(index=i), self.assertRaises(ValueError):
                check(rows[:i] + rows[i+1:])
            # Even a single stray path or port alongside a complete run invalidates it.
            inbound = i % 4 >= 2
            peer = (FIRST, SECOND)[i % 2]
            other = B if A in (data[:6], data[6:12]) else A
            for bad in (packet(peer, inbound, other),
                        packet(peer, inbound, B if other == A else A, port=PORT+1)):
                with self.subTest(index=i, frame=bad[:12]), self.assertRaises(ValueError):
                    check(rows[:i] + [(stamp - 1, bad)] + rows[i:])

    def test_port_must_match_across_phases(self):
        rows = timeline()
        for i in range(4, 8):
            rows[i] = (rows[i][0], packet((FIRST, SECOND)[i % 2], i >= 6, port=PORT + 1))
        with self.assertRaises(ValueError):
            check(rows)

    def test_retry_identity_and_phase(self):
        # Same-length different bytes, a match from the wrong peer, a matching
        # outbound request and the restored return must not satisfy the cut.
        for i, peer, role, payload in ((6, FIRST, "always_on", RIGHT), (7, SECOND, "sleepy", LEFT)):
            for body in (payload, b"request", (LEFT if i == 6 else RIGHT)[:-1] + b"!"):
                rows = timeline(repeat_setup=True)
                rows[i] = (rows[i][0], packet(peer, True, A, body))
                counts = check(rows)["retries"]
                self.assertEqual(counts[role], 0)
                self.assertEqual(sum(counts.values()), 1)
                with self.assertRaises(ValueError):
                    check(rows, strict=True)

    def test_retry_window_and_one_to_one_matching(self):
        rows = timeline(repeat_setup=True)
        rows.insert(8, (BASE + 33*S, packet(FIRST, True, A, LEFT)))
        rows.insert(9, (BASE + 36*S, packet(FIRST, True, A, LEFT)))
        del rows[6]  # first matching return now exactly 30 seconds after original
        self.assertEqual(check(rows, strict=True)["retries"]["always_on"], 1)
        rows.insert(4, (BASE + 8*S, packet(FIRST, True, B, LEFT)))
        self.assertEqual(check(rows, strict=True)["retries"]["always_on"], 2)
        self.assertEqual(check(rows)["inbound_gap_ns"]["restore"]["always_on"], 9*S)
        del rows[4]
        rows[7] = (BASE + 33*S + 1, rows[7][1])
        self.assertEqual(check(rows)["retries"]["always_on"], 0)
        with self.assertRaises(ValueError):
            check(rows, strict=True)

    def test_marker_validation(self):
        rows = timeline()
        for cut, restore in ((CUT, CUT), (RESTORE, CUT), (-1, RESTORE), (CUT, RESTORE / 1.0),
                             (rows[3][0], RESTORE), (CUT, rows[8][0]), (CUT, rows[-1][0]+1)):
            with self.subTest(cut=cut, restore=restore), self.assertRaises(ValueError):
                check(rows, cut=cut, restore=restore)

    def test_invalid_evidence(self):
        rows = timeline()
        for macs in (MACS[:2], (*MACS[:2], MACS[0]), (*MACS[:2], "33:33:00:00:00:01")):
            with self.assertRaises(ValueError):
                check(rows, macs=macs)
        for addr in (FIRST, IPv6Address("fd00:3::4"), IPv6Address("fd00:2::4%en0")):
            with self.assertRaises(ValueError):
                check(rows, second=addr)
        data = rows[6][1]
        for bad in (packet(FIRST, True, A, b""), packet(FIRST, True, A, LEFT, tags=(0x8100,)),
                    data[6:12] + data[:6] + data[12:], bytes(6) + data[6:], data[:-1],
                    data[:-1] + b"!", data[:20] + b"\x2c" + data[21:]):
            with self.assertRaises(ValueError):
                check(rows[:6] + [(CUT + 1, bad)] + rows[6:])
        for malformed in (pcap(rows)[:-1], pcap(rows) + b"x", pcap(rows + [(BASE, ARP)])):
            with self.assertRaises(ValueError):
                verify(BytesIO(malformed), HOST, FIRST, SECOND, MACS, CUT, RESTORE)

    def test_subscription_timing(self):
        ready, done = observations()
        result = check(retry_timeline(), strict=True, watch=serialize(ready, done))
        self.assertEqual(result["watch"], {"always_on": {"change_after_cut_ns": 3001 * MS},
                                           "sleepy": {"change_after_cut_ns": 4001 * MS}})
        self.assertNotIn("watch", check(timeline()))
        for i in range(2):
            for key, value in (("changed_ms", CUT // MS - 1), ("changed_ms", CUT // MS + (3+i)*1000),
                               ("changed_ms", RESTORE // MS), ("changed_ms", 1.0), ("on", bool(i)),
                               ("on", 1-i), ("before", not i), ("interruptions", 1), ("interruptions", False)):
                a, b = observations()
                b["states"][i][key] = value
                with self.subTest(peer=i, key=key, value=value), self.assertRaises(ValueError):
                    check(timeline(), watch=serialize(a, b))
        for delta in (0, -100_000):
            a, b = observations()
            a["ready_ms"] = b["ready_ms"] = CUT // MS + delta
            with self.assertRaises(ValueError):
                check(timeline(), watch=serialize(a, b))

    def test_watch_setup_window(self):
        ready, done = observations()
        for start in (0, True, float(ready["started_ms"]), ready["ready_ms"],
                      ready["ready_ms"] - 180_000, (BASE + S) // MS):
            with self.subTest(start=start), self.assertRaises(ValueError):
                check(timeline(), watch=serialize(dict(ready, started_ms=start), dict(done, started_ms=start)))
        for key in ("ready_ms", "started_ms"):
            with self.assertRaises(ValueError):
                check(timeline(), watch=serialize(ready, dict(done, **{key: done[key] - 1})))
            with self.assertRaises(ValueError):
                check(timeline(), watch=serialize(ready, {k: v for k, v in done.items() if k != key}))
        for end in (BASE // MS + 1, (BASE + 4*S) // MS - 1, (BASE + 4*S) // MS):
            with self.subTest(end=end), self.assertRaises(ValueError):
                check(timeline(), watch=serialize(dict(ready, ready_ms=end), dict(done, ready_ms=end)))

    def test_watch_setup_order_for_each_peer(self):
        ready, done = observations()
        watch = serialize(ready, done)
        for i in range(2):
            for stamp in (BASE + MS - 1, timeline()[i+2][0], BASE + 5*S):
                rows = timeline()
                rows[i] = (stamp, rows[i][1])
                rows.sort(key=lambda row: row[0])
                check(rows)  # Path-only replay imposes no watch ordering.
                with self.subTest(peer=i, stamp=stamp), self.assertRaises(ValueError):
                    check(rows, watch=watch)
            rows = timeline()
            rows[i] = (BASE + MS, rows[i][1])
            rows[i+2] = (ready["ready_ms"] * MS - 1, rows[i+2][1])
            rows.extend([(BASE - 1, timeline()[i][1]), (BASE, timeline()[i+2][1]),
                         (BASE + MS - 1, timeline()[i+2][1]), (CUT - 1, timeline()[i+2][1])])
            with self.assertRaises(ValueError):
                check(sorted(rows), watch=watch)  # setup copied from outside the window
            check(sorted(rows[:12] + rows[-1:]), watch=watch)

    def test_watch_rejects_echoes_and_copies_between_peers(self):
        watch = serialize(*observations())
        for phase in (0, 4, 8):
            for i, peer in enumerate((FIRST, SECOND)):
                rows = timeline()
                stamp = rows[phase + 2 + i][0]
                data = secured(3 + i, (0, 1, 100)[phase // 4])
                rows[phase + 2 + i] = stamp, packet(peer, True, A if phase == 4 else B, data)
                with self.subTest(phase=phase, peer=i), self.assertRaises(ValueError):
                    check(rows, watch=watch)
            rows = timeline()
            rows[phase + 1] = rows[phase + 1][0], packet(SECOND, payload=secured(3, (0, 1, 100)[phase // 4]))
            with self.assertRaises(ValueError):
                check(rows, watch=watch)

    def test_watch_transport(self):
        ready, done = observations()
        ipc = serialize(dict(ready, transport="ipc"), dict(done, transport="ipc"))
        actual = serialize(ready, done)
        self.assertEqual(check(timeline(), watch=actual)["transport"], "node-udp6")
        self.assertNotIn("transport", check(timeline()))
        for log in (ipc, serialize(dict(ready, transport="ipc"), done),
                    serialize(ready, dict(done, transport="ipc")),
                    actual.replace('"transport": "node-udp6", ', ""),
                    actual.replace("node-udp6", "unknown")):
            with self.subTest(log=log), self.assertRaises(ValueError):
                check(timeline(), watch=log)
        for log, expected in ((ipc, "ipc"), (actual, "ipc"), (actual, "unknown")):
            stream = BytesIO(pcap(timeline()))
            if log == ipc:
                result = verify(stream, HOST, FIRST, SECOND, MACS, CUT, RESTORE, watch_log=log,
                                expected_transport=expected)
                self.assertEqual(result["transport"], "ipc")
            else:
                with self.assertRaises(ValueError):
                    verify(stream, HOST, FIRST, SECOND, MACS, CUT, RESTORE, watch_log=log,
                           expected_transport=expected)

    def test_watch_requires_encrypted_traffic(self):
        watch = serialize(*observations())
        # Public Secure Channel exchanges can have the same path, timing
        # and byte repeats as subscription traffic.
        def public(inbound, opcode):
            return (bytes((1 if inbound else 4,)) + bytes(15) +
                    bytes((int(not inbound), opcode + int(inbound), 1, 0, 0, 0, 0x15, 0x18)))

        for opcode in (0x20, 0x30):
            rows = []
            for i, (stamp, _) in enumerate(timeline()):
                inbound = i % 4 >= 2
                gateway = B if inbound and i // 4 != 1 else A
                rows.append((stamp, packet((FIRST, SECOND)[i%2], inbound, gateway, public(inbound, opcode))))
            check(rows, strict=True)
            with self.assertRaises(ValueError):
                check(rows, strict=True, watch=watch)
        # A longer capture may begin with commissioning, but pairing must
        # not overlap the watch, survivor controls or restored checks.
        for inbound in (False, True):
            frame = packet(FIRST, inbound, B if inbound else A, public(inbound, 0x20))
            check([(BASE - 1, frame)] + timeline(), watch=watch)
            for stamp in (BASE, RESTORE + 1):
                with self.assertRaises(ValueError):
                    check(sorted(timeline() + [(stamp, frame)]), watch=watch)
        for i in range(12):
            inbound = i % 4 >= 2
            gateway = B if inbound and i // 4 != 1 else A
            for data in (public(inbound, 0x30), secured(1)[:-1]):
                rows = timeline()
                rows[i] = rows[i][0], packet((FIRST, SECOND)[i%2], inbound, gateway, data)
                with self.subTest(index=i), self.assertRaises(ValueError):
                    check(rows, watch=watch)

    def test_watch_needs_fresh_outbound_per_peer_before_completion(self):
        ready, done = observations()
        done["completed_ms"] = (CUT + 5*S) // MS
        deadline = done["completed_ms"] * MS
        watch = serialize(ready, done)
        for mode, build in (("split", retry_timeline), ("symmetric", symmetric_timeline)):
            for i in range(2):
                rows = build()
                stamp, fresh = rows[6+i]
                # Reuse setup bytes while retaining the survivor's MACs.
                repeated = fresh[:12] + rows[i][1][12:]
                rows[6+i] = stamp, repeated
                check(rows, path_mode=mode, strict=True)
                for late in (None, deadline, RESTORE - 1):
                    trial = rows if late is None else sorted(rows + [(late, fresh)])
                    with self.subTest(mode=mode, peer=i, late=late), self.assertRaises(ValueError):
                        check(trial, watch=watch, path_mode=mode, strict=True)
                # Extra retries and later activity are fine alongside a
                # fresh request strictly before the completion millisecond.
                check(sorted(rows + [(deadline - 1, fresh), (deadline, fresh)]),
                      watch=watch, path_mode=mode, strict=True)

    def test_watch_restoration_is_not_just_earlier_retries(self):
        watch = serialize(*observations())
        for i in range(4):
            for original in (i, i + 6):
                rows = retry_timeline()
                stamp, fresh = rows[10+i]
                # Preserve restored gateway MACs and replay only the old UDP
                # datagram. Even one missing fresh direction matters.
                repeated = fresh[:12] + rows[original][1][12:]
                rows[10+i] = stamp, repeated
                check(rows, strict=True)
                with self.subTest(index=i, original=original), self.assertRaises(ValueError):
                    check(rows, strict=True, watch=watch)
                check(sorted(rows + [(stamp+1, fresh)]), strict=True, watch=watch)

    def test_watch_outbound_session_and_restart(self):
        watch = serialize(*observations())
        for mode, build in (("split", retry_timeline), ("symmetric", symmetric_timeline)):
            for i, peer in enumerate((FIRST, SECOND)):
                for session in (80, 4-i, 1+i):  # unrelated, other peer, same peer inbound
                    rows = build()
                    stamp, matching = rows[6+i]
                    rows[6+i] = stamp, packet(peer, payload=secured(session, 9))
                    check(rows, path_mode=mode, strict=True)
                    with self.subTest(mode=mode, peer=i, session=session), self.assertRaises(ValueError):
                        check(rows, watch=watch, path_mode=mode, strict=True)
                    # The watch can include multiple sessions. A fresh matching
                    # packet suffices even if another session also saw traffic.
                    check(sorted(rows + [(stamp+1, matching)]), watch=watch, path_mode=mode, strict=True)
                rows = build()
                rows[6+i] = rows[6+i][0], packet(peer, payload=secured(80, 9))
                # A setup outbound sent after the last inbound isn't enough.
                outbound = packet(peer, gateway=B if mode == "symmetric" else A, payload=secured(80, 8))
                reply = rows[2+i][0]
                check(sorted(rows + [(reply-1, outbound)]), watch=watch, path_mode=mode, strict=True)
                with self.assertRaises(ValueError):
                    check(sorted(rows + [(reply+1, outbound)]), watch=watch, path_mode=mode, strict=True)

        rows, watch, commands = controls()
        for i, peer in enumerate((FIRST, SECOND)):
            rows[5+i] = rows[5+i][0], packet(peer, payload=secured(80+i, 99))
        with self.assertRaises(ValueError):
            check(rows, watch=watch, control_log=serialize(*commands), **paired())

    def test_watch_inbound_session_and_restart(self):
        ready, done = observations()
        watch = serialize(ready, done)
        for i, peer in enumerate((FIRST, SECOND)):
            rows = timeline()
            # A new process uses new directional IDs after restoration.
            rows[8+i] = rows[8+i][0], packet(peer, payload=secured(10))
            rows[10+i] = rows[10+i][0], packet(peer, True, B, secured(11))
            check(rows, watch=watch)
            for stamp in (rows[8+i][0], rows[8+i][0] - 1):
                wrong = rows.copy()
                wrong[10+i] = stamp, wrong[10+i][1]
                with self.assertRaises(ValueError):
                    check(sorted(wrong), watch=watch)
            # The same directional ID on the other peer cannot substitute
            # for a matching session on this one.
            rows[6+i] = rows[6+i][0], packet(peer, True, A, secured(2-i, 9))
            with self.assertRaises(ValueError):
                check(rows, watch=watch)
            deadline = done["states"][i]["changed_ms"] * MS
            matching = packet(peer, True, A, secured(1+i, 2))
            check(sorted(rows + [(deadline - 1, matching)]), watch=watch)
            with self.assertRaises(ValueError):
                check(sorted(rows + [(deadline, matching)]), watch=watch)

    def test_setup_retransmissions_cannot_prove_a_later_change(self):
        watch = serialize(*observations())
        for i, peer in enumerate((FIRST, SECOND)):
            rows = retry_timeline()
            # Only this peer repeats its setup bytes after ready over B,
            # then over A. Session, path and timestamps all match.
            rows[4+i] = rows[4+i][0], rows[2+i][1]
            rows[8+i] = rows[8+i][0], packet(peer, True, A, secured(1+i, 0))
            check(rows, strict=True)
            with self.assertRaises(ValueError):
                check(rows, watch=watch)
            # A fresh inbound can establish progress, but stale setup
            # retransmissions must still not satisfy --require-retries.
            rows.insert(9+i, (rows[8+i][0]+1, packet(peer, True, A, secured(1+i, 9))))
            self.assertEqual(check(rows, watch=watch)["retries"][("always_on", "sleepy")[i]], 0)
            with self.assertRaises(ValueError):
                check(rows, watch=watch, strict=True)

    def test_watch_retry_bounds(self):
        ready, done = observations()
        watch = serialize(ready, done)
        # Exact repeats from initial setup still count for path-only replay.
        check(timeline(repeat_setup=True), strict=True)
        self.assertFalse(any(check(timeline(), watch=watch)["retries"].values()))
        with self.assertRaises(ValueError):
            check(timeline(), strict=True, watch=watch)
        rows = retry_timeline()
        earliest = (ready["ready_ms"] + 1) * MS
        rows[4] = earliest, rows[4][1]
        check(rows, watch=watch, strict=True)
        rows[4] = earliest - 1, rows[4][1]
        with self.assertRaises(ValueError):
            check(rows, watch=watch, strict=True)
        rows = retry_timeline()
        deadline = done["states"][0]["changed_ms"] * MS
        rows[8] = deadline, rows[8][1]
        rows.append((deadline - 1, packet(FIRST, True, A, secured(1, 9))))
        check(sorted(rows), watch=watch)
        with self.assertRaises(ValueError):
            check(sorted(rows), strict=True, watch=watch)

    def test_subscription_identity_and_completeness(self):
        a, b = observations()
        valid = serialize(a, b)
        for log in ("", serialize(a), serialize(b, a), valid + valid, valid + "\n",
                    valid.replace('"role": "both"', '"role":"both","role":"both"', 1),
                    valid.replace(a["binding"], "0"*64), valid.replace(str(PORT), str(PORT+1)),
                    serialize(dict(a, waitingForChange=1), b), serialize(a, dict(b, subscribed=False)),
                    serialize(a, dict(b, completed_ms=RESTORE // MS)), serialize(a, dict(b, completed_ms=CUT // MS)),
                    serialize(a, dict(b, fabric="1"*16)), serialize(a, dict(b, states=b["states"][::-1])),
                    serialize(a, dict(b, states=b["states"][:1])), serialize(a, dict(b, extra=1))):
            with self.subTest(log=log), self.assertRaises(ValueError):
                check(timeline(), watch=log)

    def test_cli_privacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "private-marker.pcap"
            path.write_bytes(pcap(retry_timeline()))
            cmd = [sys.executable, str(TOOLS / "matter_handoff.py"), str(path),
                   str(HOST), str(FIRST), str(SECOND), "--macs", *MACS,
                   "--cut-ns", str(CUT), "--restore-ns", str(RESTORE)]
            rows = timeline(repeat_setup=True)
            rows[7] = (rows[7][0], packet(SECOND, True, A, b"private-marker-new"))
            partial = Path(tmp) / "private-marker-partial.pcap"
            partial.write_bytes(pcap(rows))
            watch = Path(tmp) / "private-marker.jsonl"
            watch.write_text(serialize(*observations()))
            ipc = Path(tmp) / "simulated.jsonl"
            ipc.write_text(watch.read_text().replace("node-udp6", "ipc"))
            symmetric = Path(tmp) / "symmetric.pcap"
            symmetric.write_bytes(pcap(symmetric_timeline()))
            alternate = cmd[:2] + [str(symmetric)] + cmd[3:]
            original = paired()
            initial_log, capture = Path(tmp) / "initial.jsonl", Path(tmp) / "initial.pcap"
            initial_log.write_text(original["paired_commands"])
            capture.write_bytes(original["paired_capture"].getvalue())
            combined = alternate + ["--path-mode", "symmetric", "--watch-log", str(watch),
                                    "--paired-commands", str(initial_log), "--paired-capture", str(capture),
                                    "--paired-path", "a", "b"]
            for args, passed in ((combined, True), (combined[:-3], False), (alternate, False),
                                 (alternate + ["--path-mode", "symmetric", "--watch-log", str(watch)], True),
                                 (cmd + ["--path-mode", "symmetric"], False), (cmd, True), (cmd + ["--watch-log", str(watch)], True),
                                 (cmd + ["--watch-log", str(ipc)], False),
                                 (cmd + ["--watch-log", str(ipc), "--expected-transport", "ipc"], False),
                                 (cmd + ["--watch-log", str(partial)], False), (cmd + ["--require-retries"], True),
                                 (cmd[:2] + [str(partial)] + cmd[3:] + ["--require-retries"], False),
                                 (cmd + ["private-marker"], False), (cmd[:-1] + ["private-marker"], False),
                                 (cmd[:4] + ["private-marker"] + cmd[5:], False),
                                 (cmd[:9] + ["private-marker"] + cmd[10:], False),
                                 (cmd[:2] + [str(path) + ".missing"] + cmd[3:], False),
                                 (cmd[:-1] + [str(CUT)], False)):
                result = subprocess.run(args, capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, passed)
                if args == combined:
                    self.assertTrue(json.loads(result.stdout)["paired_capture_verified"])
                if passed:
                    self.assertEqual(json.loads(result.stdout)["retries"], dict(always_on=1, sleepy=1))
                for secret in (observations()[0]["fabric"], observations()[0]["binding"], "private-marker", "Traceback", str(HOST), str(FIRST), str(SECOND), *MACS):
                    self.assertNotIn(secret.lower(), (result.stdout + result.stderr).lower())


if __name__ == "__main__":
    unittest.main()
