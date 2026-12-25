"""Isolated host tests for tools/verify.py board profile safeguards: python3 tests/verify_board.py"""
import contextlib
import hashlib
import io
import json
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import verify as verify_mod  # noqa: E402
from ota_layout import LAYOUTS, build as build_table  # noqa: E402

BASE_REQUIRED_FLAGS = {
    "ETH_USE_SPI_ETHERNET": "1", "ETHERNET_SPI_SUPPORT": "1",
    "ESP_CONSOLE_USB_SERIAL_JTAG": "1", "OPENTHREAD_FTD": "1", "OPENTHREAD_PLATFORM_NETIF": "1",
    "OPENTHREAD_RADIO_SPINEL_UART": "1", "OPENTHREAD_CLI": "1", "LWIP_IPV6_NUM_ADDRESSES": "12",
    "LWIP_IPV6_FORWARD": "1", "LWIP_HOOK_IP6_ROUTE_CUSTOM": "1", "LWIP_HOOK_IP6_INPUT_CUSTOM": "1",
    "LWIP_FORCE_ROUTER_FORWARDING": "1",
}
REQUIRED_FUNCS = (
    "lab_spinel_metrics", "lab_restart_queries", "otBorderRouterRemoveOnMeshPrefix", "otBorderRouterRemoveRoute",
    "otBorderRouterAddRoute", "otBorderRouterAddOnMeshPrefix", "otBorderRouterRegister",
    "lwip_hook_ip6_route", "lwip_hook_ip6_input", "echo_route", "otIp6Send",
    "otBorderRoutingInit", "otBorderRoutingSetEnabled", "mld6_joingroup_netif", "mld6_leavegroup_netif",
    "otBorderRoutingGetFavoredOmrPrefix", "otBorderRoutingGetFavoredOnLinkPrefix",
    "otPlatInfraIfSendIcmp6Nd", "otPlatInfraIfRecvIcmp6Nd", "otPlatInfraIfStateChanged", "otPlatInfraIfHasAddress",
)
OTA_HOOKS = (
    "trial_begin", "trial_finish", "trial_checkpoint", "otPlatRadioGetTransmitPower", "esp_timer_start_once_at",
    "esp_ota_mark_app_valid_cancel_rollback",
    "esp_ota_mark_app_invalid_rollback_and_reboot",
)
CXX_SYMBOLS = (
    "ot::AddressResolver::RestartAddressQueries()",
    "ot::BorderRouter::RoutingManager::SendRouterAdvertisement(ot::BorderRouter::RoutingManager::RouterAdvTxMode)",
)
GPIO_COUNT = {'"esp32c3"': "22", '"esp32s3"': "49"}
UART_HP_NUM = {'"esp32c3"': "2", '"esp32s3"': "3"}
MDNS_SOURCE = b'// synthetic split mDNS source\n'
MDNS_SHA256 = hashlib.sha256(MDNS_SOURCE).hexdigest()
SPLIT_SOURCE = """#include "net/dnssd_server.hpp"
#include <openthread/mdns.h>
RegisterLogModule("DnssdServer");
#include "split_browse.h"
    #include "split_begin.h"
    switch (response.ResolveBySrp())
    VerifyOrExit(!mMessage.IsNull());
    #include "split_send.h"
        #include "split_direct.h"
        mDiscoveryProxy.Resolve(*query, info);
    const bool nativeAction = aInfo.mAction != kNoAction;
    mDiscoveryProxy.CancelAction(aQuery, aInfo);
    if (mQueryUnsubscribe.IsSet() && !nativeAction && !SplitOwns(aQuery))
        if (canAnswer && info.mAction == kNoAction && !SplitOwns(query))
    #include "split_finish.h"
    response.SetResponseCode(aResponseCode);
"""


def parse_profile(text):
    flags = {}
    for line in text.splitlines():
        if not line.startswith("CONFIG_"):
            continue
        name, value = line[7:].split("=", 1)
        if name in ("ESPTOOLPY_FLASHSIZE_8MB", "ESPTOOLPY_FLASHSIZE_16MB") and value == "y":
            flags["ESPTOOLPY_FLASHSIZE"] = '"' + name.split("_")[-1] + '"'
        else:
            if value != "n":
                flags[name] = "1" if value == "y" else value
    return flags


def replace_line(text, key, replacement):
    prefix = f"CONFIG_{key}="
    out = []
    for line in text.splitlines():
        if line.startswith(prefix):
            if replacement is not None:
                out.append(replacement)
        else:
            out.append(line)
    return "\n".join(out) + "\n"


def format_header(flags):
    return "".join(f"#define CONFIG_{k} {v}\n" for k, v in flags.items())


def make_app_image(elf_bytes, *, chip=9, flash="8MB", mode=2, speed=15, magic=0xe9,
                   hash_appended=1, seg_len=256, desc_magic=0xabcd5432, elf_digest=None):
    header = bytearray(24)
    header[0] = magic
    header[2] = mode
    header[3] = (0x40 if flash == "16MB" else 0x30) | speed
    header[12:14] = chip.to_bytes(2, "little")
    header[23] = hash_appended
    seg_header = (0).to_bytes(4, "little") + seg_len.to_bytes(4, "little")
    desc = bytearray(256)
    desc[0:4] = desc_magic.to_bytes(4, "little")
    desc[144:176] = hashlib.sha256(elf_bytes).digest() if elf_digest is None else elf_digest
    body = bytes(header) + seg_header + bytes(desc)
    return body + hashlib.sha256(body).digest()


def make_boot_image(**kwargs):
    return make_app_image(b"boot", desc_magic=0x50, **kwargs)


BTMF = ("lab_group_control", "group_forward", "lab_group_enqueue", "lab_group_drain",
        "lab_group_preflight", "lab_btmf_standby", "lab_btmf_role_changed",
        "lab_group_token", "lab_btmf_primary", "listener_snapshot_prepare", "mcast_decide",
        "lab_btmf_start", "lab_btmf_stop", "lab_btmf_status", "lab_btmf_poll",
        "otPlatUdpSocket", "otPlatUdpClose", "otPlatUdpBind", "otPlatUdpBindToNetif", "otPlatUdpSend",
        "otPlatUdpJoinMulticastGroup", "otPlatUdpLeaveMulticastGroup")


class VerifyBoardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tool_dir = tempfile.TemporaryDirectory()
        cls.fake_nm = Path(cls._tool_dir.name) / "fake-nm"
        cls.fake_nm.write_text(
            '#!/bin/sh\n[ "$#" = 1 ] && exec cat "$1"\n[ "$1" = "--defined-only" ] && [ "$2" = "--demangle" ] || exit 2\nexec cat "$3"\n'
        )
        cls.fake_nm.chmod(stat.S_IRWXU)
        cls.c3_profile = (ROOT / "boards/c3.defaults").read_text()
        cls.s3_profile = (ROOT / "boards/s3.defaults").read_text()

    @classmethod
    def tearDownClass(cls):
        cls._tool_dir.cleanup()

    def build_fixture(
        self, tmp, *, board="s3", profile_text=None, ota=False, lab_ota=None,
        cache_overrides=None, drop_cache=(), flag_overrides=None, drop_flags=(),
        boot_flag_overrides=None, map_text="", ninja_text="", compile_commands=None,
        drop_symbols=(), extra_symbols=(), ota_data=None, table_blob=None, app_bytes=None,
    ):
        base = Path(tmp).resolve()
        profile_root = None
        if profile_text is not None:
            profile_root = base / "repo"
            (profile_root / "boards").mkdir(parents=True)
            (profile_root / "boards" / f"{board}.defaults").write_text(profile_text)
            raw_profile = profile_text
        else:
            raw_profile = (ROOT / "boards" / f"{board}.defaults").read_text()

        profile_flags = parse_profile(raw_profile)
        target = profile_flags.get("IDF_TARGET", '"esp32s3"')
        flash_size = profile_flags.get("ESPTOOLPY_FLASHSIZE", '"8MB"').strip('"')
        layout = "ota" if ota else "factory"
        csv = '"partitions-ota.csv"' if ota else '"partitions.csv"'

        part = {
            "PARTITION_TABLE_FILENAME": csv, "PARTITION_TABLE_CUSTOM_FILENAME": csv,
            "PARTITION_TABLE_OFFSET": "0x8000", "PARTITION_TABLE_MD5": "1", "PARTITION_TABLE_CUSTOM": "1",
        }
        if ota:
            part.update(BOOTLOADER_WDT_ENABLE="1", BOOTLOADER_WDT_TIME_MS="9000",
                        BOOTLOADER_APP_ROLLBACK="1", BOOTLOADER_APP_ROLLBACK_CONFIRM_BY_APP="1")

        chip = 5 if target == '"esp32c3"' else 9
        part.update(IDF_TARGET=target, IDF_FIRMWARE_CHIP_ID=hex(chip), ESPTOOLPY_FLASHSIZE=f'"{flash_size}"')
        flags = {**BASE_REQUIRED_FLAGS, "IDF_TARGET": target, **profile_flags,
                 "SOC_GPIO_PIN_COUNT": GPIO_COUNT.get(target, "49"),
                 "SOC_UART_HP_NUM": UART_HP_NUM.get(target, "3"), **part}
        if ota:
            flags.update(ESP_INT_WDT="1", ESP_INT_WDT_TIMEOUT_MS="300", ESP_TASK_WDT_TIMEOUT_S="5",
                         ESP_SYSTEM_PANIC_REBOOT_DELAY_SECONDS="0", ESP_TASK_WDT_EN="1", ESP_TASK_WDT_INIT="1", ESP_TASK_WDT_PANIC="1",
                         ESP_TASK_WDT_CHECK_IDLE_TASK_CPU0="1", ESP_SYSTEM_PANIC_PRINT_REBOOT="1")
            if target == '"esp32s3"':
                flags["FREERTOS_NUMBER_OF_CORES"] = "2"
                flags["ESP_INT_WDT_CHECK_CPU1"] = "1"
                flags["ESP_TASK_WDT_CHECK_IDLE_TASK_CPU1"] = "1"
            else:
                flags.update(FREERTOS_NUMBER_OF_CORES="1", FREERTOS_UNICORE="1")
        driver = "ch390" if board == "mp10" else "w5500"
        flags["ETHERNET_SPI_USE_" + driver.upper()] = "1"
        flags["ETHERNET_SPI_DEV1_NONE"] = "1"
        if board != "mp10":
            flags["OPENTHREAD_RX_ON_WHEN_IDLE"] = "1"
        if flag_overrides:
            flags.update(flag_overrides)
        for key in drop_flags:
            flags.pop(key, None)

        boot_flags = {**part, **(boot_flag_overrides or {})}

        build = base / "build"
        for sub in ("config", "bootloader/config", "partition_table"):
            (build / sub).mkdir(parents=True)

        cache = {"CMAKE_NM": str(self.fake_nm), "LAB_BOARD": board}
        if lab_ota is not None:
            cache["LAB_OTA"] = lab_ota
        elif ota:
            cache["LAB_OTA"] = "ON"
        if cache_overrides:
            cache.update(cache_overrides)
        for key in drop_cache:
            cache.pop(key, None)
        (build / "CMakeCache.txt").write_text("".join(f"{k}:STRING={v}\n" for k, v in cache.items()))
        (build / "config/sdkconfig.h").write_text(format_header(flags))
        (build / "bootloader/config/sdkconfig.h").write_text(format_header(boot_flags))
        (build / "open_br_ping.map").write_text(map_text)
        (build / "build.ninja").write_text(ninja_text)
        adapter = build / ("mp10_radio_spinel.cpp" if board == "mp10" else "esp_openthread_radio_spinel.cpp")
        adapter.touch()
        if compile_commands is None:
            rows = [{"file": str(adapter)}]
            if cache.get("LAB_SRP_MDNS") == "ON":
                mdns = build / "split_mdns.cpp"
                mdns.write_bytes(MDNS_SOURCE)
                rows.append({"file": str(mdns)})
                generated = build / "split_dnssd.cpp"
                generated.write_text(SPLIT_SOURCE)
                rows.append({"file": str(generated)})
            compile_commands = json.dumps(rows)
        (build / "compile_commands.json").write_text(compile_commands)

        symbols = [*REQUIRED_FUNCS, *CXX_SYMBOLS, *(OTA_HOOKS if ota else ())]
        symbols.extend(["lab_uart_reset_failed", "lab_uart_incompatible", "lab_uart_startup_exit", "otExitSetHandler",
                        "esp_openthread_set_compatibility_error_callback",
                        "esp_openthread_set_coprocessor_reset_failure_callback"])
        if ota:
            symbols.extend(["trial_uart_restart_allowed", "trial_uart_fault"])
        symbols.extend(["esp_eth_mac_new_" + driver, "esp_eth_phy_new_" + driver])
        symbols = [s for s in symbols if s not in set(drop_symbols)] + list(extra_symbols)
        elf_bytes = "".join(f"{0x42000000 + i * 4:08x} T {sym}\n" for i, sym in enumerate(symbols)).encode()
        (build / "open_br_ping.elf").write_bytes(elf_bytes)
        (build / "bootloader/bootloader.bin").write_bytes(make_boot_image(chip=chip, flash=flash_size))
        (build / "open_br_ping.bin").write_bytes(make_app_image(elf_bytes, chip=chip, flash=flash_size) if app_bytes is None else app_bytes)
        (build / "partition_table/partition-table.bin").write_bytes(
            build_table(LAYOUTS[layout]) if table_blob is None else table_blob
        )
        files = {
            "0x0": "bootloader/bootloader.bin",
            "0x8000": "partition_table/partition-table.bin",
            "0x20000": "open_br_ping.bin",
        }
        if ota:
            (build / "ota_data_initial.bin").write_bytes(b"\xff" * 0x2000 if ota_data is None else ota_data)
            files["0xf000"] = "ota_data_initial.bin"
            obj = build / "esp-idf/app_update/esp_ota_ops.c.obj"
            obj.parent.mkdir(parents=True)
            obj.write_text("00000000 T esp_ota_mark_app_invalid_rollback_and_reboot\n U esp_restart\n")
        options = ["--flash-mode", "dio", "--flash-freq", "80m", "--flash-size", flash_size]
        (build / "flasher_args.json").write_text(json.dumps({
            "flash_files": files, "write_flash_args": options, "extra_esptool_args": {"chip": target.strip('"')}
        }))
        ordered = sorted(files.items(), key=lambda kv: int(kv[0], 16))
        (build / "flash_args").write_text(" ".join(options) + "\n" + "".join(f"{k} {v}\n" for k, v in ordered))
        return build, profile_root

    def _run(self, build, profile_root=None, *, require_follow=False):
        buf = io.StringIO()
        cm = (patch.object(verify_mod, "__file__", str(profile_root / "tools/verify.py"))
              if profile_root is not None else contextlib.nullcontext())
        with cm, contextlib.redirect_stdout(buf):
            verify_mod.verify(build, require_follow=require_follow)
        return buf.getvalue()

    def assert_pass(self, **kwargs):
        with tempfile.TemporaryDirectory() as tmp:
            build, root = self.build_fixture(tmp, **kwargs)
            return self._run(build, root)

    def assert_fail(self, pattern, **kwargs):
        with tempfile.TemporaryDirectory() as tmp:
            build, root = self.build_fixture(tmp, **kwargs)
            with self.assertRaisesRegex(SystemExit, pattern):
                self._run(build, root)

    def test_real_board_profiles_pass_factory_and_ota(self):
        for board, target in (("c3", '"esp32c3"'), ("s3", '"esp32s3"'), ("waveshare", '"esp32s3"'), ("mp10", '"esp32s3"')):
            for ota in (False, True):
                with self.subTest(board=board, ota=ota), tempfile.TemporaryDirectory() as tmp:
                    build, _ = self.build_fixture(tmp, board=board, ota=ota)
                    out = self._run(build)
                    elf_sha = hashlib.sha256((build / "open_br_ping.elf").read_bytes()).hexdigest()
                    self.assertIn(f"board={board} app_elf_sha256={elf_sha}", out)
                    driver = "CH390" if board == "mp10" else "W5500"
                    self.assertIn(f"PASS  {target} + UART Spinel + {driver}", out)
                    self.assertIn(f"PASS  {'ota' if ota else 'factory'} layout", out)
                    bins = ["bootloader/bootloader.bin", "partition_table/partition-table.bin", "open_br_ping.bin"]
                    if ota:
                        bins.insert(2, "ota_data_initial.bin")
                    for rel in bins:
                        data = (build / rel).read_bytes()
                        self.assertIn(f"{hashlib.sha256(data).hexdigest()} {len(data)} {rel}", out)

    def test_cli_entrypoint_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            build, _ = self.build_fixture(tmp, board="s3")
            proc = subprocess.run([sys.executable, str(ROOT / "tools/verify.py"), str(build)],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn('PASS  "esp32s3"', proc.stdout)

    def test_offline_status_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            build, _ = self.build_fixture(tmp)
            digest = hashlib.sha256((build / "open_br_ping.elf").read_bytes()).hexdigest()
            identity = f"app_elf_sha256={digest}\r\n"
            host = "host=esp32s3 uart=1 rx=17 tx=18 baud=460800 role=router channel=20 rcp=lab radio\r\n"
            log = Path(tmp) / "status.log"
            log.write_text((identity + "unrelated private line\n" + host) * 2)
            result = subprocess.run([sys.executable, str(ROOT / "tools/verify.py"), str(build),
                                     "--status-log", str(log)], capture_output=True, text=True, check=True)
            self.assertIn("2 lab status record(s)", result.stdout)
            self.assertNotIn("private", result.stdout + result.stderr)
            for extra in [identity, host, identity + host.replace("17", "10"),
                          "open-br> " + identity + "open-br> " + host,
                          identity + host.strip() + " " + host,
                          identity + host.strip() + " " + identity,
                          identity + host.replace("esp32s3", "esp32c3"),
                          identity.replace(digest, "0" * 64) + host]:
                log.write_text(identity + host + extra)
                with self.assertRaises(SystemExit):
                    verify_mod.verify_status(log, verify_mod.read_flags(build), digest)
            log.write_text("no records")
            with self.assertRaises(SystemExit):
                verify_mod.verify_status(log, verify_mod.read_flags(build), digest)

    def test_p4_revision_and_flash_config(self):
        p4 = dict(IDF_TARGET='"esp32p4"', ESP32P4_SELECTS_REV_LESS_V3="1", ESP32P4_REV_MIN_0="1",
                  ESP32P4_REV_MIN_FULL="0", ESP_REV_MIN_FULL="0", ESP32P4_REV_MAX_FULL="199",
                  ESP_REV_MAX_FULL="199", BOOTLOADER_OFFSET_IN_FLASH="0x2000",
                  ESP_ROM_BOOTLOADER_OFFSET_FLASH="0x2000", ESPTOOLPY_FLASHMODE='"dio"',
                  ESPTOOLPY_FLASHFREQ='"40m"')
        with tempfile.TemporaryDirectory() as tmp:
            build, _ = self.build_fixture(tmp, flag_overrides=p4, boot_flag_overrides=p4)
            app = verify_mod.read_flags(build)
            boot = verify_mod.read_flags(build / "bootloader")
            verify_mod.verify_settings("factory", app, boot, set())
            for config in (app, boot):
                for key in p4.keys() - {"IDF_TARGET"}:
                    with self.subTest(component="app" if config is app else "boot", key=key):
                        with patch.dict(config, {key: "300"}), self.assertRaisesRegex(SystemExit, key):
                            verify_mod.verify_settings("factory", app, boot, set())

        with tempfile.TemporaryDirectory() as tmp:
            build, _ = self.build_fixture(tmp, ota=True, flag_overrides=p4, boot_flag_overrides=p4)
            app = verify_mod.read_flags(build)
            boot = verify_mod.read_flags(build / "bootloader")
            usb = {"usb_rcp_get_link_state", "transport_ready", "trial_radio_ready"}
            names = set(OTA_HOOKS) | usb
            verify_mod.verify_settings("ota", app, boot, names)
            for hook in usb:
                with self.subTest(hook=hook), self.assertRaisesRegex(SystemExit, hook):
                    verify_mod.verify_settings("ota", app, boot, names - {hook})

    def test_p4_image_revision_and_flash_mode(self):
        flags = dict(IDF_TARGET='"esp32p4"', IDF_FIRMWARE_CHIP_ID="0x12", ESPTOOLPY_FLASHSIZE='"16MB"')

        def image(low=0, high=199, mode=2, size_speed=0x40):
            body = bytearray(make_app_image(b"elf", chip=18, flash="16MB")[:-32])
            body[2:4] = bytes((mode, size_speed))
            body[15:19] = low.to_bytes(2, "little") + high.to_bytes(2, "little")
            return body + hashlib.sha256(body).digest()

        self.assertTrue(verify_mod.matches_board(image(), flags))
        for bad in (image(300, 399), image(low=1), image(high=399), image(mode=0), image(size_speed=0x4f)):
            with self.subTest(header=bad[:24]):
                self.assertFalse(verify_mod.matches_board(bad, flags))

    def test_p4_usb_recovery_isolated(self):
        hook = {"lab_usb_on_failure", "lab_usb_reset_failed", "usb_watch", "lab_usb_available",
                "lab_usb_incompatible", "lab_usb_receive", "lab_usb_startup_exit",
                "usb_update", "usb_process", "lab_usb_tx", "lab_usb_rx", "lab_usb_notice_begin", "lab_usb_notice_seen",
                "otPlatRadioGetTransmitPower", "esp_openthread_platform_workflow_register",
                "otExitSetHandler", "usb_rcp_supervise", "usb_rcp_recover", "esp_openthread_register_rcp_failure_handler",
                "esp_openthread_set_compatibility_error_callback",
                "esp_openthread_set_coprocessor_reset_failure_callback"}
        enabled = {"LAB_BOARD": "p4", "LAB_USB_RECOVERY": "ON"}
        verify_mod.verify_usb_recovery({"LAB_BOARD": "p4"}, set())
        with contextlib.redirect_stdout(io.StringIO()):
            verify_mod.verify_usb_recovery(enabled, hook)
        for missing in hook:
            with self.subTest(missing=missing), self.assertRaisesRegex(SystemExit, "Missing USB recovery"):
                verify_mod.verify_usb_recovery(enabled, hook - {missing})
        for mode in (None, "OFF"):
            cache = {"LAB_BOARD": "p4"}
            if mode is not None:
                cache["LAB_USB_RECOVERY"] = mode
            with self.assertRaisesRegex(SystemExit, "Unexpected USB recovery"):
                verify_mod.verify_usb_recovery(cache, hook)
        with self.assertRaisesRegex(SystemExit, "Missing USB recovery"):
            verify_mod.verify_usb_recovery(enabled, {"usb_rcp_recover"})
        for option in ("LAB_OTA", "LAB_FAST_NUD", "LAB_SRP", "LAB_SRP_MDNS", "LAB_BBR", "LAB_BTMF"):
            with self.subTest(option=option), self.assertRaisesRegex(SystemExit, "isolated P4"):
                verify_mod.verify_usb_recovery({**enabled, option: "ON"}, hook)
        self.assert_fail("Unexpected USB recovery", extra_symbols=hook)
        self.assert_fail("isolated P4", cache_overrides={"LAB_USB_RECOVERY": "ON"}, extra_symbols=hook)
        self.assert_fail("Invalid LAB_USB_RECOVERY", cache_overrides={"LAB_USB_RECOVERY": "maybe"})

        combined = {**enabled, "LAB_OTA_RECOVERY": "ON", "LAB_OTA": "ON"}
        trial = {"trial_usb_restart_allowed", "lab_usb_trial_ready"}
        with contextlib.redirect_stdout(io.StringIO()):
            verify_mod.verify_usb_recovery(combined, hook | trial)
            verify_mod.verify_usb_recovery({**enabled, "LAB_OTA_RECOVERY": "OFF"}, hook)
        for missing in hook | trial:
            with self.subTest(combined_missing=missing), self.assertRaisesRegex(SystemExit, "Missing USB recovery"):
                verify_mod.verify_usb_recovery(combined, (hook | trial) - {missing})
        for option in ("LAB_OTA", "LAB_USB_RECOVERY"):
            with self.subTest(disabled=option), self.assertRaisesRegex(SystemExit, "requires both"):
                verify_mod.verify_usb_recovery({**combined, option: "OFF"}, hook | trial)
        for option in ("LAB_FAST_NUD", "LAB_SRP", "LAB_SRP_MDNS", "LAB_BBR", "LAB_BTMF"):
            with self.subTest(conflict=option), self.assertRaisesRegex(SystemExit, "isolated P4"):
                verify_mod.verify_usb_recovery({**combined, option: "ON"}, hook | trial)
        with self.assertRaisesRegex(SystemExit, "isolated P4"):
            verify_mod.verify_usb_recovery({**combined, "LAB_BOARD": "s3"}, hook | trial)
        for mode in ("1", "YES", "maybe"):
            with self.subTest(combined=mode), self.assertRaisesRegex(SystemExit, "Invalid LAB_OTA_RECOVERY"):
                verify_mod.verify_usb_recovery({**combined, "LAB_OTA_RECOVERY": mode}, hook | trial)
        for symbol in trial:
            for profile in (enabled, {"LAB_BOARD": "p4", "LAB_OTA": "ON"}, {"LAB_BOARD": "p4"}):
                with self.subTest(leaked=symbol, profile=profile), self.assertRaisesRegex(SystemExit, "Unexpected OTA USB"):
                    verify_mod.verify_usb_recovery(profile, {symbol})
            self.assert_fail("Unexpected OTA USB", ota=True, extra_symbols=(symbol,))

    def test_p4_status_requires_matching_usb_transport(self):
        flags = dict(IDF_TARGET='"esp32p4"', P4_ZBT2_USB_VID="0x303a",
                     P4_ZBT2_USB_PID="0x831a", P4_ZBT2_BAUDRATE="460800")
        digest = "b" * 64
        record = (f"app_elf_sha256={digest}\n"
                  "host=esp32p4 usb_cdc=303a:831a baud=460800 role=router channel=20 rcp=lab radio\n")
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "status.log"
            log.write_text(record)
            self.assertEqual(verify_mod.verify_status(log, flags, digest), 1)
            for old, new in [(digest, "c" * 64), ("esp32p4", "esp32s3"), ("303a", "303b"),
                             ("831a", "831b"), ("460800", "115200"),
                             ("lab radio", "lab radio host=other"),
                             ("usb_cdc=303a:831a", "uart=1 rx=17 tx=18")]:
                log.write_text(record.replace(old, new))
                with self.assertRaises(SystemExit):
                    verify_mod.verify_status(log, flags, digest)

    def test_missing_and_invalid_lab_board_rejected(self):
        self.assert_fail("Missing or unknown LAB_BOARD", drop_cache=("LAB_BOARD",))
        for bad in ("", "S3", "../s3", "boards/s3", "s3.defaults", "bad board"):
            with self.subTest(board=bad):
                self.assert_fail("Missing or unknown LAB_BOARD", cache_overrides={"LAB_BOARD": bad})

    def test_unsupported_or_missing_target_rejected(self):
        for target in ('"esp32c6"', '"esp32"', None):
            with self.subTest(target=target):
                kw = {"drop_flags": ("IDF_TARGET",)} if target is None else {"flag_overrides": {"IDF_TARGET": target}}
                self.assert_fail("Define USB Serial/JTAG pins", **kw)

    def test_board_target_and_flash_size_mismatches_rejected(self):
        self.assert_fail('Unexpected IDF_TARGET = "esp32s3"', board="c3",
                         flag_overrides={"IDF_TARGET": '"esp32s3"', "SOC_GPIO_PIN_COUNT": "49"})
        for board in ("s3", "waveshare"):
            with self.subTest(board=board):
                self.assert_fail('Unexpected IDF_TARGET = "esp32c3"', board=board,
                                 flag_overrides={"IDF_TARGET": '"esp32c3"', "SOC_GPIO_PIN_COUNT": "22"})
        self.assert_fail('Unexpected ESPTOOLPY_FLASHSIZE = "16MB"',
                         flag_overrides={"ESPTOOLPY_FLASHSIZE": '"16MB"'})

    def test_uart_port_must_exist_on_target(self):
        self.assert_pass(profile_text=replace_line(self.s3_profile, "LAB_RCP_UART", "CONFIG_LAB_RCP_UART=2"))
        self.assert_pass(board="c3", profile_text=replace_line(self.c3_profile, "LAB_RCP_UART", "CONFIG_LAB_RCP_UART=0"))
        for board, base, uart in (("s3", self.s3_profile, "3"), ("c3", self.c3_profile, "2"),
                                  ("s3", self.s3_profile, "-1"), ("s3", self.s3_profile, "01"),
                                  ("s3", self.s3_profile, "uart1")):
            with self.subTest(board=board, uart=uart):
                text = replace_line(base, "LAB_RCP_UART", f"CONFIG_LAB_RCP_UART={uart}")
                self.assert_fail(f"Invalid UART {uart}", board=board, profile_text=text)
        self.assert_fail("SOC_UART_HP_NUM", drop_flags=("SOC_UART_HP_NUM",))

    def test_uart_rate_matches_kconfig_range(self):
        for baud in ("9600", "5000000", "9599", "5000001", "0460800", "460.8k"):
            with self.subTest(baud=baud):
                text = replace_line(self.s3_profile, "LAB_RCP_BAUD", f"CONFIG_LAB_RCP_BAUD={baud}")
                if baud in ("9600", "5000000"):
                    self.assert_pass(profile_text=text)
                else:
                    self.assert_fail("Invalid RCP baud rate", profile_text=text)

    def test_usb_serial_jtag_pin_conflicts(self):
        for board, base, key, pin in (("c3", self.c3_profile, "ETHERNET_SPI_SCLK_GPIO", 18),
                                      ("c3", self.c3_profile, "LAB_RCP_TX", 19),
                                      ("s3", self.s3_profile, "ETHERNET_SPI_SCLK_GPIO", 19),
                                      ("s3", self.s3_profile, "LAB_RCP_RX", 20)):
            with self.subTest(board=board, key=key, pin=pin):
                text = replace_line(base, key, f"CONFIG_{key}={pin}")
                self.assert_fail(f"GPIO {pin} shared by USB Serial/JTAG and {key}", board=board, profile_text=text)
        # Pin 20 (S3 USB pin) is free on C3.
        self.assert_pass(board="c3", profile_text=replace_line(self.c3_profile, "LAB_RCP_TX", "CONFIG_LAB_RCP_TX=20"))

    def test_board_gpio_collisions_rejected(self):
        for key, pin, other in (("LAB_RCP_TX", 17, "LAB_RCP_RX"),
                                ("ETHERNET_SPI_MOSI_GPIO", 21, "ETHERNET_SPI_SCLK_GPIO"),
                                ("LAB_RCP_RX", 41, "ETHERNET_SPI_CS0_GPIO"),
                                ("ETHERNET_SPI_PHY_RST0_GPIO", 39, "ETHERNET_SPI_INT0_GPIO")):
            with self.subTest(key=key, pin=pin):
                text = replace_line(self.s3_profile, key, f"CONFIG_{key}={pin}")
                self.assert_fail(f"GPIO {pin} shared by {other} and {key}", profile_text=text)

    def test_gpio_bounds_and_optional_minus_one_pins(self):
        # Both optional pins may be -1 simultaneously without colliding, and must match sdkconfig.h.
        both_disabled = replace_line(
            replace_line(self.s3_profile, "ETHERNET_SPI_INT0_GPIO", "CONFIG_ETHERNET_SPI_INT0_GPIO=-1"),
            "ETHERNET_SPI_PHY_RST0_GPIO", "CONFIG_ETHERNET_SPI_PHY_RST0_GPIO=-1",
        )
        self.assert_pass(profile_text=both_disabled)
        self.assert_fail(r"Unexpected ETHERNET_SPI_INT0_GPIO = 39 \(expected -1\)",
                         profile_text=both_disabled, flag_overrides={"ETHERNET_SPI_INT0_GPIO": "39"})

        for board, base, max_pin in (("c3", self.c3_profile, 21), ("s3", self.s3_profile, 48)):
            with self.subTest(board=board, max_pin=max_pin):
                text = replace_line(base, "ETHERNET_SPI_PHY_RST0_GPIO", f"CONFIG_ETHERNET_SPI_PHY_RST0_GPIO={max_pin}")
                self.assert_pass(board=board, profile_text=text)

        invalid = [("s3", self.s3_profile, k, -1) for k in (
            "ETHERNET_SPI_SCLK_GPIO", "ETHERNET_SPI_MOSI_GPIO", "ETHERNET_SPI_MISO_GPIO",
            "ETHERNET_SPI_CS0_GPIO", "LAB_RCP_RX", "LAB_RCP_TX")] + [
            ("s3", self.s3_profile, "ETHERNET_SPI_INT0_GPIO", -2),
            ("s3", self.s3_profile, "ETHERNET_SPI_PHY_RST0_GPIO", -2),
            ("s3", self.s3_profile, "ETHERNET_SPI_SCLK_GPIO", 49),
            ("c3", self.c3_profile, "ETHERNET_SPI_SCLK_GPIO", 22),
        ]
        for board, base, key, pin in invalid:
            with self.subTest(board=board, key=key, pin=pin):
                text = replace_line(base, key, f"CONFIG_{key}={pin}")
                self.assert_fail(f"Invalid GPIO {pin} for {key}", board=board, profile_text=text)

    def test_missing_profile_settings_rejected(self):
        for line in self.s3_profile.splitlines():
            key = line[7:].split("=", 1)[0]
            missing = "ESPTOOLPY_FLASHSIZE" if key == "ESPTOOLPY_FLASHSIZE_8MB" else key
            with self.subTest(omitted=key):
                self.assert_fail(f"Missing settings .*'{missing}'", profile_text=replace_line(self.s3_profile, key, None))

    def test_unknown_repeated_and_flash_size_profile_settings(self):
        self.assert_pass(profile_text="# synthetic board\n\n" + self.s3_profile + "\n# end\n")
        bad = [
            ("unknown", self.s3_profile + "CONFIG_UNKNOWN_BOARD_FLAG=1\n", "UNKNOWN_BOARD_FLAG"),
            ("overlaps_required", self.s3_profile + "CONFIG_OPENTHREAD_FTD=1\n", "OPENTHREAD_FTD"),
            ("duplicate", self.s3_profile + "CONFIG_LAB_RCP_BAUD=460800\n", "LAB_RCP_BAUD"),
            ("dual_flash", self.s3_profile + "CONFIG_ESPTOOLPY_FLASHSIZE_16MB=y\n", "ESPTOOLPY_FLASHSIZE"),
            ("4mb", replace_line(self.s3_profile, "ESPTOOLPY_FLASHSIZE_8MB", "CONFIG_ESPTOOLPY_FLASHSIZE_4MB=y"),
             "ESPTOOLPY_FLASHSIZE_4MB"),
            ("8mb_n", replace_line(self.s3_profile, "ESPTOOLPY_FLASHSIZE_8MB", "CONFIG_ESPTOOLPY_FLASHSIZE_8MB=n"),
             "ESPTOOLPY_FLASHSIZE_8MB"),
        ]
        for label, text, setting in bad:
            with self.subTest(case=label):
                self.assert_fail(f"Unknown or repeated setting {setting}", profile_text=text)

    def test_mp10_receive_guard_is_mandatory_and_unique(self):
        profile = (ROOT / "boards/mp10.defaults").read_text()
        line = "CONFIG_OPENTHREAD_RX_ON_WHEN_IDLE=n"
        self.assert_fail("Missing settings", board="mp10", profile_text=profile.replace(line, ""))
        self.assert_fail("Unknown or repeated", board="mp10", profile_text=profile + line + "\n")

    def test_mp10_adapter_source_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            build, _ = self.build_fixture(tmp, board="mp10")
            adapter = {"directory": str(build), "file": "mp10_radio_spinel.cpp"}
            def check(directory, database):
                verify_mod.verify_spinel_adapter(directory, database, "mp10")

            check(build, json.dumps([adapter]))
            alias = build.parent / "alias"
            alias.symlink_to(build, target_is_directory=True)
            check(alias, json.dumps([dict(adapter, directory=str(alias))]))
            check(build, json.dumps([dict(adapter, file="config/../mp10_radio_spinel.cpp")]))
            src = build / adapter["file"]
            src.unlink()
            with self.assertRaises(SystemExit):
                check(build, json.dumps([adapter]))
            src.symlink_to(build / "sdkconfig")
            with self.assertRaises(SystemExit):
                check(build, json.dumps([adapter]))
            src.unlink()
            src.touch()
            for rows in ([], [adapter, adapter], [adapter, {"file": "esp_openthread_radio_spinel.cpp"}],
                         [{"file": "other.cpp", "command": "cc -DNAME=mp10_radio_spinel.cpp"}],
                         [dict(adapter, directory=str(build.parent))], [dict(adapter, directory=".")],
                         [None], [{"file": 1}], {}):
                with self.subTest(rows=rows), self.assertRaises(SystemExit):
                    check(build, json.dumps(rows))
            with self.assertRaises(SystemExit):
                check(build, "mp10_radio_spinel.cpp")

    def test_standard_spinel_adapter_is_build_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            build, _ = self.build_fixture(tmp)
            name = "esp_openthread_radio_spinel.cpp"
            row = {"file": str(build / name)}
            sdk = {"file": "/sdk/" + name}
            for board in ("c3", "s3", "waveshare", "p4"):
                verify_mod.verify_spinel_adapter(build, json.dumps([row]), board)
                for rows in ([sdk], [row, sdk], [row, row], []):
                    with self.subTest(board=board, rows=rows), self.assertRaises(SystemExit):
                        verify_mod.verify_spinel_adapter(build, json.dumps(rows), board)

    def test_uart_board_isolation(self):
        for board in ("mp10", "s3", "waveshare", "c3"):
            own, other = ("ch390", "w5500") if board == "mp10" else ("w5500", "ch390")
            with self.subTest(board=board):
                self.assert_fail("Conflicting Spinel transport", board=board,
                                 flag_overrides={"OPENTHREAD_RADIO_SPINEL_CUSTOM": "1"})
                for key in ("ETH_USE_SPI_ETHERNET", "ETHERNET_SPI_SUPPORT"):
                    self.assert_fail(f"Unexpected {key} = 0", board=board, flag_overrides={key: "0"})
                for prefix in ("ETHERNET_SPI_DEV0_", "ETHERNET_SPI_DEV1_", "ETHERNET_SPI_USE_"):
                    self.assert_fail("Conflicting Ethernet driver", board=board,
                                     flag_overrides={prefix + other.upper(): "1"})
                for prefix in ("esp_eth_mac_new_", "esp_eth_phy_new_"):
                    self.assert_fail("Missing functions", board=board, drop_symbols=(prefix + own,))
                    self.assert_fail("Conflicting Ethernet driver", board=board, extra_symbols=(prefix + other,))
                self.assert_fail("Spinel adapter", board=board, compile_commands="[]")
                wrong = "esp_openthread_radio_spinel.cpp" if board == "mp10" else "mp10_radio_spinel.cpp"
                self.assert_fail("Spinel adapter", board=board, compile_commands=json.dumps([{"file": "/" + wrong}]))
                for name in ("ETHERNET_SPI_DEV1_NONE", "ETHERNET_SPI_USE_" + own.upper(),
                             "ETHERNET_SPI_DEV0_" + own.upper()):
                    self.assert_fail("Unexpected " + name, board=board, drop_flags=(name,))
                if board != "mp10":
                    self.assert_fail("Unexpected OPENTHREAD_RX", board=board, drop_flags=("OPENTHREAD_RX_ON_WHEN_IDLE",))

    def test_required_and_forbidden_sdkconfig_flags(self):
        self.assert_fail("Conflicting Ethernet driver", board="mp10", flag_overrides={"ETHERNET_SPI_DEV0_W5500": "1"})
        self.assert_fail("Unexpected ETHERNET_SPI_DEV0_CH390", board="mp10", drop_flags=("ETHERNET_SPI_DEV0_CH390",))
        self.assert_fail("Missing functions", board="mp10", drop_symbols=("esp_eth_mac_new_ch390",))
        for name in ("OPENTHREAD_RX_ON_WHEN_IDLE", "OPENTHREAD_CSL_ENABLE"):
            self.assert_fail("Unsupported MP10 receive", board="mp10", flag_overrides={name: "1"})
        for key in BASE_REQUIRED_FLAGS:
            with self.subTest(dropped=key):
                self.assert_fail(f"Unexpected {key} = None", drop_flags=(key,))
        self.assert_fail(r"Unexpected LAB_RCP_BAUD = 115200 \(expected 460800\)",
                         flag_overrides={"LAB_RCP_BAUD": "115200"})
        for forbidden in ("OPENTHREAD_BORDER_ROUTER", "AUTO_UPDATE_RCP"):
            with self.subTest(forbidden=forbidden):
                self.assert_fail("Vendor BR or radio updater enabled", flag_overrides={forbidden: "1"})

    def test_vendor_archive_ncp_and_symbol_safeguards(self):
        self.assert_fail("Vendor BR archive in open_br_ping.map", map_text="archive libopenthread_br.a(ot_br.o)\n")
        self.assert_fail("Vendor BR archive in build.ninja", ninja_text="LINK_LIBRARIES = libopenthread_br.a\n")
        self.assert_fail("Unexpected radio-only NCP implementation",
                         compile_commands='[{"file": "esp_openthread_ncp.cpp"}]')
        self.assert_fail("Unexpected ESP BR entry point", extra_symbols=("esp_openthread_border_router_init",))
        for func in REQUIRED_FUNCS:
            with self.subTest(missing_func=func):
                self.assert_fail(f"Missing functions: .*'{func}'", drop_symbols=(func,))
        self.assert_fail("Missing pinned OpenThread AddressResolver", drop_symbols=(CXX_SYMBOLS[0],))
        self.assert_fail("Missing upstream router advertisement code", drop_symbols=(CXX_SYMBOLS[1],))

    def test_btmf_isolation(self):
        self.assert_fail("Invalid LAB_BTMF", cache_overrides={"LAB_BTMF": "maybe"})
        self.assert_fail("LAB_BTMF requires LAB_BBR", cache_overrides={"LAB_BTMF": "ON"}, extra_symbols=BTMF)
        for symbol in BTMF:
            with self.subTest(symbol=symbol):
                self.assert_fail("Unexpected Backbone TMF", extra_symbols=(symbol,))
                with self.assertRaisesRegex(SystemExit, "Missing Backbone TMF.*" + symbol):
                    verify_mod.verify_btmf(ROOT, "[]", set(BTMF) - {symbol}, "ON", "ON")

    def test_rollback_console_dependency(self):
        with tempfile.TemporaryDirectory() as tmp:
            build, root = self.build_fixture(tmp, ota=True)
            obj = build / "esp-idf/app_update/esp_ota_ops.c.obj"
            obj.write_text(obj.read_text() + " U esp_log\n")
            with self.assertRaisesRegex(SystemExit, "esp_ota_ops.c requires restart"):
                self._run(build, root)

    def test_watchdog_object(self):
        with tempfile.TemporaryDirectory() as tmp:
            build = Path(tmp).resolve()
            obj = build / "esp-idf/esp_thread_usb_rcp/usb_rcp_transport.c.obj"
            obj.parent.mkdir(parents=True)
            obj.touch()
            valid = "00000000 T usb_rcp_supervise\n         U esp_restart\n"
            with patch.object(subprocess, "check_output", return_value=valid) as nm:
                verify_mod.verify_watchdog_transport(build, "test-nm")
                nm.assert_called_once_with(["test-nm", obj], text=True)
                for bad in (valid.replace("esp_restart", "other"), valid.replace(" T ", " U "),
                            valid + " U esp_log\n", valid + " U printf\n"):
                    nm.return_value = bad
                    with self.assertRaises(SystemExit):
                        verify_mod.verify_watchdog_transport(build, "test-nm")
                nm.return_value = valid
                obj.unlink()
                obj.symlink_to(Path(__file__).resolve())
                with self.assertRaises(SystemExit):
                    verify_mod.verify_watchdog_transport(build, "test-nm")

    def test_btmf_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            build = Path(tmp).resolve()
            generated = build / "btmf_udp6.cpp"
            generated.touch()
            dispatch = {"file": str(generated)}
            transport = {"file": str(ROOT / "main/btmf.c")}
            valid = [dispatch, transport]

            def check(rows):
                verify_mod.verify_btmf(build, json.dumps(rows), set(BTMF), "ON", "ON")

            for rows in ([dispatch], [transport], valid + [dispatch], valid + [transport],
                         valid + [{"file": "/sdk/udp6.cpp"}], valid + [{"file": "/sdk/esp_openthread_udp.c"}],
                         [dispatch, {"file": "/other/btmf.c"}], [transport, {"file": "/other/btmf_udp6.cpp"}],
                         [transport, {"file": "/other.cpp", "command": "cc btmf_udp6.cpp"}]):
                with self.subTest(rows=rows), self.assertRaisesRegex(SystemExit, "Backbone TMF transport sources"):
                    check(rows)
            generated.unlink()
            with self.assertRaises(SystemExit):
                check(valid)
            generated.symlink_to(ROOT / "main/btmf.c")
            with self.assertRaises(SystemExit):
                check(valid)

    def test_retained_btmf_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            build = root / "build-btmf-mp10"
            build.mkdir()
            generated = build / "btmf_udp6.cpp"
            generated.touch()
            transport = root / "main/btmf.c"
            transport.parent.mkdir()
            original = ROOT / "main/btmf.c"

            def check(path, fleet=root):
                rows = [{"file": str(item)} for item in (generated, path)]
                verify_mod.verify_btmf(build, json.dumps(rows), set(BTMF), "ON", "ON", fleet_root=fleet)

            transport.write_bytes(original.read_bytes())
            check(transport)
            with self.assertRaises(SystemExit):
                check(original)
            with self.assertRaises(SystemExit):
                check(original, ROOT)
            transport.write_bytes(b"changed")
            with self.assertRaises(SystemExit):
                check(transport)
            transport.unlink()
            transport.symlink_to(original)
            with self.assertRaises(SystemExit):
                check(transport)

    def test_p4_btmf_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            build = Path(tmp).resolve() / "build-p4-btmf"
            build.mkdir()
            dispatch = build / "btmf_udp6.cpp"
            dispatch.touch()
            source = ROOT / "main/btmf.c"
            staged = build.with_name("build-p4-btmf-project") / "main/btmf.c"
            staged.parent.mkdir(parents=True)

            def check(path, p4=True):
                rows = [{"file": str(item)} for item in (dispatch, path)]
                verify_mod.verify_btmf(build, json.dumps(rows), set(BTMF), "ON", "ON", p4=p4)

            with self.assertRaises(SystemExit):
                check(staged)
            staged.write_bytes(source.read_bytes())
            check(staged)
            with self.assertRaises(SystemExit):
                check(source)
            with self.assertRaises(SystemExit):
                check(staged, p4=False)
            staged.write_bytes(b"changed")
            with self.assertRaises(SystemExit):
                check(staged)
            staged.unlink()
            staged.symlink_to(source)
            with self.assertRaises(SystemExit):
                check(staged)

    @patch.object(verify_mod, "FIRST_RA_SHA256", hashlib.sha256(b"first policy gate").hexdigest())
    def test_initial_ra_source_and_symbol(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            (project / "boards").mkdir()
            build = project / "build-p4-btmf"
            build.mkdir()
            generated = build / "first_ra.cpp"
            unit = {"file": generated.name, "directory": str(build)}
            stock = {"file": "/sdk/src/core/border_router/routing_manager.cpp"}
            ready = "00123456 T lab_initial_ra_ready\n"
            unconfirmed = "00123478 T lab_initial_ra_unconfirmed\n"
            reset = "0012349a T lab_initial_ra_reset\n"
            defer = "001234aa T lab_initial_ra_defer\n"
            hook = ready + unconfirmed + reset + defer

            def check(rows, nm=hook, enabled=True):
                verify_mod.verify_first_ra(build, json.dumps(rows), nm, enabled)

            def reject_test_code(source, symbols, enabled):
                for extra in ({"file": "/tests/stop_path.cpp"},
                              {"file": "test_first_ra.cpp", "directory": str(build)}):
                    with self.subTest(extra=extra, enabled=enabled), self.assertRaisesRegex(SystemExit, "Nexus RA"):
                        check([source, extra], symbols, enabled)
                for injected in ("lab_test_ra_fail", "lab_test_ra_drop", "lab_test_ra_defer"):
                    for kind in ("T", "t", "D"):
                        with self.subTest(injected=injected, kind=kind, enabled=enabled), self.assertRaisesRegex(
                                SystemExit, "Nexus RA"):
                            check([source], symbols + f"00234567 {kind} {injected}\n", enabled)

            module = project / "boards/btmf.cmake"
            module.write_text("# earlier release\n")
            check([stock], "")
            check([stock], "", False)
            reject_test_code(stock, "", True)
            reject_test_code(stock, "", False)
            with self.assertRaises(SystemExit):
                check([stock])
            module.write_text('include("${CMAKE_CURRENT_LIST_DIR}/first_ra.cmake")\n')
            with self.assertRaisesRegex(SystemExit, "initial RA source"):
                check([stock], "")
            with self.assertRaises(SystemExit):
                check([unit])
            generated.write_bytes(b"first policy gate")
            check([unit])
            reject_test_code(unit, hook, True)
            for rows in ([], [unit, stock], [unit, unit], [{"file": "/other/first_ra.cpp"}],
                         [{"file": "/other.cpp", "command": "cc first_ra.cpp"}]):
                with self.subTest(rows=rows), self.assertRaisesRegex(SystemExit, "initial RA source"):
                    check(rows)
            for symbol in (ready, unconfirmed, reset, defer):
                for bad in ("", symbol * 2, symbol.replace(" T ", " t "), symbol.replace(" T ", " D ")):
                    with self.subTest(symbol=symbol, bad=bad), self.assertRaisesRegex(SystemExit, symbol.split()[-1]):
                        check([unit], hook.replace(symbol, bad))
            for rows, nm in (([stock], ready), ([stock], unconfirmed), ([stock], reset), ([stock], defer), ([unit], "")):
                with self.assertRaisesRegex(SystemExit, "non-BTMF"):
                    check(rows, nm, False)
            generator = project / "boards/first_ra.cmake"
            generator.write_bytes(b"prior generator")
            with patch.object(verify_mod, "PRIOR_RA_MODULE", hashlib.sha256(generator.read_bytes()).hexdigest()), \
                 patch.object(verify_mod, "PRIOR_RA_SHA256", hashlib.sha256(b"prior policy").hexdigest()):
                with self.assertRaises(SystemExit):
                    check([unit], ready + unconfirmed + reset)
                generated.write_bytes(b"prior policy")
                check([unit], ready + unconfirmed + reset)
                with self.assertRaises(SystemExit):
                    check([unit])
                generator.write_bytes(b"new generator")
                with self.assertRaises(SystemExit):
                    check([unit], ready + unconfirmed + reset)
            generated.write_bytes(b"stale")
            with self.assertRaisesRegex(SystemExit, "initial RA source digest"):
                check([unit])
            generated.unlink()
            shared = project / "copy.cpp"
            shared.write_bytes(b"first policy gate")
            generated.symlink_to(shared)
            with self.assertRaises(SystemExit):
                check([unit])

    @patch.object(verify_mod, "ECHO_REPLY_SHA256", hashlib.sha256(b"reply outcome").hexdigest())
    def test_echo_reply_source_and_symbol(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            (project / "boards").mkdir()
            build = project / "build-btmf-s3"
            build.mkdir()
            generated = build / "echo_reply.cpp"
            unit = {"file": generated.name, "directory": str(build)}
            stock = {"file": "/sdk/src/core/net/icmp6.cpp"}
            hook = "00123456 T lab_echo_outcome\n"

            def check(rows, nm=hook, enabled=True):
                verify_mod.verify_echo_reply(build, json.dumps(rows), nm, enabled)

            module = project / "boards/btmf.cmake"
            module.write_text('include("first_ra.cmake")\n')
            check([stock], "")
            check([stock], "", False)
            with self.assertRaisesRegex(SystemExit, "echo reply source"):
                check([stock])
            module.write_text('include("echo_reply.cmake")\n')
            with self.assertRaisesRegex(SystemExit, "echo reply source"):
                check([stock], "")
            with self.assertRaisesRegex(SystemExit, "echo reply source"):
                check([unit])
            generated.write_bytes(b"reply outcome")
            check([unit])
            for rows in ([], [unit, stock], [unit, unit], [{"file": "/other/echo_reply.cpp"}],
                         [{"file": "/other.cpp", "command": "cc echo_reply.cpp"}]):
                with self.subTest(rows=rows), self.assertRaisesRegex(SystemExit, "echo reply source"):
                    check(rows)
            for nm in ("", hook * 2, hook.replace(" T ", " t "), hook.replace(" T ", " D ")):
                with self.subTest(nm=nm), self.assertRaisesRegex(SystemExit, "lab_echo_outcome"):
                    check([unit], nm)
            for rows, nm in (([stock], hook), ([unit], "")):
                with self.assertRaisesRegex(SystemExit, "non-BTMF"):
                    check(rows, nm, False)
            for enabled, row, nm in ((False, stock, ""), (True, unit, hook)):
                for name in ("test_echo_reply.cpp", "nexus_reply.cpp", "echo_metrics.cpp"):
                    with self.subTest(name=name), self.assertRaisesRegex(SystemExit, "Nexus echo"):
                        check([row, {"file": "/tests/" + name}], nm, enabled)
                for name in ("intervalReply", "IntervalReply::Deny(otInstance*)", "lab_test_echo_fail"):
                    with self.subTest(name=name), self.assertRaisesRegex(SystemExit, "Nexus echo"):
                        check([row], nm + f"00234567 t {name}\n", enabled)
            generated.write_bytes(b"stale")
            with self.assertRaisesRegex(SystemExit, "echo reply source digest"):
                check([unit])
            generated.unlink()
            shared = project / "copy.cpp"
            shared.write_bytes(b"reply outcome")
            generated.symlink_to(shared)
            with self.assertRaisesRegex(SystemExit, "echo reply source"):
                check([unit])

    @patch.object(verify_mod, "ECHO_QUEUE_SHA256", hashlib.sha256(b"queue observer").hexdigest())
    def test_echo_queue_glue(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            (project / "boards").mkdir()
            build = project / "build-p4-btmf"
            build.mkdir()
            generated = build / "echo_queue_glue.c"
            unit = {"file": generated.name, "directory": str(build)}
            stock = {"file": "/sdk/src/esp_openthread_netif_glue.c"}
            record = "00123456 T lab_echo_queue_record\n"
            show = "00123478 T lab_echo_queue_print\n"
            hooks = record + show

            def check(rows, nm=hooks, enabled=True):
                verify_mod.verify_echo_queue(build, json.dumps(rows), nm, enabled)

            module = project / "boards/btmf.cmake"
            module.write_text('include("echo_reply.cmake")\n')
            self.assertFalse(verify_mod.echo_queue_project(project))
            check([stock], "")
            with self.assertRaisesRegex(SystemExit, "echo queue source"):
                check([stock], record)
            module.write_text('include("echo_queue.cmake")\n')
            self.assertTrue(verify_mod.echo_queue_project(project))
            check([stock], "", False)
            with self.assertRaisesRegex(SystemExit, "echo queue source"):
                check([stock], "")
            with self.assertRaisesRegex(SystemExit, "echo queue source"):
                check([unit])
            generated.write_bytes(b"queue observer")
            check([unit])
            for rows in ([], [unit, stock], [unit, unit], [{"file": "/other/echo_queue_glue.c"}],
                         [{"file": "/other.c", "command": "cc echo_queue_glue.c"}]):
                with self.subTest(rows=rows), self.assertRaisesRegex(SystemExit, "echo queue source"):
                    check(rows)
            for line in (record, show):
                for replacement in ("", line * 2, line.replace(" T ", " t "), line.replace(" T ", " D ")):
                    with self.subTest(symbol=line, replacement=replacement), self.assertRaisesRegex(
                            SystemExit, line.split()[-1]):
                        check([unit], hooks.replace(line, replacement))
            for rows, nm in (([stock], record), ([stock], show), ([unit], "")):
                with self.assertRaisesRegex(SystemExit, "non-BTMF"):
                    check(rows, nm, False)
            for enabled, row, nm in ((False, stock, ""), (True, unit, hooks)):
                for name in ("esp_echo_queue.c", "esp_echo_glue.inc", "host_echo_lwip.c"):
                    with self.subTest(name=name), self.assertRaisesRegex(SystemExit, "Nexus ESP"):
                        check([row, {"file": "/tests/" + name}], nm, enabled)
                for name in ("echo_queue_start", "echo_queue_push", "echo_queue_depth", "echo_queue_wakes",
                             "echo_queue_drain", "echo_queue_force_wake", "host_echo_lwip",
                             "echo_queue_push_sized", "wired_peer_start", "wired_peer_echo", "wired_peer_finish"):
                    with self.subTest(name=name), self.assertRaisesRegex(SystemExit, "Nexus ESP"):
                        check([row], nm + f"00234567 t {name}\n", enabled)
            generated.write_bytes(b"stale")
            with self.assertRaisesRegex(SystemExit, "echo queue source digest"):
                check([unit])
            generated.unlink()
            shared = project / "copy.c"
            shared.write_bytes(b"queue observer")
            generated.symlink_to(shared)
            with self.assertRaisesRegex(SystemExit, "echo queue source"):
                check([unit])

    @patch.object(verify_mod, "FRAG_TIMEOUT_SHA256", hashlib.sha256(b"fragment observer").hexdigest())
    def test_frag_timeout_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            (project / "boards").mkdir()
            build = project / "build-btmf-s3"
            build.mkdir()
            generated = build / "frag_timeouts.cpp"
            unit = {"file": generated.name, "directory": str(build)}
            stock = {"file": "/sdk/src/core/thread/mesh_forwarder.cpp"}
            record = "00123456 T lab_frag_timeout_record\n"
            show = "00123478 T lab_frag_timeout_print\n"
            hooks = record + show

            def check(rows, nm=hooks, enabled=True):
                verify_mod.verify_frag_timeout(build, json.dumps(rows), nm, enabled)

            module = project / "boards/btmf.cmake"
            module.write_text('include("echo_queue.cmake")\n')
            self.assertFalse(verify_mod.frag_timeout_project(project))
            check([stock], "")
            with self.assertRaisesRegex(SystemExit, "fragment timeout source"):
                check([stock], record)
            module.write_text('include("frag_timeouts.cmake")\n')
            self.assertTrue(verify_mod.frag_timeout_project(project))
            check([stock], "", False)
            with self.assertRaisesRegex(SystemExit, "fragment timeout source"):
                check([stock], "")
            with self.assertRaisesRegex(SystemExit, "fragment timeout source"):
                check([unit])
            generated.write_bytes(b"fragment observer")
            check([unit])
            for rows in ([], [unit, stock], [unit, unit], [{"file": "/other/frag_timeouts.cpp"}],
                         [{"file": "/other.cpp", "command": "cc frag_timeouts.cpp"}]):
                with self.subTest(rows=rows), self.assertRaisesRegex(SystemExit, "fragment timeout source"):
                    check(rows)
            for line in (record, show):
                for replacement in ("", line * 2, line.replace(" T ", " t "), line.replace(" T ", " D ")):
                    with self.subTest(symbol=line, replacement=replacement), self.assertRaisesRegex(
                            SystemExit, line.split()[-1]):
                        check([unit], hooks.replace(line, replacement))
            for rows, nm in (([stock], record), ([stock], show), ([unit], "")):
                with self.assertRaisesRegex(SystemExit, "non-BTMF"):
                    check(rows, nm, False)
            for enabled, row, nm in ((False, stock, ""), (True, unit, hooks)):
                with self.assertRaisesRegex(SystemExit, "Nexus fragment"):
                    check([row, {"file": "/tests/wired_mesh_forwarder.cpp"}], nm, enabled)
                for name in ("fragmentTrace", "FragmentTrace::Timeout()", "FragmentFault::Apply()",
                             "FragmentLoss()", "WiredHost::Receive()", "WiredEcho()"):
                    with self.subTest(name=name), self.assertRaisesRegex(SystemExit, "Nexus fragment"):
                        check([row], nm + f"00234567 t {name}\n", enabled)
            generated.write_bytes(b"stale")
            with self.assertRaisesRegex(SystemExit, "fragment timeout source digest"):
                check([unit])
            generated.unlink()
            shared = project / "copy.cpp"
            shared.write_bytes(b"fragment observer")
            generated.symlink_to(shared)
            with self.assertRaisesRegex(SystemExit, "fragment timeout source"):
                check([unit])

    @patch.object(verify_mod, "SPLIT_MDNS_SHA256", MDNS_SHA256)
    def test_split_mdns_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            build = Path(tmp).resolve()
            generated = build / "split_mdns.cpp"
            generated.write_bytes(MDNS_SOURCE)
            split = {"file": generated.name, "directory": str(build)}
            stock = {"file": "/sdk/src/core/net/mdns.cpp"}

            def check(rows):
                verify_mod.verify_split_mdns(build, json.dumps(rows))

            check([split, {"file": "/sdk/src/cli/cli_mdns.cpp"}])
            for rows in ([], [stock], [stock, split], [split, split], [{"file": "/other/split_mdns.cpp"}],
                         [{"file": "/other.cpp", "command": "cc split_mdns.cpp"}]):
                with self.subTest(rows=rows), self.assertRaisesRegex(SystemExit, "split mDNS source"):
                    check(rows)
            generated.write_bytes(MDNS_SOURCE + b" ")
            with self.assertRaisesRegex(SystemExit, "split mDNS source digest"):
                check([split])
            generated.unlink()
            with self.assertRaises(SystemExit):
                check([split])
            other = build / "copy.cpp"
            other.write_bytes(MDNS_SOURCE)
            generated.symlink_to(other)
            with self.assertRaises(SystemExit):
                check([split])

    def test_split_responder_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            build = Path(tmp).resolve()
            generated = build / "split_dnssd.cpp"
            generated.write_text(SPLIT_SOURCE)
            split = {"file": generated.name, "directory": str(build)}
            stock = {"file": "/sdk/dnssd_server.cpp"}

            def check(rows):
                verify_mod.verify_split_browse(build, json.dumps(rows))

            check([split])
            shadow = build / "split_finish.h"
            shadow.touch()
            with self.assertRaisesRegex(SystemExit, "local split DNS-SD header"):
                check([split])
            shadow.unlink()
            for rows in ([], [stock], [stock, split], [split, split], [{"file": "/other/split_dnssd.cpp"}],
                         [{"file": "/other.cpp", "command": "cc split_dnssd.cpp"}]):
                with self.subTest(rows=rows), self.assertRaisesRegex(SystemExit, "split DNS-SD responder"):
                    check(rows)
            for line in SPLIT_SOURCE.splitlines(keepends=True):
                generated.write_text(SPLIT_SOURCE.replace(line, ""))
                with self.subTest(line=line), self.assertRaisesRegex(SystemExit, "responder hooks"):
                    check([split])
            generated.write_text(SPLIT_SOURCE + '#include "split_begin.h"\n')
            with self.assertRaisesRegex(SystemExit, "responder hooks"):
                check([split])
            generated.unlink()
            with self.assertRaises(SystemExit):
                check([split])
            other = build / "copy.cpp"
            other.write_text(SPLIT_SOURCE)
            generated.symlink_to(other)
            with self.assertRaises(SystemExit):
                check([split])

    def test_p4_split_responder_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            build = Path(tmp).resolve() / "build-p4-mdns"
            build.mkdir()
            generated = build / "split_dnssd.cpp"
            generated.write_text(SPLIT_SOURCE)
            staged = build.with_name("build-p4-mdns-project") / "main"
            staged.mkdir(parents=True)
            headers = [ROOT / "main" / name for name in (
                "split_browse.h", "split_begin.h", "split_send.h", "split_direct.h", "split_finish.h")]

            def check():
                verify_mod.verify_split_browse(build, json.dumps([{"file": str(generated)}]), p4=True)

            for header in headers:
                (staged / header.name).write_bytes(header.read_bytes())
            check()
            for header in headers:
                path = staged / header.name
                path.unlink()
                with self.assertRaisesRegex(SystemExit, header.name):
                    check()
                path.write_bytes(b"stale")
                with self.assertRaisesRegex(SystemExit, header.name):
                    check()
                path.unlink()
                path.symlink_to(header)
                with self.assertRaisesRegex(SystemExit, header.name):
                    check()
                path.unlink()
                path.write_bytes(header.read_bytes())

    def test_require_srp_interpose(self):
        legacy = ("lab_srp_start", "lab_srp_stop", "lab_srp_status", "infra_srp_on",
                  "otSrpServerIsAutoEnableMode", "otSrpServerGetNextHost", "otDnssdGetCounters",
                  "otSrpServerSetEnabled")
        additions = ("otSrpServerSetAutoEnableMode", "__wrap_otSrpServerSetEnabled",
                     "__wrap_otSrpServerSetAutoEnableMode")
        flags = {"LAB_SRP": "ON"}
        with tempfile.TemporaryDirectory() as tmp:
            build, _ = self.build_fixture(tmp, cache_overrides=flags, extra_symbols=legacy)
            self.assertIn("Thread-local SRP server linked", self._run(build))
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(SystemExit, "Expected SRP interposition"):
                verify_mod.verify(build, require_srp_interpose=True)
        for board in ("s3", "waveshare", "mp10"):
            with self.subTest(board=board), tempfile.TemporaryDirectory() as tmp:
                build, _ = self.build_fixture(tmp, board=board, cache_overrides=flags,
                                              extra_symbols=legacy + additions)
                args = [sys.executable, str(ROOT / "tools/verify.py"), str(build), "--require-srp-interpose"]
                proc = subprocess.run(args, capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("SRP enable and auto-enable wrappers and public APIs linked", proc.stdout)
        with tempfile.TemporaryDirectory() as tmp:
            build, _ = self.build_fixture(tmp, cache_overrides=flags, extra_symbols=legacy + additions)
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(SystemExit, "LAB_SRP_MDNS=ON"):
                verify_mod.verify(build, require_mdns_interpose=True)
            elf = build / "open_br_ping.elf"
            original = elf.read_text()
            for symbol in (legacy[-1], *additions):
                for replacement in ("T " + symbol + "_other", "t " + symbol, "D " + symbol):
                    with self.subTest(replacement=replacement):
                        modified = original.replace(" T " + symbol + "\n", " " + replacement + "\n").encode()
                        elf.write_bytes(modified)
                        (build / "open_br_ping.bin").write_bytes(make_app_image(modified))
                        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(SystemExit, symbol):
                            verify_mod.verify(build, require_srp_interpose=True)

    @patch.object(verify_mod, "SPLIT_MDNS_SHA256", MDNS_SHA256)
    def test_srp_opt_in(self):
        symbols = ("lab_srp_start", "lab_srp_stop", "lab_srp_status", "infra_srp_on",
                   "otSrpServerSetEnabled", "otSrpServerIsAutoEnableMode", "otSrpServerGetNextHost", "otDnssdGetCounters")
        flags = {"LAB_SRP": "ON"}
        self.assertIn("Thread-local SRP server linked", self.assert_pass(cache_overrides=flags, extra_symbols=symbols))
        self.assert_fail("Unexpected SRP server", extra_symbols=symbols)
        self.assert_fail("Invalid LAB_SRP", cache_overrides={"LAB_SRP": "maybe"})
        self.assert_fail("Expected factory SRP", cache_overrides=flags, extra_symbols=symbols, ota=True)
        self.assert_fail("Expected factory SRP", cache_overrides=flags, extra_symbols=symbols[:-1])
        self.assert_fail("Unexpected SRP advertising proxy", cache_overrides=flags,
                         extra_symbols=(*symbols, "ot::Srp::AdvertisingProxy::Start()"))

        mdns = dict(flags, LAB_SRP_MDNS="ON")
        discovery = "ot::Dns::ServiceDiscovery::Server::DiscoveryProxy::UpdateState()"
        bound = (discovery, *symbols, "ot::Srp::AdvertisingProxy::Start()", "otPlatMdnsSendMulticast",
                 "otPlatMdnsSendUnicast", "otPlatMdnsSetListeningEnabled", "lab_srp_mdns_stop",
                 "lab_srp_mdns_status", "lab_mdns_lwip_poll", "lab_mdns_lwip_bind",
                 "infra_mdns_on", "infra_mdns_off", "lab_srp_mdns_active", "lab_mld_control", "lab_mdns_resolve", "mld_process_packet")
        self.assert_fail("Missing DNS-SD discovery proxy", cache_overrides=mdns, extra_symbols=bound[1:])
        self.assert_fail("Unexpected DNS-SD discovery proxy", cache_overrides=flags, extra_symbols=(*symbols, discovery))
        self.assert_fail("CONFIG_LWIP_NETIF_LOOPBACK", cache_overrides=mdns, extra_symbols=bound,
                         drop_flags=("LWIP_NETIF_LOOPBACK",))
        self.assertIn("Native mDNS", self.assert_pass(cache_overrides=mdns, extra_symbols=bound,
                                                     flag_overrides={"LWIP_NETIF_LOOPBACK": "1"}))
        srp_hooks = ("otSrpServerSetAutoEnableMode", "__wrap_otSrpServerSetEnabled",
                     "__wrap_otSrpServerSetAutoEnableMode")
        mdns_hooks = ("otMdnsSetAutoEnableMode", "__wrap_otMdnsSetAutoEnableMode")
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            build, _ = self.build_fixture(tmp, cache_overrides=mdns, extra_symbols=bound + srp_hooks + mdns_hooks,
                                          flag_overrides={"LWIP_NETIF_LOOPBACK": "1"})
            with contextlib.redirect_stdout(io.StringIO()) as output:
                verify_mod.main([str(build), "--require-mdns-interpose"])
            self.assertIn("mDNS auto-enable wrapper and public API linked", output.getvalue())
            proc = subprocess.run([sys.executable, str(ROOT / "tools/verify.py"), str(build),
                                   "--require-mdns-interpose"], capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("split mDNS source digest", proc.stderr)
            elf = build / "open_br_ping.elf"
            original = elf.read_text()
            for symbol in srp_hooks + mdns_hooks:
                for replacement in ("T " + symbol + "_other", "t " + symbol, "D " + symbol):
                    with self.subTest(replacement=replacement):
                        modified = original.replace(" T " + symbol + "\n", " " + replacement + "\n").encode()
                        elf.write_bytes(modified)
                        (build / "open_br_ping.bin").write_bytes(make_app_image(modified))
                        with self.assertRaisesRegex(SystemExit, symbol):
                            verify_mod.verify(build, require_mdns_interpose=True)
                        if symbol in mdns_hooks:
                            verify_mod.verify(build, require_srp_interpose=True)
        follow = ("infra_mdns_follow", "infra_mdns_follow_status", "lab_mdns_lwip_can_follow",
                  "lab_srp_idle", "lab_srp_mdns_idle", "lab_mdns_lwip_released")
        for symbols in ((), follow[:-2], follow[:-1], follow):
            with tempfile.TemporaryDirectory() as tmp:
                build, root = self.build_fixture(tmp, cache_overrides=mdns, extra_symbols=bound + symbols,
                                                flag_overrides={"LWIP_NETIF_LOOPBACK": "1"})
                if symbols != follow:
                    with self.assertRaisesRegex(SystemExit, "Expected mDNS follow"):
                        self._run(build, root, require_follow=True)
                    continue
                image = build / "open_br_ping.bin"
                body = image.read_bytes()[:-32]
                for marker in (b"srp mdns on/require/follow/off", b"mdns_follow=1 pending=%d",
                               b"stops=%u released=%d"):
                    with self.assertRaisesRegex(SystemExit, "Missing mDNS follow command"):
                        self._run(build, root, require_follow=True)
                    body += marker + b"\x00"
                    image.write_bytes(body + hashlib.sha256(body).digest())
                self.assertIn("mDNS follow command", self._run(build, root, require_follow=True))
        with tempfile.TemporaryDirectory() as tmp:
            build, root = self.build_fixture(tmp, cache_overrides=mdns, extra_symbols=bound,
                                             flag_overrides={"LWIP_NETIF_LOOPBACK": "1"})
            db = build / "compile_commands.json"
            rows = json.loads(db.read_text())
            rows[-1] = {"file": "/sdk/dnssd_server.cpp"}
            db.write_text(json.dumps(rows))
            with self.assertRaisesRegex(SystemExit, "split DNS-SD responder"):
                self._run(build, root)
        monitor = ("lab_mld_session", "lab_mld_post", "lab_mld_service", "bbr_capture",
                   "listener_exchange_post", "listener_exchange_take", "listener_snapshot_service",
                   "otBackboneRouterMulticastListenerGetNext", "otBackboneRouterGetState")
        bbr = dict(mdns, LAB_BBR="ON")
        self.assertIn("BBR listener observation", self.assert_pass(
            cache_overrides=bbr, extra_symbols=bound + monitor, flag_overrides={"LWIP_NETIF_LOOPBACK": "1"}))
        with tempfile.TemporaryDirectory() as tmp:
            build, root = self.build_fixture(
                tmp, cache_overrides=dict(bbr, LAB_BTMF="ON"), extra_symbols=bound + monitor + BTMF,
                flag_overrides={"LWIP_NETIF_LOOPBACK": "1"})
            (build / "btmf_udp6.cpp").touch()
            db = build / "compile_commands.json"
            rows = json.loads(db.read_text()) + [{"file": str(ROOT / "main/btmf.c")},
                                                  {"file": "btmf_udp6.cpp", "directory": str(build)},
                                                  {"file": "/sdk/src/core/border_router/routing_manager.cpp"}]
            db.write_text(json.dumps(rows))
            module = build.parent / "boards/btmf.cmake"
            module.parent.mkdir()
            module.write_text("# retained historical source\n")
            self.assertIn("Isolated Backbone TMF", self._run(build, root))
            module.write_bytes((ROOT / "boards/btmf.cmake").read_bytes())
            with self.assertRaisesRegex(SystemExit, "initial RA source"):
                self._run(build, root)
        self.assert_fail("Invalid LAB_BBR", cache_overrides={"LAB_BBR": "maybe"})
        self.assert_fail("Unexpected BBR", cache_overrides=mdns, extra_symbols=bound + monitor)
        self.assert_fail("Expected BBR", cache_overrides={"LAB_BBR": "ON"}, extra_symbols=monitor)
        self.assert_fail("Unexpected multicast packet", cache_overrides=bbr,
                         extra_symbols=bound + monitor + ("listener_snapshot_prepare",))
        for missing in monitor:
            self.assert_fail("Expected BBR", cache_overrides=bbr,
                             extra_symbols=bound + tuple(x for x in monitor if x != missing))
        self.assert_fail("Invalid LAB_SRP_MDNS", cache_overrides={"LAB_SRP_MDNS": "maybe"})
        self.assert_fail("Expected SRP advertising proxy", cache_overrides=mdns, extra_symbols=bound[:-1])
        self.assert_fail("Expected SRP advertising proxy", cache_overrides=mdns, extra_symbols=symbols)
        self.assert_fail("Expected SRP advertising proxy", cache_overrides={"LAB_SRP_MDNS": "ON"}, extra_symbols=bound)
        self.assert_fail("Unexpected SRP advertising proxy", cache_overrides=flags, extra_symbols=bound)

    def test_ota_layout_and_bootloader_integration(self):
        for raw, expect_ota in (("ON", True), ("1", True), ("true", True), ("yes", True), ("y", True), ("OFF", False)):
            with self.subTest(lab_ota=raw):
                out = self.assert_pass(ota=expect_ota, lab_ota=raw)
                self.assertIn(f"PASS  {'ota' if expect_ota else 'factory'} layout", out)
        for label, bad_data in (("dirty_byte", b"\xff" * 0x1FFF + b"\x00"), ("truncated", b"\xff" * 0x1000)):
            with self.subTest(ota_data=label):
                self.assert_fail("Initial otadata is not erased", ota=True, ota_data=bad_data)
        for key in ("ESP_TASK_WDT_EN", "ESP_TASK_WDT_INIT", "ESP_TASK_WDT_PANIC",
                    "ESP_TASK_WDT_CHECK_IDLE_TASK_CPU0", "ESP_TASK_WDT_CHECK_IDLE_TASK_CPU1",
                    "ESP_SYSTEM_PANIC_PRINT_REBOOT"):
            self.assert_fail(f"OTA recovery requires {key}", ota=True, drop_flags=(key,))
        self.assert_fail("Missing application rollback confirmation symbols", ota=True, drop_symbols=(OTA_HOOKS[0],))
        self.assert_fail("ota layout mismatch", ota=True, table_blob=build_table(LAYOUTS["factory"]))
        self.assert_fail("Unexpected eFuse anti-rollback in bootloader",
                         boot_flag_overrides={"BOOTLOADER_APP_ANTI_ROLLBACK": "1"})

    def test_ota_bootloader_timestamp(self):
        stamp = {"BOOTLOADER_COMPILE_TIME_DATE": "1"}
        self.assert_fail("disable the bootloader timestamp", ota=True, flag_overrides=stamp)
        self.assert_fail("disable the bootloader timestamp", ota=True, boot_flag_overrides=stamp)
        with tempfile.TemporaryDirectory() as tmp:
            build, root = self.build_fixture(tmp, ota=True)
            path = build / "bootloader/bootloader.bin"
            data = bytearray(path.read_bytes()[:-32])
            data[72:75] = b"Dec"
            path.write_bytes(data + hashlib.sha256(data).digest())
            with self.assertRaisesRegex(SystemExit, "timestamp in binary"):
                self._run(build, root)

    def test_uart_recovery(self):
        for hook in ("lab_uart_reset_failed", "lab_uart_incompatible", "lab_uart_startup_exit", "otExitSetHandler",
                     "esp_openthread_set_compatibility_error_callback",
                     "esp_openthread_set_coprocessor_reset_failure_callback",
                     "lab_spinel_metrics"):
            self.assert_fail(hook, drop_symbols=(hook,))
        for hook in ("trial_uart_restart_allowed", "trial_uart_fault"):
            self.assert_fail("Missing UART trial restart gate", ota=True, drop_symbols=(hook,))

    def test_uart_excludes_usb_transport(self):
        for board in ("s3", "c3", "waveshare", "mp10"):
            with self.subTest(board=board):
                self.assert_fail("Unexpected USB RCP", board=board, extra_symbols=("usb_rcp_get_stats",))

    def test_ota_watchdog_regressions(self):
        self.assert_pass(board="c3", ota=True)
        cpu1 = ("ESP_INT_WDT_CHECK_CPU1", "ESP_TASK_WDT_CHECK_IDLE_TASK_CPU1")
        self.assert_pass(ota=True, flag_overrides={"FREERTOS_NUMBER_OF_CORES": "1", "FREERTOS_UNICORE": "1"},
                         drop_flags=cpu1)
        for overrides in ({"FREERTOS_UNICORE": "0"}, {"FREERTOS_UNICORE": "1"},
                          {"FREERTOS_NUMBER_OF_CORES": "1"}, {"FREERTOS_NUMBER_OF_CORES": "3"}):
            self.assert_fail("consistent FreeRTOS", ota=True, flag_overrides=overrides, drop_flags=cpu1)
        self.assert_fail("consistent FreeRTOS", board="c3", ota=True, drop_flags=("FREERTOS_NUMBER_OF_CORES",))
        self.assert_fail("consistent FreeRTOS", board="c3", ota=True, drop_flags=("FREERTOS_UNICORE",),
                         flag_overrides={"FREERTOS_NUMBER_OF_CORES": "2"})
        for key in ("ESP_INT_WDT", *cpu1, "ESP_TASK_WDT_TIMEOUT_S",
                    "ESP_INT_WDT_TIMEOUT_MS", "ESP_SYSTEM_PANIC_REBOOT_DELAY_SECONDS"):
            self.assert_fail(f"OTA recovery requires {key}", ota=True, drop_flags=(key,))
        for key, value in (("ESP_TASK_WDT_TIMEOUT_S", "120"), ("ESP_INT_WDT_TIMEOUT_MS", "0"),
                           ("ESP_SYSTEM_PANIC_REBOOT_DELAY_SECONDS", "30")):
            self.assert_fail(f"OTA recovery requires {key}", ota=True, flag_overrides={key: value})
        for component, option in (("application", "flag_overrides"), ("bootloader", "boot_flag_overrides")):
            for key, value in (("BOOTLOADER_WDT_TIME_MS", "0"), ("BOOTLOADER_WDT_ENABLE", "0"),
                               ("BOOTLOADER_WDT_DISABLE_IN_USER_CODE", "1")):
                self.assert_fail(f"Unexpected {component} boot watchdog", ota=True, **{option: {key: value}})

    def test_fast_nud_requires_matching_image(self):
        self.assert_fail("Invalid LAB_FAST_NUD", cache_overrides={"LAB_FAST_NUD": "maybe"})
        self.assert_fail("marker mismatch", cache_overrides={"LAB_FAST_NUD": "ON"})
        with tempfile.TemporaryDirectory() as tmp:
            build, root = self.build_fixture(tmp, cache_overrides={"LAB_FAST_NUD": "ON"})
            app = build / "open_br_ping.bin"
            body = app.read_bytes()[:-32] + b"Experimental RA reachable_time_ms=5000 when unspecified"
            app.write_bytes(body + hashlib.sha256(body).digest())
            self.assertIn("isolated LAN", self._run(build, root))

    def test_malformed_profiles_and_settings(self):
        self.assert_fail("Missing or unknown LAB_BOARD", cache_overrides={"LAB_BOARD": "ghost-board"})
        self.assert_fail("Missing CMAKE_NM", drop_cache=("CMAKE_NM",))
        self.assert_fail("SOC_GPIO_PIN_COUNT", drop_flags=("SOC_GPIO_PIN_COUNT",))
        self.assert_fail("Invalid LAB_OTA", lab_ota="ENABLE")
        for value in ("invalid", "22", "23", "24", "25"):
            self.assert_fail("Invalid GPIO", profile_text=replace_line(
                self.s3_profile, "LAB_RCP_RX", f"CONFIG_LAB_RCP_RX={value}"))
        self.assert_fail("flash size choice", profile_text=replace_line(
            self.s3_profile, "ESPTOOLPY_FLASHSIZE_8MB", 'CONFIG_ESPTOOLPY_FLASHSIZE="8MB"'))
        with tempfile.TemporaryDirectory() as tmp:
            build, root = self.build_fixture(tmp, profile_text=self.s3_profile)
            (root / "boards/s3.defaults").write_text("CONFIG_LAB_RCP_RX")
            with self.assertRaisesRegex(SystemExit, "Malformed setting"):
                self._run(build, root)

    def test_bootloader_and_flasher_target(self):
        for key, value in (("IDF_TARGET", '"esp32c3"'), ("ESPTOOLPY_FLASHSIZE", '"16MB"'),
                           ("IDF_FIRMWARE_CHIP_ID", "0x5")):
            self.assert_fail("disagree on " + key, boot_flag_overrides={key: value})
        with tempfile.TemporaryDirectory() as tmp:
            build, root = self.build_fixture(tmp)
            path = build / "flasher_args.json"
            args = json.loads(path.read_text())
            args["extra_esptool_args"]["chip"] = "esp32c3"
            path.write_text(json.dumps(args))
            with self.assertRaisesRegex(SystemExit, "Flasher chip"):
                self._run(build, root)
        with tempfile.TemporaryDirectory() as tmp:
            build, root = self.build_fixture(tmp)
            for bad in (b"", make_app_image(b"wrong binary"), make_boot_image(seg_len=79),
                        make_boot_image(seg_len=257), make_boot_image(chip=5), make_boot_image(flash="16MB"),
                        make_boot_image(mode=0), make_boot_image(speed=0), make_boot_image()[:-1]):
                (build / "bootloader/bootloader.bin").write_bytes(bad)
                with self.assertRaisesRegex(SystemExit, "Invalid bootloader"):
                    self._run(build, root)
            (build / "bootloader/bootloader.bin").write_bytes(make_boot_image())
            elf = (build / "open_br_ping.elf").read_bytes()
            for bad in (make_app_image(elf, chip=5), make_app_image(elf, mode=0), make_app_image(elf, speed=0)):
                (build / "open_br_ping.bin").write_bytes(bad)
                with self.assertRaisesRegex(SystemExit, "Application image target"):
                    self._run(build, root)

    def test_app_image_and_elf_binding_safeguards(self):
        bad_descriptors = [
            ("truncated", b"\xe9" + b"\x00" * 100),
            ("bad_magic", make_app_image(b"elf", magic=0x00)),
            ("no_hash_flag", make_app_image(b"elf", hash_appended=0)),
            ("short_segment", make_app_image(b"elf", seg_len=128)),
            ("bad_desc_magic", make_app_image(b"elf", desc_magic=0x12345678)),
        ]
        for label, blob in bad_descriptors:
            with self.subTest(case=label):
                self.assert_fail("Missing ESP-IDF application descriptor or image digest", app_bytes=blob)

        corrupt = bytearray(make_app_image(b"elf"))
        corrupt[40] ^= 0x01
        self.assert_fail("Application image digest mismatch", app_bytes=bytes(corrupt))
        self.assert_fail("Application binary and verified ELF do not match",
                         app_bytes=make_app_image(b"different-elf"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
