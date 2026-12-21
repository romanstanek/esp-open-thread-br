"""Check the P4 transport manifest, lock and optional installed component."""
import re
import sys
from pathlib import Path

import yaml
from idf_component_tools.hash_tools.calculate import hash_dir

NAME = "esp_thread_usb_rcp"


def verify(root, installed=None):
    dep = yaml.safe_load((root / "idf_component.yml").read_text())["dependencies"][NAME]
    lock = yaml.safe_load((root / "dependencies.esp32p4.lock").read_text())["dependencies"][NAME]
    if (not re.fullmatch("[0-9a-f]{40}", dep["version"]) or lock["version"] != dep["version"]
            or lock["source"]["type"] != "git" or lock["source"]["git"] != dep["git"]
            or lock["source"]["path"] != "."):
        raise ValueError("USB transport pin mismatch")
    expected = lock["component_hash"]
    if not re.fullmatch("[0-9a-f]{64}", expected):
        raise ValueError("invalid transport component hash")
    if installed is not None:
        # The manager's cached hash alone cannot detect local source changes.
        if (installed / ".component_hash").read_text().strip() != expected or hash_dir(installed) != expected:
            raise ValueError("installed USB transport differs from the P4 lock")


if __name__ == "__main__":
    try:
        verify(Path("experiments/p4-router"), Path(sys.argv[1]) if len(sys.argv) > 1 else None)
    except (KeyError, TypeError, ValueError, OSError, yaml.YAMLError) as error:
        raise SystemExit(f"P4 transport verification failed: {error}") from error
