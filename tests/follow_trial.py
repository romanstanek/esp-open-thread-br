"""Offline six-line SRP status and Ethernet fixtures for follow."""
from copy import deepcopy
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
import tempfile
import unittest

fixtures = run_path(str(Path(__file__).with_name("split_wire.py")))
capture, publication = fixtures["capture"], fixtures["publication"]
from follow_trial import MS, SECOND, verify

OLD = ("fe80::1", "bench", "lab-node", "5540", "v=1", "fd01::2")
NEW = ("fe80::2", *OLD[1:5], "fd02::2")
ARGS = (110 * SECOND, OLD[0], NEW[0], OLD[1], OLD[2], OLD[4], OLD[5], NEW[5])
BEFORE = publication(OLD, second=100)
AFTER = publication(NEW, second=116)


def polls():
    rows = []
    for i in range(18):
        start = 109 * SECOND + 200 * MS + i * 500 * MS
        pending = int(4 <= i < 10)
        on = 1 - pending
        state = "disabled" if pending else "stopped" if i in (10, 11) else "running"
        port = 53554 if i < 4 else 0 if i < 12 else 53535
        opened = 2 + int(i >= 11)
        socket = int(on and i != 10)
        live = int(i >= 14)
        tx = 10 + live
        text = f"""srp state={state} owned={on} port={port} mode=unicast hosts={live} services={live}
dnssd_success=3 dnssd_srp=2 dnssd_name_error=0 dnssd_failure=0
mdns enabled={on} owned={on} bound=1 listening={on} tx_multicast={tx} tx_unicast=0 tx_dropped=0 rx=2 rx_dropped=0 open_failed=0
mdns_lwip bound=1 open={on} socket={socket} opened={opened} open_failed=0 tx={tx} tx_dropped=0 rx=2 rx_dropped=0 stale=0 stops=0 released={pending}
mdns_required={on}
mdns_follow=1 pending={pending}"""
        rows.append([start, start + 90 * MS, NEW[0], "02:00:00:00:00:02", "lab srp status", text])
    return rows


def replay(rows, *items, args=ARGS, **options):
    return verify(capture(BEFORE, *(items or (AFTER,))), map(json.dumps, rows), *args, **options)


class Follow(unittest.TestCase):
    def test_live_through_final_poll(self):
        rows = polls()
        end = rows[-1][1]
        tail = publication(NEW, ttl=0, second=118)
        # The capture must cover the last reply. Later withdrawals do not affect it.
        self.assertNotIn("live_through_final_poll_ns", replay(rows)["discovery"])
        with self.assertRaisesRegex(ValueError, "tap ends"):
            replay(rows, through_final_poll=True)
        result = replay(rows, AFTER, tail, through_final_poll=True)
        self.assertEqual(result["discovery"]["live_through_final_poll_ns"], end - ARGS[0])
        for kind in range(4):
            lost = publication(NEW, (kind,), ttl=0, second=117)
            short = publication(NEW, (kind,), ttl=1, second=116)
            rest = publication(NEW, tuple(i for i in range(4) if i != kind), second=116)
            refresh = publication(NEW, (kind,), second=117)
            for events in ((AFTER, lost), (rest, short), (rest, short, refresh)):
                with self.subTest(kind=kind, count=len(events)):
                    replay(rows, *events, tail)
                    with self.assertRaisesRegex(ValueError, "replacement"):
                        replay(rows, *events, tail, through_final_poll=True)

        # Match the TTL boundary to the exact end of the last command.
        rows[-1][1] = 118 * SECOND
        short = publication(NEW, ttl=2, second=116)
        marker = publication(OLD, ttl=0, second=118)
        with self.assertRaisesRegex(ValueError, "expired"):
            replay(rows, short, marker, through_final_poll=True)
        replay(rows, short, publication(NEW, second=117), marker, through_final_poll=True)
        rows[-1][1] -= 1
        replay(rows, short, marker, through_final_poll=True)

        # A later reannouncement does not undo an observed gap.
        rows.append([118 * SECOND, 118 * SECOND + MS, *rows[-1][2:]])
        with self.assertRaisesRegex(ValueError, "withdrawn or expired"):
            replay(rows, AFTER, publication(NEW, (3,), ttl=0, second=117),
                   publication(NEW, second=118), publication(NEW, second=119), through_final_poll=True)

    def test_correlated_change(self):
        result = replay(polls())
        self.assertEqual(result["discovery"]["first_complete_replacement_ns"], 6 * SECOND)
        self.assertEqual(result["pending_polls"], 6)
        self.assertEqual(result["pending_start_bounds_ns"], [700 * MS, 1290 * MS])
        self.assertEqual(result["restart_bounds_ns"], [3700 * MS, 4290 * MS])
        self.assertEqual(result["socket_opens"], 1)
        rows = polls()
        for row in rows:
            row[-1] = row[-1].replace("53535", "53543").replace("53554", "53542").replace("\n", "\r\n") + "\r\n"
        replay(rows)
        replay(polls(), publication(NEW, (0, 1, 2), second=115), publication(NEW, (3,), second=116))

    def test_identity(self):
        for field, wrong in ((2, OLD[0]), (2, NEW[0]+"%en0"), (3, "02:00:00:00:00:01"),
                             (4, "lab srp mdns follow"), (5, None)):
            rows = polls()
            rows[6][field] = wrong
            with self.subTest(field=field), self.assertRaises(ValueError):
                replay(rows)
        for extra in ("\nopen-br> ", "\nlab srp status", "\nmdns_required=1", "\nError"):
            rows = polls()
            rows[5][-1] += extra
            with self.assertRaises(ValueError):
                replay(rows)

    def test_status(self):
        for i, old, new in ((0, "socket=1", "socket=0"), (1, "hosts=0 services=0", "hosts=1 services=1"),
                            (1, "port=53554", "port=53553"), (3, "mdns_required=1", "mdns_required=0"),
                            (4, "disabled", "running"), (4, "port=0", "port=53554"),
                            (5, "owned=0", "owned=1"), (6, "socket=0", "socket=1"),
                            (7, "mdns_follow=1", "mdns_follow=0"), (8, "\nmdns_follow=1 pending=1", ""),
                            (9, "pending=1", "pending=0"), (10, "opened=2", "opened=3"),
                            (11, "opened=3", "opened=4"), (12, "port=53535", "port=53554"),
                            (13, "running owned=1 port=53535", "stopped owned=1 port=0"),
                            (14, "dnssd_success=3", "dnssd_success=2"), (15, "rx=2", "rx=4294967296"),
                            (16, "open_failed=0", "open_failed=1"), (17, "stops=0", "stops=1"),
                            (17, "hosts=1 services=1", "hosts=0 services=0")):
            rows = polls()
            self.assertIn(old, rows[i][-1])
            rows[i][-1] = rows[i][-1].replace(old, new)
            with self.subTest(i=i, old=old), self.assertRaises(ValueError):
                replay(rows)
        for field in ("tx_multicast", "tx"):
            rows = polls()
            for row in rows:
                row[-1] = row[-1].replace(field+"=11", field+"=10")
            with self.assertRaises(ValueError):
                replay(rows)

    def test_bounds(self):
        valid = polls()
        for rows in ([], valid[2:], valid[:10], valid[:14], valid[:3]+valid[5:], valid+valid):
            with self.assertRaises(ValueError):
                replay(rows)
        for i, field, wrong in ((1, 0, True), (1, 0, valid[0][1]), (2, 1, valid[2][0]),
                                (1, 1, valid[1][0]+SECOND+1)):
            rows = deepcopy(valid)
            rows[i][field] = wrong
            with self.assertRaises(ValueError):
                replay(rows)
        # Preserve continuous, non-overlapping polls while compressing
        # or stretching the entire pending interval beyond feasible bounds.
        for step in (250, 950):
            rows = polls()
            for i, row in enumerate(rows):
                shift = max(0, min(6, i-4)) * (step-500) * MS
                row[0] += shift
                row[1] += shift
            with self.assertRaises(ValueError):
                replay(rows, publication(NEW, second=116 if step > 500 else 114))

    def test_completed_release_before_rearm(self):
        # The socket can be fenced before the TCP/IP thread removes the PCB.
        rows = polls()
        for i in range(4, 9):
            rows[i][-1] = rows[i][-1].replace("released=1", "released=0")
        replay(rows)  # Only the last pending sample confirms release.
        rows[9][-1] = rows[9][-1].replace("released=1", "released=0")
        with self.assertRaisesRegex(ValueError, "missing completed socket release"):
            replay(rows)
        for i, change in ((4, ""), (4, " released=2"), (6, " released=0"),
                          (0, " released=1"), (10, " released=1"), (14, " released=1")):
            rows = polls()
            old = " released=" + str(int(4 <= i < 10))
            self.assertIn(old, rows[i][-1])
            rows[i][-1] = rows[i][-1].replace(old, change)
            with self.subTest(i=i, change=change), self.assertRaises(ValueError):
                replay(rows)

    def test_socket_setup_deadline(self):
        # Repeat the first post-rearm status. Only the time between
        # command windows is certain, even with a late first positive poll.
        for wait_ms in (2999, 3000):
            rows = polls()
            first = rows[10]
            for row in rows[11:]:
                row[0] += (wait_ms + 90) * MS
                row[1] += (wait_ms + 90) * MS
            for i in range(6):
                start = first[1] + (wait_ms - i * 500) * MS
                rows.insert(11, [start, start + 90 * MS, *first[2:]])
            answer = publication(NEW, second=119)
            if wait_ms < 3000:
                replay(rows, answer)
            else:
                with self.assertRaisesRegex(ValueError, "socket setup"):
                    replay(rows, answer)

    def test_wire(self):
        for pub in (publication(NEW, second=112), publication(NEW, second=114),
                    publication(NEW, second=118), publication(NEW, (0, 1, 2), second=116),
                    publication((*NEW[:-1], OLD[-1]), second=116), publication(NEW, second=116, flags=0)):
            with self.assertRaises(ValueError):
                replay(polls(), pub)

    def test_first_announcement_requires_running_socket_before_commit(self):
        first = publication(NEW, (0,), second=115)
        rest = publication(NEW, (1, 2, 3), second=116)
        # Poll 12 starts at 115.2 s. Proxy registration can still be in
        # progress, but PTR publication requires both server and socket.
        rows = polls()
        self.assertIn("hosts=0 services=0", rows[12][-1])
        replay(rows, first, rest)
        for delayed in ("server", "socket"):
            rows = polls()
            if delayed == "server":
                rows[12][-1] = rows[12][-1].replace("running owned=1 port=53535", "stopped owned=1 port=0")
            else:
                for i in (11, 12):
                    rows[i][-1] = rows[i][-1].replace("socket=1 opened=3", "socket=0 opened=2")
            with self.subTest(delayed=delayed), self.assertRaisesRegex(ValueError, "publication before"):
                replay(rows, first, rest)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap, status = Path(tmp)/"private.pcap", Path(tmp)/"private.jsonl"
            cap.write_bytes(capture(BEFORE, AFTER).getvalue())
            cmd = [sys.executable, "-B", str(Path(__file__).resolve().parents[1]/"tools/follow_trial.py"),
                   str(cap), str(status), *map(str, ARGS)]
            content = "".join(json.dumps(row)+"\n" for row in polls())
            for extra in ("", "PRIVATE", "null\n"):
                status.write_text(content+extra)
                proc = subprocess.run(cmd, text=True, capture_output=True)
                self.assertEqual(proc.returncode, 2 if extra else 0)
                for secret in (*ARGS[1:], tmp, "PRIVATE", "Traceback"):
                    self.assertNotIn(secret, proc.stdout + proc.stderr)
            status.write_text(content)
            strict = [*cmd, "--through-final-poll"]
            self.assertEqual(subprocess.run(strict, capture_output=True).returncode, 2)
            cap.write_bytes(capture(BEFORE, AFTER, publication(NEW, second=118)).getvalue())
            result = json.loads(subprocess.check_output(strict))
            self.assertEqual(result["discovery"]["live_through_final_poll_ns"], 7790 * MS)


if __name__ == "__main__":
    unittest.main()
