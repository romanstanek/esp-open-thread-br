"""Offline P4 transport integrity checks with a synthetic installed component."""
import shutil
import sys
import tempfile
from pathlib import Path

import yaml
from idf_component_tools.hash_tools.calculate import hash_dir

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from p4_transport import NAME, verify


def reject(root, installed):
    try:
        verify(root, installed)
    except ValueError:
        return
    raise AssertionError("accepted a mismatched P4 transport")


profile = ROOT / "experiments/p4-router"
verify(profile)
with tempfile.TemporaryDirectory() as work:
    root = Path(work)
    shutil.copy(profile / "idf_component.yml", root)
    path = root / "dependencies.esp32p4.lock"
    lock = yaml.safe_load((profile / path.name).read_text())
    dep = lock["dependencies"][NAME]
    component = root / NAME
    component.mkdir()
    source = component / "usb_rcp_transport.c"
    source.write_text("int original;\n")
    dep["component_hash"] = hash_dir(component)
    path.write_text(yaml.safe_dump(lock))
    marker = component / ".component_hash"
    marker.write_text(dep["component_hash"])
    verify(root, component)
    source.write_text("int changed;\n")
    reject(root, component)
    source.write_text("int original;\n")
    marker.write_text("0" * 64)
    reject(root, component)
    marker.write_text(dep["component_hash"])
    dep["version"] = "0" * 40
    path.write_text(yaml.safe_dump(lock))
    reject(root, component)
print("PASS  P4 USB transport pin, installed content and cache marker")
