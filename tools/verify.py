"""Check the resolved host firmware against its board profile."""
import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

from fast_nud import check_fast_nud
from ota_layout import LayoutError, check, check_flash_plan, parse


def read_flags(build):
    header = (build / "config/sdkconfig.h").read_text()
    return dict(re.findall(r'^#define CONFIG_(\w+) (.+)$', header, re.M))


def matches_uart_flash(image):
    # Match the pinned UART hosts' DIO/80 MHz write_flash arguments.
    # The high nibble of byte 3 is the board-specific flash size.
    return image[2] == 2 and (image[3] & 0x0f) == 0x0f


def matches_board(image, flags):
    # ESP-IDF esp_app_format.h encodes log2(flash size in MB) in byte 3.
    chip = {'"esp32c3"': 5, '"esp32s3"': 9, '"esp32p4"': 18}[flags["IDF_TARGET"]]
    flash = {'"8MB"': 3, '"16MB"': 4}[flags["ESPTOOLPY_FLASHSIZE"]]
    if chip == 18:
        # P4 revisions share the chip ID. The pinned pre-v3 profile uses
        # DIO, 40 MHz, 16 MB and full revision bounds v0.0 through v1.99.
        if (image[2:4] != b"\x02\x40" or int.from_bytes(image[15:17], "little") != 0 or
                int.from_bytes(image[17:19], "little") != 199):
            return False
    elif not matches_uart_flash(image):
        return False
    return (image[3] >> 4 == flash and int.from_bytes(image[12:14], "little") == chip and
            re.fullmatch(f"0x0*{chip:x}", flags["IDF_FIRMWARE_CHIP_ID"].lower()) is not None)


def verify_app_image(build, flags, fast_nud):
    """Match the unsigned IDF image to the ELF used for symbol checks."""
    image = (build / "open_br_ping.bin").read_bytes()
    # ESP image header (24), first segment header (8), esp_app_desc_t
    # (256). The ELF SHA-256 field starts at byte 144 of the descriptor.
    desc = image[32:288]
    if (len(image) < 320 or image[0] != 0xe9 or image[23] != 1 or
            int.from_bytes(image[28:32], "little") < 256 or
            int.from_bytes(desc[:4], "little") != 0xabcd5432):
        raise SystemExit("Missing ESP-IDF application descriptor or image digest")
    if hashlib.sha256(image[:-32]).digest() != image[-32:]:
        raise SystemExit("Application image digest mismatch")
    digest = hashlib.sha256((build / "open_br_ping.elf").read_bytes()).digest()
    if desc[144:176] != digest:
        raise SystemExit("Application binary and verified ELF do not match")
    if not matches_board(image, flags):
        raise SystemExit("Application image target mismatch")
    check_fast_nud(image, fast_nud)
    return digest.hex()


def parse_uart_status(line, flags):
    expected = (flags["IDF_TARGET"].strip('"'), flags["LAB_RCP_UART"], flags["LAB_RCP_RX"],
                flags["LAB_RCP_TX"], flags["LAB_RCP_BAUD"])
    match = re.fullmatch(r"host=(\S+) uart=([0-9]+) rx=([0-9]+) tx=([0-9]+) baud=([0-9]+) "
                         r"role=(\S+) channel=([0-9]{1,3}) rcp=(.+)", line)
    if not match or match.groups()[:5] != expected:
        raise ValueError("mismatched UART/host")
    return match[6], int(match[7]), match[8].strip()


def parse_usb_status(line, flags):
    expected = (flags["IDF_TARGET"].strip('"'), format(int(flags["P4_ZBT2_USB_VID"], 0), "04x"),
                format(int(flags["P4_ZBT2_USB_PID"], 0), "04x"), flags["P4_ZBT2_BAUDRATE"])
    match = re.fullmatch(r"host=(\S+) usb_cdc=([0-9a-f]{4}):([0-9a-f]{4}) baud=([0-9]+) "
                         r"role=(\S+) channel=([0-9]{1,3}) rcp=(.+)", line)
    if not match or match.groups()[:4] != expected:
        raise ValueError("mismatched USB/host")
    return match[5], int(match[6]), match[7].strip()


def verify_status(path, flags, digest):
    """Match every raw lab status pair without echoing serial log contents."""
    pending = False
    pairs = 0
    with path.open(errors="replace") as log:
        for number, line in enumerate(log, 1):
            line = line.strip()
            for marker in ("app_elf_sha256=", "host="):
                if marker in line and (not line.startswith(marker) or line.count(marker) != 1):
                    raise SystemExit(f"Ambiguous status record at line {number}")
            if line.startswith("app_elf_sha256="):
                if pending or line != f"app_elf_sha256={digest}":
                    raise SystemExit(f"Unexpected or unpaired ELF digest at status line {number}")
                pending = True
            elif line.startswith("host="):
                try:
                    if not pending:
                        raise ValueError("missing digest")
                    if flags["IDF_TARGET"] == '"esp32p4"':
                        parse_usb_status(line, flags)
                    else:
                        parse_uart_status(line, flags)
                except ValueError:
                    raise SystemExit(f"Missing digest or mismatched transport/host at status line {number}") from None
                pending = False
                pairs += 1
    if pending or not pairs:
        raise SystemExit("Incomplete lab status capture")
    return pairs


def verify_uart_profile(profile, flags, required):
    driver = "CH390" if profile.stem == "mp10" else "W5500"
    choice = "ETHERNET_SPI_DEV0_" + driver
    fields = {
        choice,
        "ESPTOOLPY_FLASHSIZE", "IDF_TARGET", "LAB_RCP_UART", "LAB_RCP_RX", "LAB_RCP_TX", "LAB_RCP_BAUD",
        "ETHERNET_SPI_HOST", "ETHERNET_SPI_CLOCK_MHZ", "ETHERNET_SPI_PHY_ADDR0",
        "ETHERNET_SPI_SCLK_GPIO", "ETHERNET_SPI_MOSI_GPIO", "ETHERNET_SPI_MISO_GPIO",
        "ETHERNET_SPI_CS0_GPIO", "ETHERNET_SPI_INT0_GPIO", "ETHERNET_SPI_PHY_RST0_GPIO",
    }
    usb_pins = {'"esp32c3"': (18, 19), '"esp32s3"': (19, 20)}
    if flags.get("IDF_TARGET") not in usb_pins:
        raise SystemExit("Define USB Serial/JTAG pins for this target before verifying the profile")
    pins = dict.fromkeys(usb_pins[flags["IDF_TARGET"]], "USB Serial/JTAG")
    disabled = {"OPENTHREAD_RX_ON_WHEN_IDLE"} if driver == "CH390" else set()
    if driver == "CH390" and (disabled & flags.keys() or "OPENTHREAD_CSL_ENABLE" in flags):
        raise SystemExit("Unsupported MP10 receive capabilities")
    for line in profile.read_text().splitlines():
        if not line.startswith("CONFIG_"):
            continue
        name, sep, value = line[7:].partition("=")
        if not sep or not value:
            raise SystemExit(f"Malformed setting {name} in {profile}")
        if name == "ESPTOOLPY_FLASHSIZE":
            raise SystemExit("Use the 8MB or 16MB flash size choice in the board profile")
        if name in ("ESPTOOLPY_FLASHSIZE_8MB", "ESPTOOLPY_FLASHSIZE_16MB") and value == "y":
            name, value = "ESPTOOLPY_FLASHSIZE", '"' + name.split("_")[-1] + '"'
        if name in disabled and value == "n":
            disabled.remove(name)
            continue
        if name == choice:
            if value != "y":
                raise SystemExit("Expected enabled Ethernet driver")
            value = "1"
        if name not in fields or name in required:
            raise SystemExit(f"Unknown or repeated setting {name} in {profile}")
        required[name] = value
    if missing := (fields - required.keys()) | disabled:
        raise SystemExit(f"Missing settings in {profile}: {sorted(missing)}")
    if flags["IDF_TARGET"] != required["IDF_TARGET"]:
        raise SystemExit(f'Unexpected IDF_TARGET = {flags["IDF_TARGET"]} (expected {required["IDF_TARGET"]})')
    uart = required["LAB_RCP_UART"]
    if not re.fullmatch(r"0|[1-9][0-9]*", uart):
        raise SystemExit(f"Invalid UART {uart}")
    if not flags.get("SOC_UART_HP_NUM", "").isdigit() or int(flags["SOC_UART_HP_NUM"]) < 1:
        raise SystemExit("Missing or invalid SOC_UART_HP_NUM")
    if int(uart) >= int(flags["SOC_UART_HP_NUM"]):
        raise SystemExit(f"Invalid UART {uart} for {flags['IDF_TARGET']}")
    # Mirror the LAB_RCP_BAUD range in main/Kconfig.projbuild.
    baud = required["LAB_RCP_BAUD"]
    if not re.fullmatch(r"[1-9][0-9]{3,6}", baud) or not 9600 <= int(baud) <= 5000000:
        raise SystemExit(f"Invalid RCP baud rate {baud}")
    if not flags.get("SOC_GPIO_PIN_COUNT", "").isdigit():
        raise SystemExit("Missing or invalid SOC_GPIO_PIN_COUNT")
    for name, value in required.items():
        if name.endswith("_GPIO") or name in ("LAB_RCP_RX", "LAB_RCP_TX"):
            if not re.fullmatch(r"-?[0-9]+", value):
                raise SystemExit(f"Invalid GPIO {value} for {name}")
            pin = int(value)
            if pin == -1 and name in ("ETHERNET_SPI_INT0_GPIO", "ETHERNET_SPI_PHY_RST0_GPIO"):
                continue
            if (not 0 <= pin < int(flags["SOC_GPIO_PIN_COUNT"]) or
                    (flags["IDF_TARGET"] == '"esp32s3"' and 22 <= pin <= 25)):
                raise SystemExit(f"Invalid GPIO {pin} for {name}")
            if pin in pins:
                raise SystemExit(f"GPIO {value} shared by {pins[pin]} and {name}")
            pins[pin] = name


def compilation_sources(database, filenames):
    # A command argument or an object name can also contain the adapter name.
    # Check the actual source field against this build's generated file.
    try:
        rows = json.loads(database)
    except ValueError as exc:
        raise SystemExit("Invalid compilation database") from exc
    if not isinstance(rows, list):
        raise SystemExit("Invalid compilation database")
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("file"), str) or not row["file"]:
            raise SystemExit("Invalid compilation database entry")
        source = Path(row["file"])
        if source.name not in filenames:
            continue
        if not source.is_absolute():
            directory = row.get("directory")
            if not isinstance(directory, str) or not Path(directory).is_absolute():
                raise SystemExit("Invalid compilation directory")
            source = Path(directory) / source
        yield source


def verify_spinel_adapter(build, database, board):
    adapters = list(compilation_sources(database, {"mp10_radio_spinel.cpp", "esp_openthread_radio_spinel.cpp"}))
    expected = build.resolve() / ("mp10_radio_spinel.cpp" if board == "mp10" else "esp_openthread_radio_spinel.cpp")
    if (len(adapters) != 1 or adapters[0].is_symlink() or adapters[0].resolve() != expected or
            expected.is_symlink() or not expected.is_file()):
        raise SystemExit(f"Expected {board} Spinel adapter exactly once in this build")


SPLIT_MDNS_SHA256 = "9a8743b11a364c60a863024353205bb7f8d7833f617eb74771537738c8e0b507"
ECHO_REPLY_SHA256 = "5d0f2cc451ced9a0d6c87ba2ed62d95b01df88958c4336a9996509d636feb591"
ECHO_QUEUE_SHA256 = "eb435f1560f8e9b1cc855d822abfcab027001d4302afcae45c2db0411479209e"
FRAG_TIMEOUT_SHA256 = "4adaa719f3fc55c14c0a20603dd289d78c6e4e8ab5ef6eaaaa5315e2a7b3b74b"
FIRST_RA_SHA256 = "c22ccb3cfc4d2f2811ac7ed06162b4f8319c641c64ea80f185f5791772e427d7"
PRIOR_RA_MODULE = "618173c85b914dceac753cf449d321ed3bf49e30e09fa7f9f75170bacc2491d7"
PRIOR_RA_SHA256 = "1b2584839561e69c838c067ef8f8f612deabd663a29b3cb1446181e85ede06a0"


def _btmf_project_uses(root, module):
    # Historical fleets retain their own source checkout. Never infer the
    # policy from the presence of an output that could itself be missing.
    project = root / "boards/btmf.cmake"
    return (root == Path(__file__).resolve().parents[1] or (root / "boards" / module).is_file()
            or (project.is_file() and module in project.read_text()))


def first_ra_project(root):
    return _btmf_project_uses(root, "first_ra.cmake")


def echo_reply_project(root):
    return _btmf_project_uses(root, "echo_reply.cmake")


def echo_queue_project(root):
    return _btmf_project_uses(root, "echo_queue.cmake")


def frag_timeout_project(root):
    return _btmf_project_uses(root, "frag_timeouts.cmake")


def verify_frag_timeout(build, database, nm, btmf):
    generated = build.resolve() / "frag_timeouts.cpp"
    test_units = {"wired_mesh_forwarder.cpp", "nexus_fragment.hpp", "fragment_fault.hpp",
                  "fragment_loss.hpp", "wired_echo.hpp"}
    sources = list(compilation_sources(database, test_units | {generated.name, "mesh_forwarder.cpp"}))
    if any(source.name in test_units for source in sources) or re.search(
            r"\b(?:fragmentTrace\b|FragmentTrace::|FragmentFault::|FragmentLoss\(|WiredHost::|WiredEcho\()", nm):
        raise SystemExit("Unexpected Nexus fragment test code in firmware")
    hooks = {name: re.findall(rf"(?m)^[0-9a-fA-F]+[ \t]+(\w)[ \t]+{name}$", nm)
             for name in ("lab_frag_timeout_record", "lab_frag_timeout_print")}
    detected = any(hooks.values()) or any(source.name == generated.name for source in sources)
    if not btmf:
        if detected:
            raise SystemExit("Unexpected fragment timeout hook in non-BTMF image")
        return
    if not detected and not frag_timeout_project(generated.parent.parent):
        return
    if (len(sources) != 1 or sources[0].is_symlink() or sources[0].resolve() != generated
            or generated.is_symlink() or not generated.is_file()):
        raise SystemExit("Expected only this build's fragment timeout source exactly once")
    if hashlib.sha256(generated.read_bytes()).hexdigest() != FRAG_TIMEOUT_SHA256:
        raise SystemExit("Unexpected fragment timeout source digest")
    for name, kinds in hooks.items():
        if kinds != ["T"]:
            raise SystemExit(f"Expected global {name} function")
    print("PASS  OpenThread fragment timeout hooks linked")


def verify_echo_queue(build, database, nm, btmf):
    generated = build.resolve() / "echo_queue_glue.c"
    test_units = {"esp_echo_queue.c", "esp_echo_glue.inc", "host_echo_lwip.c"}
    sources = list(compilation_sources(database, test_units | {generated.name, "esp_openthread_netif_glue.c"}))
    if any(source.name in test_units for source in sources) or re.search(
            r"\b(?:echo_queue_(?:start|push|push_sized|depth|wakes|drain|force_wake)|host_echo_lwip|"
            r"wired_peer_(?:start|echo|finish))\b", nm):
        raise SystemExit("Unexpected Nexus ESP echo queue test code in firmware")
    hooks = {name: re.findall(rf"(?m)^[0-9a-fA-F]+[ \t]+(\w)[ \t]+{name}$", nm)
             for name in ("lab_echo_queue_record", "lab_echo_queue_print")}
    detected = any(hooks.values()) or any(source.name == generated.name for source in sources)
    if not btmf:
        if detected:
            raise SystemExit("Unexpected echo queue hook in non-BTMF image")
        return
    if not detected and not echo_queue_project(generated.parent.parent):
        return
    if (len(sources) != 1 or sources[0].is_symlink() or sources[0].resolve() != generated
            or generated.is_symlink() or not generated.is_file()):
        raise SystemExit("Expected only this build's echo queue source exactly once")
    if hashlib.sha256(generated.read_bytes()).hexdigest() != ECHO_QUEUE_SHA256:
        raise SystemExit("Unexpected echo queue source digest")
    for name, kinds in hooks.items():
        if kinds != ["T"]:
            raise SystemExit(f"Expected global {name} function")
    print("PASS  ESP netif echo queue hooks linked")


def verify_echo_reply(build, database, nm, btmf):
    generated = build.resolve() / "echo_reply.cpp"
    test_units = {"test_echo_reply.cpp", "nexus_reply.cpp", "echo_metrics.cpp"}
    sources = list(compilation_sources(database, test_units | {generated.name, "icmp6.cpp"}))
    if any(source.name in test_units for source in sources) or re.search(
            r"\b(?:intervalReply\b|IntervalReply::|lab_test_echo_\w+)", nm):
        raise SystemExit("Unexpected Nexus echo test code in firmware")
    hook = re.findall(r"(?m)^[0-9a-fA-F]+[ \t]+(\w)[ \t]+lab_echo_outcome$", nm)
    detected = hook or any(source.name == generated.name for source in sources)
    if not btmf:
        if detected:
            raise SystemExit("Unexpected echo reply hook in non-BTMF image")
        return
    if not detected and not echo_reply_project(generated.parent.parent):
        return
    if (len(sources) != 1 or sources[0].is_symlink() or sources[0].resolve() != generated
            or generated.is_symlink() or not generated.is_file()):
        raise SystemExit("Expected only this build's echo reply source exactly once")
    if hashlib.sha256(generated.read_bytes()).hexdigest() != ECHO_REPLY_SHA256:
        raise SystemExit("Unexpected echo reply source digest")
    if hook != ["T"]:
        raise SystemExit("Expected global lab_echo_outcome function")
    print("PASS  Echo reply outcome hook linked")


def verify_first_ra(build, database, nm, btmf):
    generated = build.resolve() / "first_ra.cpp"
    # The Nexus harness injects send failures and supplies a mock readiness
    # hook. Neither belongs in firmware, including pre-gate images.
    test_units = {"test_first_ra.cpp", "stop_path.cpp"}
    sources = list(compilation_sources(database, test_units | {generated.name, "routing_manager.cpp"}))
    if any(source.name in test_units for source in sources) or re.search(r"\blab_test_ra_(?:fail|drop|defer)\b", nm):
        raise SystemExit("Unexpected Nexus RA test code in firmware")
    hooks = {name: re.findall(rf"(?m)^[0-9a-fA-F]+[ \t]+(\w)[ \t]+{name}$", nm)
             for name in ("lab_initial_ra_ready", "lab_initial_ra_unconfirmed", "lab_initial_ra_reset",
                          "lab_initial_ra_defer")}
    detected = any(hooks.values()) or any(source.name == generated.name for source in sources)
    if not btmf:
        if detected:
            raise SystemExit("Unexpected initial RA gate in non-BTMF image")
        return
    if not detected and not first_ra_project(generated.parent.parent):
        return
    if (len(sources) != 1 or sources[0].is_symlink() or sources[0].resolve() != generated
            or generated.is_symlink() or not generated.is_file()):
        raise SystemExit("Expected only this build's initial RA source exactly once")
    # Historical builds must retain the matching generator and symbol set.
    module = generated.parent.parent / "boards/first_ra.cmake"
    prior = (module.is_file() and not module.is_symlink() and
             hashlib.sha256(module.read_bytes()).hexdigest() == PRIOR_RA_MODULE)
    if prior and hooks.pop("lab_initial_ra_defer"):
        raise SystemExit("Unexpected installation notification in prior initial RA build")
    if hashlib.sha256(generated.read_bytes()).hexdigest() != (PRIOR_RA_SHA256 if prior else FIRST_RA_SHA256):
        raise SystemExit("Unexpected initial RA source digest")
    for name, definitions in hooks.items():
        if definitions != ["T"]:
            raise SystemExit(f"Expected global {name} function")
    print("PASS  Initial RA gate linked")


def verify_split_mdns(build, database):
    generated = build.resolve() / "split_mdns.cpp"
    sources = list(compilation_sources(database, {generated.name, "mdns.cpp"}))
    if (len(sources) != 1 or sources[0].is_symlink() or sources[0].resolve() != generated
            or generated.is_symlink() or not generated.is_file()):
        raise SystemExit("Expected only this build's split mDNS source exactly once")
    if hashlib.sha256(generated.read_bytes()).hexdigest() != SPLIT_MDNS_SHA256:
        raise SystemExit("Unexpected split mDNS source digest")


def verify_split_browse(build, database, *, p4=False):
    generated = build.resolve() / "split_dnssd.cpp"
    sources = list(compilation_sources(database, {generated.name, "dnssd_server.cpp"}))
    if (len(sources) != 1 or sources[0].is_symlink() or sources[0].resolve() != generated
            or generated.is_symlink() or not generated.is_file()):
        raise SystemExit("Expected only this build's split DNS-SD responder exactly once")

    # Match the insertion points in boards/split_browse.cmake. An old copy
    # of the stock responder under the generated filename must fail too.
    code = generated.read_text()
    hooks = ('#include "net/dnssd_server.hpp"\n#include <openthread/mdns.h>',
             'RegisterLogModule("DnssdServer");\n#include "split_browse.h"',
             '#include "split_begin.h"\n    switch (response.ResolveBySrp())',
             'VerifyOrExit(!mMessage.IsNull());\n    #include "split_send.h"',
             '#include "split_direct.h"\n        mDiscoveryProxy.Resolve(*query, info);',
             '#include "split_finish.h"\n    response.SetResponseCode(aResponseCode);',
             'const bool nativeAction = aInfo.mAction != kNoAction;\n    mDiscoveryProxy.CancelAction(aQuery, aInfo);',
             'if (canAnswer && info.mAction == kNoAction && !SplitOwns(query))',
             'if (mQueryUnsubscribe.IsSet() && !nativeAction && !SplitOwns(aQuery))')
    headers = ["split_browse.h", "split_begin.h", "split_send.h", "split_direct.h", "split_finish.h"]
    includes = re.findall(r'^[ \t]*#[ \t]*include[ \t]*[<"](split_\w+\.h)[>"]', code, re.M)
    if (includes != headers or
            any(len(re.findall(r"^[ \t]*" + re.escape(hook) + r"$", code, re.M)) != 1 for hook in hooks)):
        raise SystemExit("Missing or unexpected split DNS-SD responder hooks")
    # Quoted includes search the generated source's directory before main/.
    if any((generated.parent / name).exists() for name in headers):
        raise SystemExit("Unexpected local split DNS-SD header in build directory")
    if p4:
        main = Path(__file__).resolve().parents[1] / "main"
        staged = build.resolve().with_name(build.name + "-project") / "main"
        for name in headers:
            path = staged / name
            if path.resolve() != path or not path.is_file() or path.read_bytes() != (main / name).read_bytes():
                raise SystemExit(f"Missing or stale P4 split DNS-SD header {name}")


def verify_restart_object(build, nm, component, source, symbol):
    # Check direct imports on the reset path. Other objects still log.
    objects = list((build / "esp-idf" / component).rglob(source + ".obj"))
    if (len(objects) != 1 or objects[0].resolve() != build.resolve() / objects[0].relative_to(build)
            or not objects[0].is_file()):
        raise SystemExit(f"Expected one {source} object")
    symbols = subprocess.check_output([nm, objects[0]], text=True)
    if not re.search(rf"(?m)^\S+\s+T {symbol}$", symbols):
        raise SystemExit(f"Missing {symbol} in {source}")
    imports = set(re.findall(r"(?m)^\s*U (\S+)$", symbols))
    if "esp_restart" not in imports or any(name.startswith("esp_log") or
            name in ("printf", "vprintf", "puts", "fprintf", "fwrite") for name in imports):
        raise SystemExit(f"{source} requires restart without console logging")


def verify_watchdog_transport(build, nm):
    verify_restart_object(build, nm, "esp_thread_usb_rcp", "usb_rcp_transport.c", "usb_rcp_supervise")


def verify_usb_recovery(cache, names):
    mode = cache.get("LAB_USB_RECOVERY", "OFF").upper()
    if mode not in ("ON", "OFF"):
        raise SystemExit("Invalid LAB_USB_RECOVERY setting")
    combined = cache.get("LAB_OTA_RECOVERY", "OFF")
    if combined not in ("ON", "OFF"):
        raise SystemExit("Invalid LAB_OTA_RECOVERY setting")
    ota = cache.get("LAB_OTA", "OFF").upper()
    trial = {"trial_usb_restart_allowed", "lab_usb_trial_ready"}
    if combined == "ON":
        if mode != "ON" or ota != "ON":
            raise SystemExit("LAB_OTA_RECOVERY requires both LAB_USB_RECOVERY and LAB_OTA")
    elif trial & names:
        raise SystemExit("Unexpected OTA USB recovery hook outside combined profile")
    hooks = {"lab_usb_on_failure", "lab_usb_reset_failed", "usb_watch", "lab_usb_available",
             "lab_usb_incompatible", "lab_usb_receive", "lab_usb_startup_exit",
             "usb_update", "usb_process", "lab_usb_tx", "lab_usb_rx", "lab_usb_notice_begin", "lab_usb_notice_seen"}
    if mode == "OFF":
        if hooks & names:
            raise SystemExit("Unexpected USB recovery hook in standard image")
        return
    other = ("LAB_FAST_NUD", "LAB_SRP", "LAB_SRP_MDNS", "LAB_BBR", "LAB_BTMF")
    if (cache.get("LAB_BOARD") != "p4" or ota != combined or
            any(cache.get(key, "OFF").upper() != "OFF" for key in other)):
        raise SystemExit("LAB_USB_RECOVERY requires the isolated P4 factory or explicit OTA recovery profile")
    if combined == "ON":
        hooks.update(trial)
    required = hooks | {"otExitSetHandler", "usb_rcp_supervise", "usb_rcp_recover", "otPlatRadioGetTransmitPower",
                        "esp_openthread_platform_workflow_register",
                        "esp_openthread_register_rcp_failure_handler",
                        "esp_openthread_set_compatibility_error_callback",
                        "esp_openthread_set_coprocessor_reset_failure_callback"}
    if required - names:
        raise SystemExit("Missing USB recovery symbols " + ", ".join(sorted(required - names)))
    print("PASS  Experimental P4 USB recovery hook linked" + (" with OTA rollback" if combined == "ON" else ""))


def verify_btmf(build, database, names, mode, bbr, *, p4=False, fleet_root=None):
    if mode not in ("ON", "OFF"):
        raise SystemExit("Invalid LAB_BTMF setting")
    forwarding = {"lab_group_control", "group_forward", "lab_group_enqueue", "lab_group_drain",
                  "lab_group_preflight", "lab_btmf_standby", "lab_btmf_role_changed",
                  "lab_group_token", "lab_btmf_primary", "listener_snapshot_prepare", "mcast_decide"}
    if mode == "OFF":
        if forwarding.intersection(names) or any(name.startswith(("lab_btmf_", "otPlatUdp")) for name in names):
            raise SystemExit("Unexpected Backbone TMF transport in non-BTMF image")
        return
    if bbr != "ON":
        raise SystemExit("LAB_BTMF requires LAB_BBR")
    required = forwarding | {"lab_btmf_start", "lab_btmf_stop", "lab_btmf_status", "lab_btmf_poll",
                "otPlatUdpSocket", "otPlatUdpClose", "otPlatUdpBind", "otPlatUdpBindToNetif",
                "otPlatUdpSend", "otPlatUdpJoinMulticastGroup", "otPlatUdpLeaveMulticastGroup"}
    if missing := required - names:
        raise SystemExit(f"Missing Backbone TMF transport symbols: {sorted(missing)}")

    # boards/btmf.cmake must replace both stock implementations exactly once.
    source = Path(__file__).resolve().parents[1] / "main" / "btmf.c"
    if p4:
        # The USB project has its own component manifest and staged main sources.
        project = build.resolve().with_name(build.name + "-project")
        staged = project / "main" / "btmf.c"
        if (staged.resolve() != staged or not staged.is_file() or
                staged.read_bytes() != source.read_bytes()):
            raise SystemExit("Missing or stale P4 Backbone TMF transport source")
        source = staged
    elif fleet_root is not None:
        # Retained UART builds name the owning checkout's implementation.
        # Only accept an exact copy beside this fleet's build directories.
        retained = fleet_root.resolve() / "main" / "btmf.c"
        if (build.resolve().parent != fleet_root.resolve() or retained.resolve() != retained or
                not retained.is_file() or retained.read_bytes() != source.read_bytes()):
            raise SystemExit("Missing or stale fleet Backbone TMF transport source")
        source = retained
    expected = {build.resolve() / "btmf_udp6.cpp", source}
    filenames = {"btmf_udp6.cpp", "btmf.c", "udp6.cpp", "esp_openthread_udp.c"}
    sources = list(compilation_sources(database, filenames))
    if (len(sources) != len(expected) or any(source.is_symlink() for source in sources) or
            {source.resolve() for source in sources} != expected or
            any(path.is_symlink() or not path.is_file() for path in expected)):
        raise SystemExit("Expected only this build's Backbone TMF transport sources, exactly once each")
    print("PASS  Isolated Backbone TMF transport linked")


def verify_board_flags(board, flags):
    """Check the resolved radio and Ethernet settings against this checkout's board definition."""
    if not re.fullmatch(r"[a-z0-9_-]+", board or ""):
        raise SystemExit("Missing or unknown LAB_BOARD. Rebuild with tools/build.sh")
    profile = Path(__file__).resolve().parents[1] / "boards" / f"{board}.defaults"
    p4 = board == "p4"
    if p4:
        profile = profile.parents[1] / "experiments/p4-router/p4.defaults"
    if not profile.is_file():
        raise SystemExit("Missing or unknown LAB_BOARD. Rebuild with tools/build.sh")
    # main.c selects the custom USB path whenever CUSTOM is enabled,
    # even if a contradictory header also claims UART support.
    other_radio = "OPENTHREAD_RADIO_SPINEL_UART" if p4 else "OPENTHREAD_RADIO_SPINEL_CUSTOM"
    if flags.get(other_radio, "0") != "0":
        raise SystemExit(f"Conflicting Spinel transport {other_radio}")
    required = {}
    driver = None
    if p4:
        required.update(IDF_TARGET='"esp32p4"', ESPTOOLPY_FLASHSIZE='"16MB"',
                        P4_ZBT2_USB_VID="0x303a", P4_ZBT2_USB_PID="0x831a",
                        P4_ZBT2_CDC_INTERFACE=0, P4_ZBT2_BAUDRATE=460800)
        for line in profile.read_text().splitlines():
            if not line.startswith("CONFIG_"):
                continue
            key, value = line[7:].split("=", 1)
            if value == "n":
                if key in flags:
                    raise SystemExit(f"Unexpected P4 option {key}")
            else:
                required[key] = "1" if value == "y" else value
    else:
        required.update(ESP_CONSOLE_USB_SERIAL_JTAG=1, OPENTHREAD_RADIO_SPINEL_UART=1,
                        ETH_USE_SPI_ETHERNET=1, ETHERNET_SPI_SUPPORT=1)
        driver = "CH390" if board == "mp10" else "W5500"
        required["ETHERNET_SPI_USE_" + driver] = 1
        required["ETHERNET_SPI_DEV1_NONE"] = 1
        if driver == "W5500":
            required["OPENTHREAD_RX_ON_WHEN_IDLE"] = 1
        allowed = {"ETHERNET_SPI_DEV0_" + driver, "ETHERNET_SPI_USE_" + driver,
                   "ETHERNET_SPI_DEV1_NONE", "ETHERNET_SPI_DEV0_ID"}
        if any(k.startswith(("ETHERNET_SPI_DEV0_", "ETHERNET_SPI_DEV1_", "ETHERNET_SPI_USE_"))
               and v != "0" and k not in allowed for k, v in flags.items()):
            raise SystemExit("Conflicting Ethernet driver")
        verify_uart_profile(profile, flags, required)
    for name, value in required.items():
        if flags.get(name) != str(value):
            raise SystemExit(f"Unexpected {name} = {flags.get(name)} (expected {value})")
    return driver


def verify(build, status_log=None, *, fleet_root=None, require_follow=False, require_srp_interpose=False,
           require_mdns_interpose=False):
    cache = dict(re.findall(r"^(\w+):\w+=(.*)$", (build / "CMakeCache.txt").read_text(), re.M))
    board = cache.get("LAB_BOARD")
    p4 = board == "p4"
    flags = read_flags(build)
    driver = verify_board_flags(board, flags)
    required = {
        "OPENTHREAD_FTD": 1, "OPENTHREAD_PLATFORM_NETIF": 1,
        "OPENTHREAD_CLI": 1,
        "LWIP_IPV6_NUM_ADDRESSES": 12, "LWIP_IPV6_FORWARD": 1, "LWIP_HOOK_IP6_ROUTE_CUSTOM": 1,
        "LWIP_HOOK_IP6_INPUT_CUSTOM": 1,
        "LWIP_FORCE_ROUTER_FORWARDING": 1,
    }
    for name, value in required.items():
        if flags.get(name) != str(value):
            raise SystemExit(f"Unexpected {name} = {flags.get(name)} (expected {value})")
    if "OPENTHREAD_BORDER_ROUTER" in flags or "AUTO_UPDATE_RCP" in flags:
        raise SystemExit("Vendor BR or radio updater enabled")

    for filename in ["open_br_ping.map", "build.ninja"]:
        if "libopenthread_br.a" in (build / filename).read_text():
            raise SystemExit(f"Vendor BR archive in {filename}")
    if not cache.get("CMAKE_NM"):
        raise SystemExit("Missing CMAKE_NM in the build cache")
    nm = subprocess.check_output(
        [cache["CMAKE_NM"], "--defined-only", "--demangle", build / "open_br_ping.elf"], text=True)
    names = {line.split()[-1] for line in nm.splitlines() if line.strip()}
    verify_usb_recovery(cache, names)
    if cache.get("LAB_USB_RECOVERY", "OFF").upper() == "ON":
        verify_watchdog_transport(build, cache["CMAKE_NM"])
    required_funcs = {"lab_spinel_metrics", "lab_restart_queries", "otBorderRouterRemoveOnMeshPrefix", "otBorderRouterRemoveRoute",
                      "otBorderRouterAddRoute", "otBorderRouterAddOnMeshPrefix",
                      "otBorderRouterRegister", "lwip_hook_ip6_route",
                      "lwip_hook_ip6_input", "echo_route", "otIp6Send",
                      "otBorderRoutingInit", "otBorderRoutingSetEnabled", "mld6_joingroup_netif", "mld6_leavegroup_netif",
                      "otBorderRoutingGetFavoredOmrPrefix", "otBorderRoutingGetFavoredOnLinkPrefix",
                      "otPlatInfraIfSendIcmp6Nd", "otPlatInfraIfRecvIcmp6Nd",
                      "otPlatInfraIfStateChanged", "otPlatInfraIfHasAddress"}
    if p4:
        required_funcs.update({"usb_rcp_start", "usb_rcp_wait_ready", "usb_rcp_get_stats", "usb_rcp_transport_rx",
                               "usb_rcp_transport_tx", "esp_openthread_transport_notify_host_rx",
                               "esp_eth_phy_new_ip101", "cdc_acm_host_install"})
    commands = (build / "compile_commands.json").read_text()
    if "esp_openthread_ncp.cpp" in commands:
        raise SystemExit("Unexpected radio-only NCP implementation in host build")
    verify_spinel_adapter(build, commands, board)
    if not p4:
        required_funcs.update({"lab_uart_reset_failed", "lab_uart_incompatible", "lab_uart_startup_exit", "otExitSetHandler",
                               "esp_openthread_set_compatibility_error_callback",
                               "esp_openthread_set_coprocessor_reset_failure_callback"})
        if any(symbol.startswith("usb_rcp_") for symbol in names):
            raise SystemExit("Unexpected USB RCP implementation in UART image")
        other = "w5500" if driver == "CH390" else "ch390"
        for prefix in ("esp_eth_mac_new_", "esp_eth_phy_new_"):
            required_funcs.add(prefix + driver.lower())
            if prefix + other in names:
                raise SystemExit("Conflicting Ethernet driver symbol " + prefix + other)
    if missing := required_funcs - names:
        raise SystemExit(f"Missing functions: {sorted(missing)}")
    if "ot::AddressResolver::RestartAddressQueries()" not in names:
        raise SystemExit("Missing pinned OpenThread AddressResolver::RestartAddressQueries()")
    if "RoutingManager::SendRouterAdvertisement(" not in nm:
        raise SystemExit("Missing upstream router advertisement code")
    if "esp_openthread_border_router_init" in names:
        raise SystemExit("Unexpected ESP BR entry point")
    layout, usage = verify_layout(build, cache, flags, names)
    if layout == "ota":
        verify_restart_object(build, cache["CMAKE_NM"], "app_update", "esp_ota_ops.c",
                              "esp_ota_mark_app_invalid_rollback_and_reboot")
    if not p4 and layout == "ota":
        missing = {"trial_uart_restart_allowed", "trial_uart_fault"} - names
        if missing:
            raise SystemExit(f"Missing UART trial restart gate: {sorted(missing)}")
    mode = cache.get("LAB_SRP", "OFF").upper()
    srp = mode in ("ON", "1", "TRUE", "YES", "Y")
    if not srp and mode not in ("OFF", "0", "FALSE", "NO", "N"):
        raise SystemExit(f"Invalid LAB_SRP setting {mode!r}")
    server = {"otDnssdGetCounters", "lab_srp_start", "lab_srp_stop", "lab_srp_status", "infra_srp_on",
              "otSrpServerSetEnabled", "otSrpServerIsAutoEnableMode", "otSrpServerGetNextHost"}
    mdns_mode = cache.get("LAB_SRP_MDNS", "OFF").upper()
    if mdns_mode not in ("ON", "OFF"):
        raise SystemExit(f"Invalid LAB_SRP_MDNS setting {mdns_mode!r}")
    proxy = "ot::Srp::AdvertisingProxy::" in nm
    discovery = "ot::Dns::ServiceDiscovery::Server::DiscoveryProxy::" in nm
    binding = {"otPlatMdnsSendMulticast", "otPlatMdnsSendUnicast", "otPlatMdnsSetListeningEnabled",
               "lab_srp_mdns_stop", "lab_srp_mdns_status", "lab_mdns_lwip_poll", "lab_mdns_lwip_bind",
               "infra_mdns_on", "infra_mdns_off", "lab_srp_mdns_active", "lab_mld_control", "lab_mdns_resolve", "mld_process_packet"}
    bbr = cache.get("LAB_BBR", "OFF").upper()
    monitor = {"lab_mld_session", "lab_mld_post", "lab_mld_service", "bbr_capture",
               "listener_exchange_post", "listener_exchange_take", "listener_snapshot_service",
               "otBackboneRouterMulticastListenerGetNext", "otBackboneRouterGetState"}
    if bbr not in ("ON", "OFF"):
        raise SystemExit("Invalid LAB_BBR setting")
    if bbr == "ON":
        if mdns_mode != "ON" or not monitor <= names:
            raise SystemExit(f"Expected BBR observation with mDNS, missing {sorted(monitor - names)}")
        if cache.get("LAB_BTMF", "OFF").upper() == "OFF" and "listener_snapshot_prepare" in names:
            raise SystemExit("Unexpected multicast packet preparation in passive BBR image")
        print("PASS  BBR listener observation and TCP/IP snapshot handoff linked")
    elif monitor.intersection(names):
        raise SystemExit("Unexpected BBR observation in non-BBR image")
    verify_btmf(build, commands, names, cache.get("LAB_BTMF", "OFF").upper(), bbr, p4=p4, fleet_root=fleet_root)
    verify_first_ra(build, commands, nm, cache.get("LAB_BTMF", "OFF").upper() == "ON")
    verify_echo_reply(build, commands, nm, cache.get("LAB_BTMF", "OFF").upper() == "ON")
    verify_echo_queue(build, commands, nm, cache.get("LAB_BTMF", "OFF").upper() == "ON")
    verify_frag_timeout(build, commands, nm, cache.get("LAB_BTMF", "OFF").upper() == "ON")
    if mdns_mode == "ON":
        if not srp or not proxy or not binding <= names:
            raise SystemExit(f"Expected SRP advertising proxy and native mDNS, missing {sorted(binding - names)}")
        if not discovery:
            raise SystemExit("Missing DNS-SD discovery proxy")
        if flags.get("LWIP_NETIF_LOOPBACK") != "1":
            raise SystemExit("Native mDNS requires CONFIG_LWIP_NETIF_LOOPBACK")
        verify_split_browse(build, commands, p4=p4)
        verify_split_mdns(build, commands)
        print("PASS  Native mDNS, SRP advertising proxy and DNS-SD discovery proxy linked")
    elif proxy or binding.intersection(names):
        raise SystemExit("Unexpected SRP advertising proxy")
    elif discovery:
        raise SystemExit("Unexpected DNS-SD discovery proxy")
    if srp:
        if layout != "factory" or not server <= names:
            raise SystemExit(f"Expected factory SRP build, missing symbols {sorted(server - names)}")
        print("PASS  Thread-local SRP server linked with DNS-SD counters")
    elif server.intersection(names):
        raise SystemExit("Unexpected SRP server in standard build")
    fast_nud = cache.get("LAB_FAST_NUD", "OFF")
    elf_digest = verify_app_image(build, flags, fast_nud)
    if require_srp_interpose or require_mdns_interpose:
        # The linker resolves __real_ calls to the plain public API names.
        # Require global code definitions, not data or local lookalikes.
        setters = {"otSrpServerSetEnabled", "otSrpServerSetAutoEnableMode"}
        required = setters | {"__wrap_" + name for name in setters}
        functions = set(re.findall(r"(?m)^[0-9a-fA-F]+[ \t]+T[ \t]+(\w+)$", nm))
        if not srp or not required <= functions:
            raise SystemExit(f"Expected SRP interposition, missing {sorted(required - functions)}")
        print("PASS  SRP enable and auto-enable wrappers and public APIs linked")
        if require_mdns_interpose:
            if mdns_mode != "ON":
                raise SystemExit("mDNS interposition requires LAB_SRP_MDNS=ON")
            required = {"otMdnsSetAutoEnableMode", "__wrap_otMdnsSetAutoEnableMode"}
            if not required <= functions:
                raise SystemExit(f"Expected mDNS interposition, missing {sorted(required - functions)}")
            print("PASS  mDNS auto-enable wrapper and public API linked")
    if require_follow:
        # Older retained mDNS builds remain usable for the explicit-start
        # controls. A follow trial needs the added CLI and socket safeguards.
        required = {"infra_mdns_follow", "infra_mdns_follow_status", "lab_mdns_lwip_can_follow",
                    "lab_srp_idle", "lab_srp_mdns_idle", "lab_mdns_lwip_released"}
        if mdns_mode != "ON" or not required <= names:
            raise SystemExit(f"Expected mDNS follow support, missing {sorted(required - names)}")
        app = (build / "open_br_ping.bin").read_bytes()
        if any(marker not in app for marker in (b"srp mdns on/require/follow/off", b"mdns_follow=1 pending=%d",
                                                b"stops=%u released=%d")):
            raise SystemExit("Missing mDNS follow command help or status in application")
        print("PASS  mDNS follow command, status and socket checks linked")
    if fast_nud == "ON":
        print("Experimental RA reachable time enabled. Use an isolated LAN only.")
    if status_log is not None:
        pairs = verify_status(status_log, flags, elf_digest)
        print(f"PASS  {pairs} lab status record(s) match the verified ELF, target and transport settings")
    print(f"board={board} app_elf_sha256={elf_digest}")
    link = "USB Spinel + IP101" if p4 else f"UART Spinel + {driver}"
    print(f"PASS  {flags['IDF_TARGET']} + {link}, no libopenthread_br.a, OT routing manager and lwIP hooks linked")
    print(f"PASS  {layout} layout, {usage}")
    files = ["bootloader/bootloader.bin", "partition_table/partition-table.bin", "open_br_ping.bin"]
    if layout == "ota":
        files.insert(2, "ota_data_initial.bin")
    for path in files:
        data = (build / path).read_bytes()
        print(hashlib.sha256(data).hexdigest(), len(data), path)
    return elf_digest


def verify_partition_settings(layout, component, config):
    csv = '"partitions-ota.csv"' if layout == "ota" else '"partitions.csv"'
    if "BOOTLOADER_APP_ANTI_ROLLBACK" in config:
        raise SystemExit(f"Unexpected eFuse anti-rollback in {component}")
    if (config.get("PARTITION_TABLE_FILENAME") != csv or
            config.get("PARTITION_TABLE_CUSTOM_FILENAME") != csv or
            config.get("PARTITION_TABLE_OFFSET") != "0x8000" or
            config.get("PARTITION_TABLE_MD5") != "1" or config.get("PARTITION_TABLE_CUSTOM") != "1"):
        raise SystemExit(f"Unexpected {component} partition table settings for {layout}")


def verify_settings(layout, flags, boot, names):
    for component, config in (("application", flags), ("bootloader", boot)):
        if flags.get("IDF_TARGET") == '"esp32p4"':
            expected = {
                "ESP32P4_SELECTS_REV_LESS_V3": "1", "ESP32P4_REV_MIN_0": "1",
                "ESP32P4_REV_MIN_FULL": "0", "ESP_REV_MIN_FULL": "0",
                "ESP32P4_REV_MAX_FULL": "199", "ESP_REV_MAX_FULL": "199",
                "BOOTLOADER_OFFSET_IN_FLASH": "0x2000", "ESP_ROM_BOOTLOADER_OFFSET_FLASH": "0x2000",
                "ESPTOOLPY_FLASHMODE": '"dio"', "ESPTOOLPY_FLASHFREQ": '"40m"',
            }
            for key, value in expected.items():
                if config.get(key) != value:
                    raise SystemExit(f"Pre-v3 P4 {component} requires {key}={value}")
        verify_partition_settings(layout, component, config)
        if layout == "ota" and "BOOTLOADER_COMPILE_TIME_DATE" in config:
            raise SystemExit(f"OTA {component} must disable the bootloader timestamp")
        if layout == "ota" and (config.get("BOOTLOADER_APP_ROLLBACK") != "1" or
                                config.get("BOOTLOADER_APP_ROLLBACK_CONFIRM_BY_APP") != "1" or
                                "BOOTLOADER_APP_ROLLBACK_CONFIRM_ON_STARTUP" in config):
            raise SystemExit(f"OTA {component} needs rollback with application confirmation")
        if layout == "ota" and (config.get("BOOTLOADER_WDT_ENABLE") != "1" or
                                config.get("BOOTLOADER_WDT_TIME_MS") != "9000" or
                                "BOOTLOADER_WDT_DISABLE_IN_USER_CODE" in config):
            raise SystemExit(f"Unexpected {component} boot watchdog settings")
    if layout == "ota":
        # Preserve the pinned lab timings even when a cached sdkconfig wins
        # over defaults. A watchdog that merely exists can still fire too late.
        for key, value in {"ESP_TASK_WDT_TIMEOUT_S": "5", "ESP_INT_WDT_TIMEOUT_MS": "300",
                           "ESP_SYSTEM_PANIC_REBOOT_DELAY_SECONDS": "0"}.items():
            if flags.get(key) != value:
                raise SystemExit(f"OTA recovery requires {key}={value}")
        watchdog = {"ESP_INT_WDT", "ESP_TASK_WDT_EN", "ESP_TASK_WDT_INIT", "ESP_TASK_WDT_PANIC",
                    "ESP_TASK_WDT_CHECK_IDLE_TASK_CPU0", "ESP_SYSTEM_PANIC_PRINT_REBOOT"}
        cores = flags.get("FREERTOS_NUMBER_OF_CORES")
        if (cores not in ("1", "2") or
                flags.get("FREERTOS_UNICORE") != ("1" if cores == "1" else None) or
                (flags.get("IDF_TARGET") == '"esp32c3"' and cores != "1")):
            raise SystemExit("OTA recovery requires consistent FreeRTOS core settings")
        if cores == "2":
            watchdog.update({"ESP_TASK_WDT_CHECK_IDLE_TASK_CPU1", "ESP_INT_WDT_CHECK_CPU1"})
        for key in sorted(watchdog):
            if flags.get(key) != "1":
                raise SystemExit(f"OTA recovery requires {key}")
    startup = {"esp_ota_auto_confirm_include", "_esysev_PRE_APP_MAIN_esp_ota_auto_confirm"}
    if layout == "ota" and startup.intersection(names):
        raise SystemExit("Unexpected pre-app OTA confirmation")
    if layout == "factory" and {"trial_begin", "trial_finish", "trial_checkpoint"}.intersection(names):
        raise SystemExit("Unexpected OTA trial in factory image")
    hooks = {"trial_begin", "trial_finish", "trial_checkpoint", "otPlatRadioGetTransmitPower",
             "esp_timer_start_once_at", "esp_ota_mark_app_valid_cancel_rollback",
             "esp_ota_mark_app_invalid_rollback_and_reboot"}
    if flags.get("IDF_TARGET") == '"esp32p4"':
        # The transport itself can reference the getter even without a
        # checkpoint. Require the pinned build's trial helpers as well.
        hooks.update({"usb_rcp_get_link_state", "transport_ready", "trial_radio_ready"})
    if layout == "ota" and not hooks <= names:
        raise SystemExit(f"Missing application rollback confirmation symbols: {sorted(hooks - names)}")


def verify_layout(build, cache, flags, names):
    """Check the generated partition table, rollback settings and flash file list."""
    mode = cache.get("LAB_OTA", "OFF").upper()
    ota = mode in ("ON", "1", "TRUE", "YES", "Y")
    if not ota and mode not in ("OFF", "0", "FALSE", "NO", "N"):
        raise SystemExit(f"Invalid LAB_OTA setting {mode!r}")
    layout = "ota" if ota else "factory"
    boot = read_flags(build / "bootloader")
    verify_settings(layout, flags, boot, names)
    for key in ("IDF_TARGET", "ESPTOOLPY_FLASHSIZE", "IDF_FIRMWARE_CHIP_ID"):
        if key not in flags or boot.get(key) != flags[key]:
            raise SystemExit(f"Bootloader and application disagree on {key}")
    manifest = json.loads((build / "flasher_args.json").read_text())
    if manifest.get("extra_esptool_args", {}).get("chip") != flags["IDF_TARGET"].strip('"'):
        raise SystemExit("Flasher chip does not match the board target")
    boot_image = (build / "bootloader/bootloader.bin").read_bytes()
    # The first segment starts with the pinned 80-byte esp_bootloader_desc_t.
    # A checksummed application for the same board is not a bootloader.
    if (len(boot_image) < 32 + 80 + 32 or boot_image[0] != 0xe9 or boot_image[23] != 1 or
            not 80 <= int.from_bytes(boot_image[28:32], "little") <= len(boot_image) - 64 or
            boot_image[32] != 0x50 or
            not matches_board(boot_image, flags) or
            hashlib.sha256(boot_image[:-32]).digest() != boot_image[-32:]):
        raise SystemExit("Invalid bootloader image, target or digest")
    # Pinned esp_bootloader_desc_t.date_time occupies bytes 40..63.
    if layout == "ota" and any(boot_image[32 + 40:32 + 64]):
        raise SystemExit("Unexpected OTA bootloader timestamp in binary")
    flash_size = int(flags["ESPTOOLPY_FLASHSIZE"].strip('"').removesuffix("MB")) << 20
    app_size = (build / "open_br_ping.bin").stat().st_size
    try:
        p4 = flags["IDF_TARGET"] == '"esp32p4"'
        slot = check(parse((build / "partition_table/partition-table.bin").read_bytes()), layout, flash_size,
                     app_size, len(boot_image), boot_offset=0x2000 if p4 else 0)
        check_flash_plan(manifest, (build / "flash_args").read_text(), layout, "open_br_ping.bin", flash_size, p4=p4)
    except LayoutError as e:
        raise SystemExit(str(e))
    if ota and (build / "ota_data_initial.bin").read_bytes() != b"\xff" * 0x2000:
        raise SystemExit("Initial otadata is not erased")
    return layout, f"{app_size * 100 // slot}% of {slot >> 20}MB app slot, br_lab unchanged"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path, nargs="?", default=Path("build-s3"))
    parser.add_argument("--status-log", type=Path, help="check saved raw lab status output offline")
    parser.add_argument("--require-follow", action="store_true",
                        help="require the opt-in SRP and mDNS recovery command and socket checks")
    parser.add_argument("--require-srp-interpose", action="store_true",
                        help="require both SRP control wrappers and their public OpenThread API functions")
    parser.add_argument("--require-mdns-interpose", action="store_true",
                        help="require native mDNS, the SRP and mDNS control wrappers and their public APIs")
    args = parser.parse_args(argv)
    try:
        verify(args.build, args.status_log, require_follow=args.require_follow,
               require_srp_interpose=args.require_srp_interpose,
               require_mdns_interpose=args.require_mdns_interpose)
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
