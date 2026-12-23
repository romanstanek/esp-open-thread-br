"""Exercise Mac handoff host bindings without launching a route lookup or probe."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from handoff_trial import MacHost


HOPS = {label: f"fe80::{i}" for i, label in enumerate("swmp", 1)}
TARGET = "fd02::2"
HOP = "    gateway: FE80:0::3%en10\n  interface: en10\n"
MASK = "       mask: ffff:ffff:ffff:ffff::\n"
ROUTE = "destination: fd02::\n" + MASK + HOP + "      flags: <UP,GATEWAY,DONE>\n"
CACHED = "destination: FD02:0::2\n" + HOP + "      flags: <UP,GATEWAY,HOST,DONE,WASCLONED,IFSCOPE>\n"


class Host(unittest.TestCase):
    def setUp(self):
        self.host = MacHost("en10", HOPS)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.ping"
        lookup = patch("handoff_trial.subprocess.check_output")
        self.route = lookup.start()
        self.addCleanup(lookup.stop)
        launch = patch("handoff_trial.subprocess.Popen")
        self.launch = launch.start()
        self.addCleanup(launch.stop)
        self.proc = self.launch.return_value
        self.proc.__enter__.return_value = self.proc

    def test_configuration(self):
        for interface, hops in (
            ("en10x", HOPS), ("en10", {"m": HOPS["m"]}),
            ("en10", dict(HOPS, m=HOPS["s"])), ("en10", dict(HOPS, m=TARGET)),
            ("en10", dict(HOPS, m="fe80::3%en10")),
        ):
            with self.subTest(interface=interface, hops=hops), self.assertRaises(ValueError):
                MacHost(interface, hops)

    def test_route(self):
        self.route.return_value = ROUTE
        self.assertEqual(self.host.gateway(TARGET), "m")
        self.route.assert_called_once_with(["route", "-n", "get", "-inet6", TARGET],
                                           text=True, timeout=2, stderr=subprocess.PIPE)
        self.route.return_value = CACHED.replace("::3%", "::4%")
        self.assertEqual(self.host.gateway(TARGET), "p")
        for raw in ("", HOP, ROUTE.replace("%en10", ""), ROUTE.replace("%en10", "%en1"),
                    ROUTE.replace("en10", "en1"), ROUTE.replace("fd02::", "default"),
                    ROUTE.replace("fd02::", "fd03::"), ROUTE.replace(MASK, ""),
                    ROUTE.replace(MASK, "mask: ffff:ffff:ffff::\n"), ROUTE + MASK,
                    CACHED.replace("::2", "::1"), CACHED + MASK,
                    ROUTE.replace("UP,", ""), ROUTE.replace("GATEWAY,", ""),
                    ROUTE.replace("DONE", "REJECT"), CACHED.replace("DONE", "BLACKHOLE"),
                    ROUTE + "flags: <UP,GATEWAY>\n", CACHED + "destination: fd02::2\n",
                    ROUTE.replace("interface: en10", "interface: en1"), ROUTE.replace("::3", "::5"),
                    ROUTE + "gateway: fe80::2%en10\n", ROUTE + "gateway: fe80::2\n",
                    ROUTE + "interface: en10\n"):
            self.route.return_value = raw
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.host.gateway(TARGET)
        self.route.side_effect = subprocess.TimeoutExpired("route", 2)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.host.gateway(TARGET)

    def test_private_capture(self):
        self.proc.poll.return_value = self.proc.wait.return_value = 0
        with self.host.ping(TARGET, 3, 1232, self.path) as child:
            self.assertIs(child, self.proc)
            output = self.launch.call_args.kwargs["stdout"]
            self.launch.assert_called_once_with(
                ["ping6", "--apple-time", "-n", "-B", "en10", "-s", "1232", "-c", "3", TARGET],
                stdout=output, stderr=subprocess.STDOUT)
            output.write("preserve\n")
        self.assertTrue(output.closed)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.proc.wait.assert_called_once_with(timeout=18)
        self.proc.kill.assert_not_called()
        with self.assertRaises(FileExistsError), self.host.ping(TARGET, 3, 1232, self.path):
            self.fail("reused capture")
        self.launch.assert_called_once()
        self.assertEqual(self.path.read_text(), "preserve\n")

    def test_unsuccessful_exit(self):
        self.proc.poll.return_value = self.proc.wait.return_value = 2
        with self.assertRaises(ValueError), self.host.ping(TARGET, 3, 1232, self.path):
            pass
        self.proc.kill.assert_not_called()
        self.proc.__exit__.assert_called_once()

    def test_timeout(self):
        self.proc.poll.return_value = None
        self.proc.wait.side_effect = subprocess.TimeoutExpired("ping6", 18)
        with self.assertRaises(subprocess.TimeoutExpired), self.host.ping(TARGET, 3, 1232, self.path):
            pass
        self.proc.kill.assert_called_once_with()
        self.proc.__exit__.assert_called_once()
        self.assertTrue(self.launch.call_args.kwargs["stdout"].closed)

    def test_abort_during_polling(self):
        self.proc.poll.return_value = None
        with self.assertRaises(KeyboardInterrupt), self.host.ping(TARGET, 36, 8, self.path):
            raise KeyboardInterrupt
        self.proc.wait.assert_not_called()
        self.proc.kill.assert_called_once_with()
        self.proc.__exit__.assert_called_once()
        self.assertTrue(self.launch.call_args.kwargs["stdout"].closed)


if __name__ == "__main__":
    unittest.main()
