"""Synthetic controls for the timed Nexus fragment evidence validator."""
import unittest

from nexus_fragments import validate, verify_snapshot


DROP = ("fragment mode=drop reply=0 tag=30242 offset=112 attempts=16 affected=16 tx=14 exhausted=1 "
        "peer=0 delivered=0 pending=1 next=1 next_us=156960 after=1 expired=1 expiry=2257 final=0 errors=1 other=0 "
        "tx_errors=1 reverse_errors=0 security=0 discarded=0")
MODES = ("drop", "first", "delay", "clean", "once", "discard")


def evidence(mode, reply, **changes):
    fields = dict(token.split("=") for token in DROP.split()[1:])
    fields.update(mode=mode, reply=reply, peer=reply)
    if mode == "first":
        fields.update(offset=0)
    if mode in ("first", "clean", "once"):
        fields.update(pending=0, after=0, expired=0, expiry=0, errors=0)
    if mode in ("delay", "clean", "once", "discard"):
        fields.update(attempts=2 if mode == "once" else 1, affected=int(mode not in ("clean", "discard")),
                      tx=0, exhausted=0, tx_errors=0, security=int(mode == "delay"), discarded=int(mode == "discard"))
    if mode in ("clean", "once"):
        fields.update(peer=1, delivered=1)
    fields.update(changes)
    return "fragment " + " ".join(f"{key}={value}" for key, value in fields.items())


class FragmentEvidence(unittest.TestCase):
    def test_reference_and_single_field_mutations(self):
        self.assertEqual(evidence("drop", 0), DROP)
        for mode in MODES:
            for reply in (0, 1):
                row = evidence(mode, reply)
                validate("Nexus start\n" + row + "\n", mode, reply)
                fields = dict(token.split("=") for token in row.split()[1:])
                for key in ("exhausted", "peer", "delivered", "pending", "next", "after",
                            "expired", "final", "errors", "other", "tx_errors", "reverse_errors", "security", "discarded"):
                    with self.subTest(mode=mode, reply=reply, key=key), self.assertRaises(ValueError):
                        validate(evidence(mode, reply, **{key: 1-int(fields[key])}), mode, reply)
                with self.subTest(mode=mode, reply=reply), self.assertRaises(ValueError):
                    validate(row, mode, 1-reply)

    def test_timeout_history(self):
        row = validate(DROP, "drop", 0)
        text = f"first_sent_ms=4294967295\nfrag_timeouts total=1 entries=r{2256:08x}007b0001{30242:04x}0070"
        verify_snapshot(text, row, 0)
        for bad in (text + "\n" + text, text.replace("=r", "=p"), text[:-1] + "8",
                    text.replace("007b", "007c"), text.replace("0001", "0002"),
                    text.replace("4294967295", "4294967294"), text.replace("total=1", "total=0")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                verify_snapshot(bad, row, 0)

    def test_wrong_loss_mechanism(self):
        for mode in MODES:
            for other in MODES:
                if mode != other:
                    # Keep the requested label but substitute the other
                    # mechanism's entire internally consistent result.
                    row = evidence(other, 0).replace(f"mode={other}", f"mode={mode}")
                    with self.subTest(mode=mode, other=other), self.assertRaises(ValueError):
                        validate(row, mode, 0)

    def test_fragment_and_retry_limits(self):
        for mode, changes in (("drop", dict(tag=0)), ("drop", dict(tag=65536)), ("drop", dict(offset=0)),
                              ("drop", dict(offset=113)), ("first", dict(offset=112)),
                              ("drop", dict(attempts=15, affected=15)), ("drop", dict(affected=15)),
                              ("drop", dict(tx=0)), ("delay", dict(tx=14)),
                              ("once", dict(attempts=1)), ("clean", dict(affected=1))):
            with self.subTest(mode=mode, changes=changes), self.assertRaises(ValueError):
                validate(evidence(mode, 0, **changes), mode, 0)

    def test_expiry_and_fresh_ping(self):
        validate(evidence("drop", 1, tag=65535, expiry=4000, next_us=1000000), "drop", 1)
        validate(evidence("delay", 0, tag=1, expiry=2001), "delay", 0)
        for mode, changes in (("drop", dict(expiry=0)), ("delay", dict(expiry=1999)),
                              ("drop", dict(expiry=2000)),
                              ("drop", dict(expiry=4001)), ("first", dict(expiry=2257)),
                              ("once", dict(expiry=2257)), ("drop", dict(next_us=0)),
                              ("drop", dict(next_us=1000001))):
            with self.subTest(mode=mode, changes=changes), self.assertRaises(ValueError):
                validate(evidence(mode, 1, **changes), mode, 1)

    def test_incomplete_duplicate_or_mislabeled(self):
        for text in ("", DROP + "\n" + DROP, DROP + "\n" + evidence("once", 0),
                     DROP.replace(" tag=30242", ""), DROP + " other=0", DROP.replace("tx=14", "tx=-1"),
                     DROP.replace("mode=drop", "mode=first")):
            with self.subTest(text=text), self.assertRaises(ValueError):
                validate(text, "drop", 0)


if __name__ == "__main__":
    unittest.main()
