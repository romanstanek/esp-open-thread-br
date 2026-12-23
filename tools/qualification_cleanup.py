"""Discard reproducible compiler outputs only after publishing a qualification report."""
import filecmp
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

# verify.py inspects these objects with nm during offline rechecks.
KEEP = {"esp_ota_ops.c.obj", "usb_rcp_transport.c.obj"}
HOST_BUILDS = {
    "unit": None, "return": None, "mpl": None, "btmf": None,
    "srp": "LAB_SRP_BUILD", "bbr": "LAB_BBR_BUILD", "native-mdns": "LAB_NATIVE_MDNS_BUILD",
}


def targets(build):
    # Use the active graph, not a recursive suffix glob or the history of
    # previous configurations. Ninja's targets tool executes no build rules.
    graph = subprocess.check_output(["ninja", "-t", "targets", "all"], cwd=build, text=True)
    for line in graph.splitlines():
        name, _, rule = line.rpartition(": ")
        path = Path(name)
        if re.match(r"(?:C|CXX|ASM)_COMPILER__", rule) and path.suffix in (".o", ".obj"):
            yield path
        elif re.match(r"(?:C|CXX|ASM)_STATIC_LIBRARY_LINKER__", rule) and path.suffix == ".a":
            # ESP-IDF also copies this archive under two compatibility
            # names in a post-build rule. Only prune byte-identical copies.
            if path == Path("esp-idf/mbedtls/mbedtls/tf-psa-crypto/core/libtfpsacrypto.a"):
                source = build / path
                for name in ("libtfpsacrypto.a", "libmbedcrypto.a"):
                    copy = build / path.parents[2] / "library" / name
                    if (source.is_file() and source.resolve() == source and
                            copy.is_file() and copy.resolve() == copy and filecmp.cmp(source, copy, shallow=False)):
                        yield copy.relative_to(build)
            yield path


def host_objects():
    # Direct cc invocations in test.sh and tests/*.sh have no Ninja graph.
    common = "listeners mld forward nd policy listener_snapshot listener_exchange thread_listeners".split()
    for stem in common + ["transit"]:
        yield Path(stem + ".c.o")
    for stem in common + ["group"]:
        yield Path("group-main-" + stem + ".c.o")
    yield Path("group-tests-group.c.o")
    yield Path("eth_membership.o")
    for name in ("spinel.o", "exit_code.o"):
        yield Path("spinel-live") / name
        if not os.getenv("LAB_SPINEL_RESET_BUILD"):
            yield Path("spinel-reset") / name
    if not os.getenv("LAB_BTMF_BUILD"):
        yield from map(Path, ("btmf.backend.o", "btmf.test.o"))
    if not os.getenv("LAB_MDNS_LWIP_BUILD"):
        yield from map(Path, ("mdns_lwip.backend.o", "mdns_lwip.binding.o", "mdns_lwip.test.o"))


def cleanup(root, builds, *, host):
    """Only CLI runners call this. An incomplete cleanup cannot invalidate a report."""
    projects = []
    for build in builds:
        if build.parent == root and build.name.startswith("build-"):
            projects.extend((build, build / "bootloader"))
    if host:
        projects.extend(root / ("build-ot-" + name) for name, override in HOST_BUILDS.items()
                        if not override or not os.getenv(override))
        projects.append(root / "build-host")

    count = size = 0
    for build in projects:
        try:
            if not build.is_dir() or build.resolve() != build:
                continue
            if build == root / "build-host":
                files = host_objects()
            else:
                cache = build / "CMakeCache.txt"
                graph = build / "build.ninja"
                if not all(p.is_file() and p.resolve() == p for p in (cache, graph)):
                    continue
                if f"CMAKE_CACHEFILE_DIR:INTERNAL={build}" not in cache.read_text().splitlines():
                    continue
                files = targets(build)
            for relative in files:
                if relative.is_absolute() or ".." in relative.parts or relative.name in KEEP:
                    continue
                path = build / relative
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.resolve() != path:
                    continue
                path.unlink()
                count += 1
                size += info.st_size
        except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
            print(f"Warning: incomplete compiler cleanup in {build}: {error}", file=sys.stderr)
    print(f"Removed {count} compiler intermediates ({size / 2**20:.1f} MiB)")
