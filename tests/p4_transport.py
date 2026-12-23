"""Offline P4 transport integrity checks with a synthetic installed component."""
import copy
import os
import shutil
import sys
import tempfile
from pathlib import Path

import yaml
from idf_component_tools.hash_tools.calculate import hash_dir
from idf_component_tools.manager import ManifestManager
from idf_component_tools.utils import ProjectRequirements

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from p4_transport import NAME, verify


def reject(root, installed=None):
    try:
        verify(root, installed)
    except ValueError:
        return
    raise AssertionError("accepted a mismatched P4 transport")


def manifest_hash_for(manifest_path):
    previous = os.environ.get("IDF_TARGET")
    os.environ["IDF_TARGET"] = "esp32p4"
    try:
        manager = ManifestManager(manifest_path, "main")
        assert manager.is_valid, manager.validation_errors
        return ProjectRequirements([manager.load()]).manifest_hash
    finally:
        if previous is None:
            os.environ.pop("IDF_TARGET", None)
        else:
            os.environ["IDF_TARGET"] = previous


profile = ROOT / "experiments/p4-router"
verify(profile)
with tempfile.TemporaryDirectory() as work:
    root = Path(work)
    manifest_path = root / "idf_component.yml"
    lock_path = root / "dependencies.esp32p4.lock"
    base_manifest = yaml.safe_load((profile / manifest_path.name).read_text())
    base_lock = yaml.safe_load((profile / lock_path.name).read_text())

    component = root / NAME
    component.mkdir()
    source = component / "usb_rcp_transport.c"
    source.write_text("int original;\n")
    component_hash = hash_dir(component, exclude={".component_hash"}, exclude_default=False)
    base_lock["dependencies"][NAME]["component_hash"] = component_hash
    marker = component / ".component_hash"
    marker.write_text(component_hash)

    def reset_files():
        shutil.copy(profile / manifest_path.name, manifest_path)
        lock_path.write_text(yaml.safe_dump(base_lock))

    reset_files()
    verify(root, component)

    # Installed content and cache marker checks
    source.write_text("int changed;\n")
    reject(root, component)
    source.write_text("int original;\n")

    marker.write_text("0" * 64)
    reject(root, component)
    marker.unlink()
    reject(root, component)
    marker.write_text(component_hash)

    # Files hidden by hash_dir's DEFAULT_EXCLUDE and nested .component_hash
    build_dir = component / "build"
    build_dir.mkdir()
    (build_dir / "injected.c").write_text("int extra;\n")
    reject(root, component)
    shutil.rmtree(build_dir)

    sub_dir = component / "sub"
    sub_dir.mkdir()
    (sub_dir / ".component_hash").write_text(component_hash)
    reject(root, component)
    shutil.rmtree(sub_dir)

    checksums = component / "CHECKSUMS.json"
    checksums.write_text("{}\n")
    reject(root, component)
    checksums.unlink()

    # Symlinks in or at the installed component directory
    outside = root / "outside"
    outside.mkdir()
    (outside / "injected.c").write_text("int outside;\n")
    linked_dir = component / "linked"
    linked_dir.symlink_to(outside)
    reject(root, component)
    linked_dir.unlink()

    outside_src = outside / "usb_rcp_transport.c"
    outside_src.write_text("int original;\n")
    source.unlink()
    source.symlink_to(outside_src)
    reject(root, component)
    source.unlink()
    source.write_text("int original;\n")

    broken = component / "broken"
    broken.symlink_to(root / "nonexistent")
    reject(root, component)
    broken.unlink()

    linked_root = root / "linked_component"
    linked_root.symlink_to(component)
    reject(root, linked_root)
    linked_root.unlink()

    verify(root, component)

    # Lock pin, target, direct_dependencies and manifest_hash drift checks
    mutated_lock = copy.deepcopy(base_lock)
    mutated_lock["dependencies"][NAME]["version"] = "0" * 40
    lock_path.write_text(yaml.safe_dump(mutated_lock))
    reject(root, component)

    mutated_lock = copy.deepcopy(base_lock)
    mutated_lock["target"] = "esp32s3"
    lock_path.write_text(yaml.safe_dump(mutated_lock))
    reject(root, component)

    mutated_lock = copy.deepcopy(base_lock)
    mutated_lock["direct_dependencies"].remove(NAME)
    lock_path.write_text(yaml.safe_dump(mutated_lock))
    reject(root, component)

    mutated_lock = copy.deepcopy(base_lock)
    mutated_lock["dependencies"][NAME]["targets"] = ["esp32s3"]
    lock_path.write_text(yaml.safe_dump(mutated_lock))
    reject(root, component)

    mutated_lock = copy.deepcopy(base_lock)
    mutated_lock["dependencies"][NAME]["source"]["extra"] = "unexpected"
    lock_path.write_text(yaml.safe_dump(mutated_lock))
    reject(root, component)

    # Listing a direct dependency is insufficient without a resolved record.
    for name in ("idf", "espressif/ethernet_init", "espressif/ip101"):
        mutated_lock = copy.deepcopy(base_lock)
        del mutated_lock["dependencies"][name]
        lock_path.write_text(yaml.safe_dump(mutated_lock))
        reject(root, component)
    for name in ("espressif/ethernet_init", "espressif/ip101"):
        mutated_lock = copy.deepcopy(base_lock)
        mutated_lock["dependencies"][name]["version"] = "0.0.1"
        lock_path.write_text(yaml.safe_dump(mutated_lock))
        reject(root, component)

    # Unsynced manifest edit (lock manifest_hash stale)
    reset_files()
    mutated_manifest = copy.deepcopy(base_manifest)
    mutated_manifest["dependencies"]["espressif/ip101"] = "1.2.0"
    manifest_path.write_text(yaml.safe_dump(mutated_manifest))
    reject(root, component)

    # Manifest override_path, top-level overrides, path, rules and non-HTTPS git (even with updated manifest_hash)
    def write_manifest_with_synced_lock(manifest_obj, lock_obj=None):
        manifest_path.write_text(yaml.safe_dump(manifest_obj))
        lock_copy = copy.deepcopy(base_lock if lock_obj is None else lock_obj)
        lock_copy["manifest_hash"] = manifest_hash_for(manifest_path)
        lock_path.write_text(yaml.safe_dump(lock_copy))

    mutated_manifest = copy.deepcopy(base_manifest)
    mutated_manifest["dependencies"][NAME]["override_path"] = str(outside)
    write_manifest_with_synced_lock(mutated_manifest)
    reject(root, component)

    mutated_manifest = copy.deepcopy(base_manifest)
    mutated_manifest["dependencies"]["espressif/ip101"] = {"version": "1.1.0", "override_path": str(outside)}
    write_manifest_with_synced_lock(mutated_manifest)
    reject(root, component)

    mutated_manifest = copy.deepcopy(base_manifest)
    mutated_manifest["overrides"] = [{NAME: {"with": {NAME: {"path": str(outside)}}}}]
    write_manifest_with_synced_lock(mutated_manifest)
    reject(root, component)

    mutated_manifest = copy.deepcopy(base_manifest)
    mutated_manifest["dependencies"][NAME]["path"] = "subdir"
    write_manifest_with_synced_lock(mutated_manifest)
    reject(root, component)

    mutated_manifest = copy.deepcopy(base_manifest)
    mutated_manifest["dependencies"][NAME]["rules"] = [{"if": "target == esp32p4"}]
    write_manifest_with_synced_lock(mutated_manifest)
    reject(root, component)

    mutated_manifest = copy.deepcopy(base_manifest)
    mutated_manifest["dependencies"][NAME]["git"] = "file:///tmp/esp-thread-usb-rcp.git"
    mutated_lock = copy.deepcopy(base_lock)
    mutated_lock["dependencies"][NAME]["source"]["git"] = "file:///tmp/esp-thread-usb-rcp.git"
    write_manifest_with_synced_lock(mutated_manifest, mutated_lock)
    reject(root, component)

    reset_files()
    verify(root, component)

print("PASS  P4 USB transport pin, manifest/lock alignment, installed content and cache marker")
