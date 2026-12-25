"""Exercise candidate retention, with no devices or project builds."""
from contextlib import ExitStack, redirect_stderr
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import qualify_fleet as fleet
from soak_usb import FORMAT as USB_TIMING


class FleetQualification(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.directory = self.root / "build-fleet-qualification"
        self.directory.mkdir()
        self.idf = self.root / "sdk"
        self.idf.mkdir()
        self.initial = dict(checkout=dict(commit="a"*40, dirty=False), sdk={}, idf_patch_sha256="b"*64)
        self.report = dict(scope=fleet.SCOPE, logs={}, builds=[], **self.initial)
        self.identities = {}
        for name in fleet.LOGS:
            (self.directory / (name + ".log")).write_text("" if name in ("sdk", "sdk-final") else name)
        for board in fleet.PROFILES:
            build = self.root / fleet.build_directory(board, btmf=True)
            project = self.root / "build-p4-btmf-project" if board == "p4" else self.root
            project.mkdir(exist_ok=True)
            for path in (*fleet.INPUTS, *fleet.FLASH, "open_br_ping.elf"):
                file = build / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes((board + path).encode())
            self.identities[board] = fleet.digest(build / "open_br_ping.elf")
            (build / "project_description.json").write_text(json.dumps(dict(
                project_path=str(project), build_dir=str(build), config_file=str(build / "sdkconfig"),
                idf_path=str(self.idf))))
            lock = self.root / {"mp10": "dependencies.mp10.lock",
                                "p4": "experiments/p4-router/dependencies.esp32p4.lock"}.get(board, "dependencies.lock")
            lock.parent.mkdir(parents=True, exist_ok=True)
            lock.write_bytes(b"lock")
            log = self.directory / f"btmf-{board}.log"
            with log.open("w") as out:
                print(f"board={board} app_elf_sha256={self.identities[board]}", file=out)
                for name in fleet.FLASH:
                    data = (build / name).read_bytes()
                    print(sha256(data).hexdigest(), len(data), name, file=out)
            self.report["builds"].append(fleet.record(self.root, self.directory, self.idf, board))
        self.report["logs"] = {path.name: fleet.digest(path) for path in self.directory.glob("*.log")}
        stack.enter_context(patch.multiple(fleet, ROOT=self.root, EVIDENCE=self.directory))
        stack.enter_context(patch.object(fleet, "environment", return_value=self.initial))
        stack.enter_context(patch.object(fleet.btmf_fleet, "check_p4_stage"))
        stack.enter_context(patch.object(fleet.subprocess, "run"))
        stack.enter_context(patch.object(fleet.btmf_fleet, "verify_fleet", return_value=self.identities))
        self.attachment = stack.enter_context(patch.object(fleet.btmf_fleet, "check_attachment"))

    def replay(self, status=None):
        fleet.recheck(self.idf, self.report, status)

    def test_health_markers_only_required_for_new_builds(self):
        self.replay()  # The retained fixture predates these markers.
        markers = b"\0req_seq\0reply_seq\0req_ms\0reply_ms\0 mac_unknown=%lu mac_sec=%lu\0"
        markers += b"admit_trace=end x_id=\0peer_trace=end id=\0drop_trace=end id="
        markers += b"\0return_trace=end id="
        markers += b"\0 router_events=%lu router_log=\0"
        markers += b" echo32_attempts=%lu echo32_outcomes=\0"
        markers += b"echoqueue\0echo_queue total=%lu entries=%s\n\0"
        markers += b"fragtimeouts\0frag_timeouts total=%lu entries=%s\n\0"
        omitted = None

        def execute(directory, name, *command):
            log = directory / (name + ".log")
            if not name.startswith("btmf-"):
                log.write_text(name)
                return fleet.digest(log)
            board = name.removeprefix("btmf-")
            build = self.root / fleet.build_directory(board, btmf=True)
            for filename in ("open_br_ping.elf", "open_br_ping.bin"):
                data = markers + (b"timing\0" + USB_TIMING if board == "p4" else b"")
                if omitted and omitted[:2] == (board, filename):
                    key = omitted[2].encode()
                    if key == b"timing":
                        data = data.replace(b"\0timing\0", b"\0other\0")
                    elif key == b"both":
                        data = data.partition(b" mac_unknown=")[0]
                    elif key == b"admission":
                        data = data.replace(fleet.ADMIT_MARKER, b"")
                    elif key in (b"peer", b"drop", b"return"):
                        data = data.replace(key + b"_trace=", b"")
                    else:
                        data = data.replace(key, b"other_" + key)
                (build / filename).write_bytes(board.encode() + data)
            self.identities[board] = fleet.digest(build / "open_br_ping.elf")
            with log.open("w") as out:
                print(f"board={board} app_elf_sha256={self.identities[board]}", file=out)
                for artifact in fleet.FLASH:
                    path = build / artifact
                    print(fleet.digest(path), path.stat().st_size, artifact, file=out)
            return fleet.digest(log)

        with patch.object(fleet, "fresh"), patch.object(fleet, "run", side_effect=execute):
            for board, key in zip(fleet.PROFILES, ("req_seq", "reply_seq", "req_ms", "reply_ms")):
                for name in ("open_br_ping.elf", "open_br_ping.bin"):
                    omitted = board, name, key
                    directory = self.root / f"missing-{board}-{name}"
                    with self.subTest(omitted=omitted), patch.object(fleet, "EVIDENCE", directory):
                        with self.assertRaisesRegex(ValueError, f"{board}: missing echo marker {key} in {name}"):
                            fleet.qualify(self.idf)
                        self.assertFalse((directory / "report.json").exists())
            for board in fleet.PROFILES:
                for name in ("open_br_ping.elf", "open_br_ping.bin"):
                    extra = ("timing", "usb_timing") if board == "p4" else ()
                    for key in ("mac_unknown", "mac_sec", "both", "admission", "peer", "drop", "return",
                                "router_events", "router_log", "echo32_attempts", "echo32_outcomes",
                                "echoqueue", "echo_queue", "fragtimeouts", "frag_timeouts", *extra):
                        omitted = board, name, key
                        directory = self.root / f"missing-{board}-{name}-{key}"
                        with self.subTest(omitted=omitted), patch.object(fleet, "EVIDENCE", directory):
                            error = {"timing": "USB write timing", "usb_timing": "USB write timing",
                                     "admission": "admission trace", "peer": "path trace",
                                     "drop": "path trace", "return": "return trace",
                                     "router_events": "router history", "router_log": "router history",
                                     "fragtimeouts": "fragment timeout", "frag_timeouts": "fragment timeout",
                                     "echoqueue": "host echo queue", "echo_queue": "host echo queue",
                                     "echo32_attempts": "echo reply outcomes", "echo32_outcomes": "echo reply outcomes"}
                            with self.assertRaisesRegex(ValueError, error.get(key, "MAC counter")):
                                fleet.qualify(self.idf)
                            self.assertFalse((directory / "report.json").exists())
            omitted = None
            directory = self.root / "complete"
            with patch.object(fleet, "EVIDENCE", directory):
                fleet.qualify(self.idf)
                self.assertTrue((directory / "report.json").is_file())

    def test_replay_retained_images_after_cleanup(self):
        path = self.directory / "report.json"
        path.write_text(json.dumps(self.report))
        pin = fleet.digest(path)
        with patch.dict(os.environ, IDF_PATH=str(self.idf)), patch.object(sys, "argv", ["cli", "--replay"]), \
                patch.object(fleet, "qualify"), patch("qualification_cleanup.cleanup") as cleanup:
            with patch.object(fleet, "recheck", side_effect=lambda *args: cleanup.assert_called_once()) as check:
                fleet.main()
                check.assert_called_once_with(self.idf, self.report, None)
            calls = fleet.subprocess.run.call_args_list
            fixtures = ("power_matrix", "power_discovery", "handoff_taps", "cable_console", "split_run",
                        "cold_fleet", "cold_carrier", "cold_taps", "cold_routes",
                        "matter_gateways", "child_resolution", "timed_fleet")
            self.assertEqual(len(calls), len(fixtures))
            for call, name in zip(calls, fixtures):
                mode = "--trace-fleet" if name == "child_resolution" else "--fleet"
                self.assertEqual(call.args[0], [sys.executable, "-E", f"tests/{name}.py", mode,
                                               str(self.root), "--report-sha256", pin])
                self.assertTrue(call.kwargs["check"])

    def test_replay_rejects_changed_report(self):
        path = self.directory / "report.json"
        path.write_text(json.dumps(self.report))
        with patch.dict(os.environ, IDF_PATH=str(self.idf)), patch.object(sys, "argv", ["cli", "--check", "--replay"]), \
                patch("qualification_cleanup.cleanup") as cleanup:
            def swap(cmd, **kwargs):
                if "tests/child_resolution.py" in cmd:
                    path.write_text(json.dumps(self.report, indent=2))
            fleet.subprocess.run.side_effect = swap
            with redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit) as error:
                fleet.main()
            self.assertEqual(error.exception.code, 2)
            self.assertIn("report changed during replay", stderr.getvalue())
            cleanup.assert_not_called()

    def test_full_cohort(self):
        self.replay()
        self.attachment.assert_not_called()
        self.replay(self.root / "status")
        self.attachment.assert_called_once_with(self.root, self.root / "status", self.identities)
        self.identities["mp10"] = self.identities["s3"]
        with self.assertRaises(ValueError):
            self.replay()

    def test_artifact_changes(self):
        self.replay()
        for name in (*fleet.INPUTS, *fleet.FLASH, "open_br_ping.elf"):
            path = self.root / "build-btmf-waveshare" / name
            data = path.read_bytes()
            path.write_bytes(data + b"x")
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.replay()
            path.write_bytes(data)
        (self.root / "dependencies.mp10.lock").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.replay()

    def test_silent_sdk_checks(self):
        self.replay()
        sdk = self.directory / "sdk-final.log"
        sdk.unlink()
        with self.assertRaises(ValueError):
            self.replay()
        sdk.touch()
        (self.directory / "host.log").write_text("")
        self.report["logs"]["host.log"] = sha256(b"").hexdigest()
        with self.assertRaises(ValueError):
            self.replay()

    def test_stale_build(self):
        with self.assertRaises(ValueError):
            fleet.fresh(self.root)
        path = self.root / "build-p4-btmf/project_description.json"
        doc = json.loads(path.read_text())
        doc["project_path"] = str(self.root)
        path.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError, "wrong project_path"):
            self.replay()

    def test_provenance(self):
        self.report["checkout"] = dict(self.initial["checkout"], dirty=True)
        with self.assertRaises(ValueError):
            self.replay()
        self.report.update(self.initial)
        path = self.directory / "host.log"
        path.write_text("different")
        with self.assertRaises(ValueError):
            self.replay()
        path.rename(self.directory / "elsewhere")
        path.symlink_to("elsewhere")
        with self.assertRaisesRegex(ValueError, "linked"):
            self.replay()


if __name__ == "__main__":
    unittest.main()
