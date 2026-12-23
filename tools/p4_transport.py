"""Check the P4 transport manifest, lock and optional installed component."""
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

import yaml
from idf_component_tools.errors import ProcessingError
from idf_component_tools.hash_tools.calculate import check_no_symlinks, hash_dir
from idf_component_tools.hash_tools.errors import HashNotEqualError
from idf_component_tools.manager import ManifestManager
from idf_component_tools.utils import ProjectRequirements

NAME = "esp_thread_usb_rcp"
TARGET = "esp32p4"


def _is_https_url(value):
    if not isinstance(value, str) or any(ch.isspace() for ch in value):
        return False
    parsed = urlparse(value)
    return parsed.scheme == "https" and bool(parsed.netloc)


def verify(root, installed=None):
    root = Path(root)
    manifest_path = root / "idf_component.yml"
    manifest_doc = yaml.safe_load(manifest_path.read_text())
    lock_doc = yaml.safe_load((root / "dependencies.esp32p4.lock").read_text())
    if not isinstance(manifest_doc, dict) or not isinstance(lock_doc, dict):
        raise ValueError("invalid P4 manifest or lock format")

    deps = manifest_doc.get("dependencies")
    lock_deps = lock_doc.get("dependencies")
    dep = deps.get(NAME) if isinstance(deps, dict) else None
    lock = lock_deps.get(NAME) if isinstance(lock_deps, dict) else None
    if (not isinstance(dep, dict) or not isinstance(lock, dict)
            or not set(dep) <= {"git", "version", "path"}
            or dep.get("path", ".") != "."
            or not _is_https_url(dep.get("git"))
            or not isinstance(dep.get("version"), str)
            or not re.fullmatch("[0-9a-f]{40}", dep["version"])
            or lock.get("version") != dep["version"]
            or lock.get("source") != {"type": "git", "git": dep["git"], "path": "."}):
        raise ValueError("USB transport pin mismatch")

    targets = lock.get("targets")
    if targets is not None and (not isinstance(targets, list) or TARGET not in targets):
        raise ValueError("USB transport lock does not target esp32p4")

    expected = lock.get("component_hash")
    if not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected):
        raise ValueError("invalid transport component hash")

    manager = ManifestManager(manifest_path, "main")
    if not manager.is_valid:
        raise ValueError("invalid P4 manifest")
    manifest = manager.load()
    if manifest.overrides or any(req.override_path for req in manifest.raw_requirements):
        raise ValueError("local component overrides are not allowed in P4 manifest")
    reqs = ProjectRequirements([manifest])

    manifest_hash = lock_doc.get("manifest_hash")
    direct_deps = lock_doc.get("direct_dependencies")
    expected_direct_deps = sorted({req.name for req in manifest.raw_requirements})
    if (lock_doc.get("target") != TARGET
            or not isinstance(manifest_hash, str)
            or not re.fullmatch("[0-9a-f]{64}", manifest_hash)
            or not reqs.matches_manifest_hash(manifest_hash)
            or not isinstance(direct_deps, list)
            or not all(isinstance(item, str) for item in direct_deps)
            or sorted(direct_deps) != expected_direct_deps
            or NAME not in direct_deps):
        raise ValueError("P4 lock does not match the manifest and target")

    # The manifest hash covers the input requirements, not the resolved
    # dependency records. The P4 profile pins both Ethernet drivers exactly.
    for name in expected_direct_deps:
        resolved = lock_deps.get(name)
        if not isinstance(resolved, dict) or not isinstance(resolved.get("version"), str) or not resolved["version"]:
            raise ValueError(f"missing resolved P4 dependency: {name}")
    for name in ("espressif/ethernet_init", "espressif/ip101"):
        if name not in expected_direct_deps or lock_deps[name]["version"] != deps.get(name):
            raise ValueError(f"P4 Ethernet version mismatch: {name}")

    if installed is not None:
        installed = Path(installed)
        if installed.is_symlink() or not installed.is_dir():
            raise ValueError("installed USB transport must be a real directory")
        try:
            check_no_symlinks(installed)
            actual = hash_dir(installed, exclude={".component_hash"}, exclude_default=False)
        except (HashNotEqualError, ProcessingError) as error:
            raise ValueError(f"installed USB transport integrity error: {error}") from error
        marker = installed / ".component_hash"
        # The manager's cached hash alone cannot detect local source changes.
        if not marker.is_file() or marker.read_text().strip() != expected or actual != expected:
            raise ValueError("installed USB transport differs from the P4 lock")


if __name__ == "__main__":
    if len(sys.argv) > 2:
        raise SystemExit("Usage: p4_transport.py [installed-component-dir]")
    try:
        verify(Path("experiments/p4-router"), Path(sys.argv[1]) if len(sys.argv) == 2 else None)
    except (KeyError, TypeError, ValueError, OSError, yaml.YAMLError) as error:
        raise SystemExit(f"P4 transport verification failed: {error}") from error
