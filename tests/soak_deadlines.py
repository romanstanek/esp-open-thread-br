"""Failback timing windows use only validated wired replies."""
from pathlib import Path
import sys
import tempfile
import unittest

from runpy import run_path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from soak_deadlines import analyze, windows


class Deadlines(unittest.TestCase):
    def test_inclusive_boundaries(self):
        values = [n + offset for n in (500, 1000, 1500, 2000) for offset in (-0.001, 0, 0.001)]
        self.assertEqual(windows(values)["later_than_ms"], {"500": 10, "1000": 7, "1500": 4, "2000": 1})

    def test_prefix(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            run_path(str(Path(__file__).with_name("soak_paths.py")))["smoke"](root)
            summary = analyze(root, root, "smoke", limit=1)
            self.assertTrue(summary["diagnostic_only"])
            self.assertEqual(summary["validated_rounds"], 2)
            self.assertEqual(set(summary["wired"]), {"wired_s3_1232", "wired_waveshare_8"})
            self.assertEqual(sum(row["replies"] for row in summary["wired"].values()), 4)
            for limit in (0, 3):
                with self.assertRaises(ValueError):
                    analyze(root, root, "smoke", limit=limit)
            # Corruption outside the requested prefix must still fail replay.
            log = root / "wired.txt"
            log.write_text(log.read_text()[:-30])
            with self.assertRaises(ValueError):
                analyze(root, root, "smoke", limit=1)


if __name__ == "__main__":
    unittest.main()
