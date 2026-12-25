"""Check boot ID coverage in standalone handoff health replay."""
from pathlib import Path
from runpy import run_path
import tempfile
import unittest

all_passes = run_path(str(Path(__file__).with_name("handoff_trial.py")))["all_passes"]
from handoff_health import radio_health
from handoff_peers import BOARDS


class Health(unittest.TestCase):
    def test_consistently_missing_or_unexpected_boot_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            all_passes(root, boot_ids=("s", "p"))
            session = root / "campaign" / "immediate-first"
            captures = [session / side for side in ("before", "after")]
            for label, board in BOARDS.items():
                with self.subTest(board=board):
                    paths = [directory / (label + ".log") for directory in captures]
                    original = [path.read_text() for path in paths]
                    key = "p4" if label == "p" else "uart"
                    present = label in ("s", "p")
                    for path, text in zip(paths, original):
                        if present:
                            lines = text.splitlines(keepends=True)
                            text = "".join(line for line in lines if not line.startswith(key + "_boot_id="))
                        else:
                            text = text.replace("partition=17\n", "partition=17\nuart_boot_id=0000000000000001\n")
                        path.write_text(text)
                    # Both brackets still agree, even across the full interval.
                    self.assertEqual(radio_health(captures)[board]["boot_id_checked"], not present)
                    for subset in (captures[:1], captures):
                        with self.assertRaisesRegex(ValueError, f"{board}: boot ID coverage mismatch"):
                            radio_health(subset, builds=root)
                    for path, text in zip(paths, original):
                        path.write_text(text)


if __name__ == "__main__":
    unittest.main()
