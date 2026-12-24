"""Synthetic three-window UDP client evidence with a third-attempt echo."""
from io import StringIO
from ipaddress import IPv6Address
import json
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

fixtures = run_path(str(Path(__file__).with_name("discovered_wire.py")))
capture, tagged = fixtures["capture"], fixtures["tagged"]
udp = fixtures["udp_fixture"]
from cold_udp import verify
import discovered_udp as client

HOST, NEW = map(IPv6Address, ("fd00:1::4", "fd00:2::4"))
PORT = 49153
MS = 10**6
SEND = (400, 10410, 20420)
ECHO = 21420


def nonce(seq):
    return f"OBR1-{seq:032x}-{seq}"


def log():
    rows = []

    def add(ms, event, **fields):
        rows.append(dict(event=event, time_ns=(1700000000000 + ms)*MS,
                         monotonic_ns=(10000 + ms)*MS, **fields))

    add(350, "start", interface="en0", host=str(HOST), peer=str(NEW),
        port=PORT, service=5540, count=3, timeout=10)
    for seq, start in enumerate(SEND, 1):
        add(start, "sent", seq=seq, nonce=nonce(seq), reply=f"ot udp send {HOST} {PORT} {nonce(seq)}")
        if seq < 3:
            add(start + 10000, "timeout", seq=seq)
        else:
            add(ECHO, "echo", seq=seq, elapsed_ms=float(ECHO - start))
        add(start + 10001, "window_end", seq=seq)
    add(SEND[-1] + 10002, "complete", sent=3, echo=1, timeout=2, duplicate=0,
        stale=0, wrong_payload=0, wrong_source=0)
    return rows


def evidence(rows):
    return StringIO("".join(json.dumps(row) + "\n" for row in rows))


def packet(ms, seq, inbound=False, port=PORT, peer=NEW, service=5540, token=None):
    src, dst, ports = (peer, HOST, (service, port)) if inbound else (HOST, peer, (port, service))
    raw = udp["frame"]((token or nonce(seq)).encode(), src, dst, ports, hops=62 if inbound else 64)
    sec, remainder = divmod(ms, 1000)
    return udp["record"](udp["via"](raw, udp["GW_A"], inbound), sec=1700000000+sec, frac=remainder*1000)


def frames():
    return [packet(ms, i) for i, ms in enumerate(SEND, 1)] + [packet(ECHO, 3, True)]


class ColdUDP(unittest.TestCase):
    def check(self, items=None, rows=None):
        return verify(capture(*(frames() if items is None else items)), evidence(log() if rows is None else rows))

    def test_third_attempt(self):
        for items in (frames(), [tagged(item) for item in frames()]):
            result = self.check(items)
            self.assertIs(result["diagnostic_only"], True)
            self.assertEqual((result["attempts"], result["timeouts"]), (3, 2))
            self.assertEqual(result["echo_ms"], 1000)
            self.assertEqual(result["send_intervals_ms"], [10010, 10010])

    def test_client_output(self):
        # Generate the actual JSONL and use each socket payload on the tap.
        # No platform network call or real-time wait is needed.
        now, echoed = 350, False
        items, tokens = [], []

        def tick():
            nonlocal now
            now += 1
            return now * MS

        def send(data, target):
            self.assertEqual(target, (str(NEW), 5540))
            tokens.append(data.decode())
            items.append(packet(now, len(tokens), token=tokens[-1]))
            return len(data)

        def receive(size):
            nonlocal now, echoed
            if len(tokens) == 3 and not echoed:
                echoed = True
                now += 500
                items.append(packet(now, 3, True, token=tokens[-1]))
                return tokens[-1].encode(), (str(NEW), 5540, 0, 0)
            now += round(sock.settimeout.call_args.args[0] * 1000)
            raise client.socket.timeout()

        args = SimpleNamespace(host=HOST, peer=NEW, client_port=PORT, count=3, timeout=10, interface="en0")
        output = StringIO()
        counts = dict.fromkeys(("sent", "echo", "timeout", *client.ANOMALIES), 0)
        with patch.object(client, "time") as clock, patch.object(client.socket, "socket") as factory, \
                patch.object(client.socket, "if_nametoindex", return_value=7):
            clock.monotonic_ns.side_effect = tick
            clock.time_ns.side_effect = lambda: (1700000000000 + now)*MS
            sock = factory.return_value.__enter__.return_value
            sock.sendto.side_effect = send
            sock.recvfrom.side_effect = receive
            client.run(args, output, counts)
        self.assertEqual(counts["timeout"], 2)
        output.seek(0)
        self.assertEqual(verify(capture(*items), output, macs=udp["MACS"][:2])["attempts"], 3)

    def test_path_change(self):
        for i in range(4):
            items = frames()
            items[i] = items[i].replace(udp["GW_A"], udp["GW_B"], 1)
            with self.subTest(index=i), self.assertRaises(ValueError):
                self.check(items)

    def test_exact_wire_sequence(self):
        a, b, c, reply = frames()
        for i, bad in enumerate(((a, c, reply), (a, b, c), (a, b, c, reply, packet(ECHO+1, 3, True)),
                                 (a, b, packet(SEND[2], 2), reply),
                                 (a, packet(800, 1, True), b, c, reply),
                                 (a, b, c, packet(ECHO, 1, True)),
                                 (a, b, c, packet(ECHO, 2, True), reply),
                                 (a, b, c, packet(ECHO, 3)), (a, b, c, packet(ECHO, 3, True, PORT+1)),
                                 (a, tagged(b), c, reply), (a, b, c, reply[:-1]+b"!"),
                                 (a, b, c, reply[:-1]))):
            with self.subTest(case=i), self.assertRaises(ValueError):
                self.check(bad)

    def test_extra_traffic(self):
        a, b, c, reply = frames()
        for extra in (packet(800, 1, True, peer=IPv6Address("fd00:2::5")),
                      packet(800, 1, service=5541)):
            with self.assertRaises(ValueError):
                self.check((a, extra, b, c, reply))

    def test_reused_random_part(self):
        rows, items = log(), frames()
        repeated = nonce(1)[:-1] + "2"
        rows[4].update(nonce=repeated, reply=f"ot udp send {HOST} {PORT} {repeated}")
        items[1] = packet(SEND[1], 2, token=repeated)
        with self.assertRaises(ValueError):
            self.check(items, rows)

    def test_independent_tap_clock(self):
        items = [packet(ms+60000, i) for i, ms in enumerate(SEND, 1)]
        self.check(items + [packet(ECHO+60100, 3, True)])
        with self.assertRaises(ValueError):
            self.check(items + [packet(ECHO+60101, 3, True)])

    def test_wire_timing(self):
        for i, substitute in ((1, packet(SEND[1]-500, 2)), (2, packet(SEND[2]+500, 3)),
                              (3, packet(SEND[2], 3, True)), (3, packet(ECHO+500, 3, True)),
                              (3, packet(SEND[2]+10000, 3, True))):
            items = frames()
            items[i] = substitute
            with self.subTest(index=i), self.assertRaises(ValueError):
                self.check(items)

    def test_client_log(self):
        for i, changes in ((0, dict(count=4)), (0, dict(timeout=9)), (0, dict(port=49154)),
                           (0, dict(interface="en1")), (0, dict(service=5541)), (1, dict(nonce=nonce(2))),
                           (1, dict(reply=log()[4]["reply"])), (2, dict(event="echo")), (3, dict(seq=2)), (4, dict(seq=1)),
                           (8, dict(event="stale")), (8, dict(elapsed_ms=999)),
                           (10, dict(duplicate=1)), (10, dict(echo=2)), (10, dict(timeout=1))):
            rows = log()
            rows[i].update(changes)
            with self.subTest(index=i, changes=changes), self.assertRaises(ValueError):
                self.check(rows=rows)
        for i in range(len(log())):
            rows = log()
            del rows[i]
            with self.subTest(missing=i), self.assertRaises(ValueError):
                self.check(rows=rows)

    def test_clocks(self):
        for start, stop, delta in ((2, 3, -1), (9, 10, -2), (8, 9, 9000), (4, 11, 2000)):
            rows = log()
            for row in rows[start:stop]:
                for key in ("time_ns", "monotonic_ns"):
                    row[key] += delta*MS
            if start == 8:
                rows[8]["elapsed_ms"] += delta
            with self.subTest(start=start), self.assertRaises(ValueError):
                self.check(rows=rows)
        rows = log()
        for row in rows[4:]:
            row["time_ns"] += 250*MS
        self.check(rows=rows)
        for row in rows[4:]:
            row["time_ns"] += MS
        with self.assertRaises(ValueError):
            self.check(rows=rows)


if __name__ == "__main__":
    unittest.main()
