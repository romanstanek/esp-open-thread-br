"""Check qualification cleanup against temporary build trees and fake Ninja targets."""
import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import qualification_cleanup as cleanup
import qualify
import qualify_fleet
import qualify_ota


class NinjaGraph(unittest.TestCase):
    def test_post_build_copies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            base = root / "esp-idf/mbedtls/mbedtls"
            lib = base / "tf-psa-crypto/core/libtfpsacrypto.a"
            lib.parent.mkdir(parents=True)
            lib.write_bytes(b"generated")
            copies = base / "library"
            copies.mkdir()
            same = copies / "libmbedcrypto.a"
            same.write_bytes(lib.read_bytes())
            (copies / lib.name).write_bytes(b"unrelated")
            graph = f"{lib.relative_to(root)}: CXX_STATIC_LIBRARY_LINKER__tfpsacrypto_"
            with patch("subprocess.check_output", return_value=graph):
                self.assertEqual(list(cleanup.targets(root)), [same.relative_to(root), lib.relative_to(root)])

    def test_only_compiler_and_static_library_rules(self):
        graph = """CMakeFiles/a.dir/test.c.obj: C_COMPILER__a_unscanned_
src/libcore.a: CXX_STATIC_LIBRARY_LINKER__core_Debug
src/CMakeFiles/b.dir/main.cpp.o: CXX_COMPILER__b_Debug
boot.S.obj: ASM_COMPILER__boot_
vendor.a: CUSTOM_COMMAND
firmware.elf: C_EXECUTABLE_LINKER__firmware
source.c: C_COMPILER__a
"""
        with patch("subprocess.check_output", return_value=graph):
            self.assertEqual(list(cleanup.targets(Path("fixture"))), [
                Path("CMakeFiles/a.dir/test.c.obj"), Path("src/libcore.a"),
                Path("src/CMakeFiles/b.dir/main.cpp.o"), Path("boot.S.obj")])


class QualificationCleanup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.targets = {}
        self.build = self.ninja(self.root / "build-btmf-s3")
        self.boot = self.ninja(self.build / "bootloader")
        mock = patch.object(cleanup, "targets", side_effect=lambda build: iter(self.targets.get(build, ())))
        mock.start()
        self.addCleanup(mock.stop)

    def ninja(self, build):
        build.mkdir(parents=True)
        (build / "build.ninja").write_text("# fixture\n")
        (build / "CMakeCache.txt").write_text(f"CMAKE_CACHEFILE_DIR:INTERNAL={build}\n")
        self.targets[build] = []
        return build

    def file(self, build, name, *, generated=False):
        path = build / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")
        if generated:
            self.targets[build].append(Path(name))
        return path

    def test_cleanup_after_cli_success_only(self):
        matrix = [f"build-{prefix}{board}" for prefix in ("", "ota-", "srp-", "mdns-")
                  for board in ("s3", "c3", "waveshare")]
        fleet = ["build-btmf-s3", "build-btmf-waveshare", "build-btmf-mp10", "build-p4-btmf"]
        for runner, args, builds, host in (
            (qualify, [], matrix, True),
            (qualify_fleet, [], fleet, True),
            (qualify_ota, ["mp10"], ["build-ota-mp10"], False),
            (qualify_ota, ["p4"], ["build-p4-ota"], False),
            (qualify_ota, ["p4", "--profile", "ota-recovery"], ["build-p4-ota-recovery"], False),
        ):
            root = self.root / builds[0]
            objects, artifacts = [], []
            for name in builds:
                for build in (root / name, root / name / "bootloader"):
                    objects.append(self.file(self.ninja(build), "app.obj", generated=True))
                    artifacts.append(self.file(build, "firmware.bin"))
            unrelated = self.file(self.ninja(root / "build-unrelated"), "app.obj", generated=True)
            direct = self.file(root, "build-host/transit.c.o")
            with self.subTest(runner=runner.__name__, args=args), patch.object(runner, "ROOT", root), \
                    patch.object(qualify_fleet, "EVIDENCE", root), patch.object(runner, "qualify") as run, \
                    patch.dict(os.environ, IDF_PATH=str(root)), patch.object(sys, "argv", ["cli", *args]), \
                    contextlib.redirect_stderr(io.StringIO()):
                run.side_effect = ValueError("failed build")
                with self.assertRaises(SystemExit):
                    runner.main()
                self.assertTrue(all(path.exists() for path in [*objects, direct]))
                run.side_effect = None
                with self.assertRaises(SystemExit):  # no published report
                    runner.main()
                self.assertTrue(all(path.exists() for path in [*objects, direct]))

                def publish(idf, directory=root, *args):
                    (directory / "report.json").write_text('{"builds": []}')

                run.side_effect = publish
                runner.main()
                for obj in objects:
                    self.assertFalse(obj.exists(), obj)
                for artifact in [*artifacts, unrelated]:
                    self.assertEqual(artifact.read_bytes(), b"fixture")
                self.assertEqual(direct.exists(), not host)

    def test_rechecks_leave_intermediates_alone(self):
        direct = self.file(self.root, "build-host/transit.c.o")
        self.file(self.root, "report.json").write_text('{"logs": {}}')
        with patch.dict(os.environ, IDF_PATH=str(self.root)), patch("subprocess.run"), \
                patch.object(qualify_fleet, "ROOT", self.root), patch.object(qualify_fleet, "EVIDENCE", self.root), \
                patch.object(qualify_fleet, "recheck"), patch.object(sys, "argv", ["cli", "--check"]):
            qualify_fleet.main()
            self.assertTrue(direct.exists())
        for mode in ("--check-artifacts", "--check-logs"):
            with patch.object(qualify, "ROOT", self.root), patch.object(qualify, "command_logs", return_value={}), \
                    patch.object(qualify, "check_artifacts"), patch.object(sys, "argv", ["cli", mode, str(self.root)]):
                with self.assertRaises(SystemExit) as done:
                    qualify.main()
                self.assertEqual(done.exception.code, 0)
                self.assertTrue(direct.exists())

    def test_only_disposable_outputs(self):
        discard = [self.file(build, name, generated=True)
                   for build in (self.build, self.boot)
                   for name in ("esp-idf/main/CMakeFiles/x.dir/foo.c.obj", "esp-idf/main/libmain.a")]
        keep = [self.file(self.build, name) for name in (
            "esp-idf/main/CMakeFiles/x.dir/unlisted.c.obj", "esp-idf/main/libunlisted.a",
            "open_br_ping.elf", "open_br_ping.bin", "open_br_ping.map", "compile_commands.json",
            "config/sdkconfig.h", "bootloader/bootloader.bin", "bootloader/config/sdkconfig.h",
            "btmf_udp6.cpp", "split_dnssd.cpp")]
        for component, name in (("app_update", "esp_ota_ops.c.obj"),
                                ("esp_thread_usb_rcp", "usb_rcp_transport.c.obj")):
            keep.append(self.file(self.build, f"esp-idf/{component}/CMakeFiles/x.dir/{name}", generated=True))
        other = self.ninja(self.root / "build-btmf-mp10")
        keep.append(self.file(other, "esp-idf/main/libmain.a", generated=True))
        for _ in range(2):
            cleanup.cleanup(self.root, [self.build], host=False)
            for path in discard:
                self.assertFalse(path.exists(), path)
            for path in keep:
                self.assertEqual(path.read_bytes(), b"fixture", path)
            for build in (self.build, self.boot, other):
                self.assertTrue((build / "build.ninja").is_file())
                self.assertTrue((build / "CMakeCache.txt").is_file())

    def test_unsafe_targets(self):
        parent = self.build / "esp-idf/main"
        outside = self.file(self.root, "esp-idf/main/liboutside.a")
        redirected = self.file(self.root, "external/libredirect.a")
        absolute = self.file(parent, "libabsolute.a")
        hard = parent / "libhard.a"
        original = self.file(self.root, "external/liboriginal.a")
        os.link(original, hard)
        link = parent / "liblink.a"
        link.symlink_to(outside)
        directory = self.build / "esp-idf/redirect"
        directory.symlink_to(redirected.parent, target_is_directory=True)
        self.targets[self.build].extend([
            absolute, Path("../esp-idf/main/liboutside.a"), Path("esp-idf/redirect/libredirect.a"),
            hard.relative_to(self.build), link.relative_to(self.build)])
        ordinary = self.file(parent, "libmain.a")
        self.targets[self.build].append(ordinary.relative_to(self.build))
        cleanup.cleanup(self.root, [self.build], host=False)
        self.assertFalse(ordinary.exists())
        self.assertTrue(link.is_symlink() and directory.is_symlink())
        for path in (outside, redirected, absolute, hard, original, link):
            self.assertEqual(path.read_bytes(), b"fixture", path)

    def test_spinel_override(self):
        reset = self.file(self.root, "build-host/spinel-reset/spinel.o")
        live = self.file(self.root, "build-host/spinel-live/exit_code.o")
        with patch.dict(os.environ, LAB_SPINEL_RESET_BUILD="elsewhere"):
            cleanup.cleanup(self.root, [], host=True)
        self.assertTrue(reset.exists())
        self.assertFalse(live.exists())

    def test_host_opt_in(self):
        host = self.ninja(self.root / "build-ot-return")
        obj = self.file(host, "CMakeFiles/group_lan.dir/main/group.c.o", generated=True)
        other = self.file(host, "CMakeFiles/group_lan.dir/main/unlisted.c.o")
        direct = self.file(self.root, "build-host/transit.c.o")
        unlisted = self.file(self.root, "build-host/other.c.o")
        log = self.file(self.root, "build-fleet-qualification/host.log")
        cleanup.cleanup(self.root, [self.build], host=False)
        self.assertTrue(obj.is_file() and direct.is_file())
        cleanup.cleanup(self.root, [self.build], host=True)
        self.assertFalse(obj.exists())
        self.assertFalse(direct.exists())
        self.assertTrue(other.is_file() and unlisted.is_file() and log.is_file())

    def test_wrong_cache_or_linked_graph(self):
        archive = self.file(self.build, "esp-idf/main/libmain.a", generated=True)
        boot = self.file(self.boot, "esp-idf/main/libmain.a", generated=True)
        (self.build / "CMakeCache.txt").write_text(f"CMAKE_CACHEFILE_DIR:INTERNAL={self.boot}\n")
        graph = self.boot / "build.ninja"
        graph.unlink()
        graph.symlink_to(self.build / "build.ninja")
        cleanup.cleanup(self.root, [self.build], host=False)
        self.assertTrue(archive.is_file() and boot.is_file())

    def test_host_overrides(self):
        host = self.ninja(self.root / "build-ot-srp")
        obj = self.file(host, "CMakeFiles/x.dir/foo.c.o", generated=True)
        direct = self.file(self.root, "build-host/mdns_lwip.backend.o")
        with patch.dict(os.environ, LAB_SRP_BUILD="elsewhere", LAB_MDNS_LWIP_BUILD="elsewhere"):
            cleanup.cleanup(self.root, [self.build], host=True)
        self.assertTrue(obj.is_file() and direct.is_file())


if __name__ == "__main__":
    unittest.main()
