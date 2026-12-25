"""Check staged primary RTTs against the independent wire deadline."""
from io import BytesIO
from pathlib import Path
from runpy import run_path
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
fixtures = run_path(str(HERE / "handoff_taps.py"))
capture = run_path(str(HERE / "handoff_preflight.py"))["capture"]


class PrimaryDeadlines(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        fixtures["all_passes"](root)
        cls.stem = root / "campaign/staged-first/session-mp"
        cls.tap = root / "synthetic.pcap"
        cls.large = cls.stem.with_suffix(".large").read_text()
        cls.stream = fixtures["scan"](cls.stem.with_suffix(".ping").read_text(), 8)

    def test_wire_deadline(self):
        # The host reports a timely reply in every case. Move only its tap
        # timestamp, within the host comparison tolerance. Leave enough
        # time before withdrawal even for the late guard replies.
        for seq in (18, 19, 20, 34, 35):
            field = "guard_on_survivor" if seq < 22 else "final_on_survivor"
            delays = [self.stream.rtts_ms[i] for i in range(self.stream.sent)]
            delays[seq] = 999
            text = capture(8, self.stream.sends_us[0] / 1e6 - 43200, delays)
            host, peer = self.stream.pair
            ping = text.replace("fd01::1", str(host)).replace("fd02::2", str(peer))
            self.stem.with_suffix(".ping").write_text(ping)
            data = fixtures["make_tap"](ping, "m", "p", staged=True, large=self.large)
            rows = dict(enumerate(fixtures["_frames"](BytesIO(data))))
            # Only the primary train has eight payload bytes. The fixture
            # has no VLAN tags and the sequence precedes the payload.
            request, reply = [i for i, (_, frame) in rows.items()
                              if len(frame) == 14 + 40 + 8 + 8 and int.from_bytes(frame[-10:-8], "big") == seq]
            for rtt in (999_999_999, 1_000_000_000, 1_001_000_000):
                with self.subTest(seq=seq, rtt_ns=rtt):
                    rows[reply] = rows[request][0] + rtt, rows[reply][1]
                    self.tap.write_bytes(fixtures["_wire"]["pcap"](rows))
                    event, _, _ = fixtures["inspect_edge"](self.stem, self.tap, fixtures["INVENTORY"],
                                                            "staged", "m", "p", "UTC")
                    for name in ("guard_on_survivor", "final_on_survivor"):
                        self.assertIs(event[name], name != field or rtt < 1_000_000_000)


if __name__ == "__main__":
    unittest.main()
