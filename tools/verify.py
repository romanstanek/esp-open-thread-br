"""Check the actual S3 build, not just sdkconfig.defaults."""
import hashlib
import re
import subprocess
import sys
from pathlib import Path


def verify(build):
    header = (build / "config/sdkconfig.h").read_text()
    flags = dict(re.findall(r'^#define CONFIG_(\w+) (.+)$', header, re.M))
    required = {
        "IDF_TARGET_ESP32S3": 1, "ESPTOOLPY_FLASHSIZE_8MB": 1,
        "ESP_CONSOLE_USB_SERIAL_JTAG": 1,
        "OPENTHREAD_FTD": 1, "OPENTHREAD_PLATFORM_NETIF": 1,
        "OPENTHREAD_RADIO_SPINEL_UART": 1, "OPENTHREAD_CLI": 1,
        "LWIP_IPV6_FORWARD": 1, "LWIP_HOOK_IP6_ROUTE_CUSTOM": 1,
        "LWIP_HOOK_IP6_INPUT_CUSTOM": 1,
        "ETHERNET_SPI_DEV0_W5500": 1, "ETHERNET_SPI_HOST": 2,
        "ETHERNET_SPI_SCLK_GPIO": 21, "ETHERNET_SPI_MOSI_GPIO": 45,
        "ETHERNET_SPI_MISO_GPIO": 38, "ETHERNET_SPI_CLOCK_MHZ": 36,
        "ETHERNET_SPI_CS0_GPIO": 41, "ETHERNET_SPI_INT0_GPIO": 39,
        "ETHERNET_SPI_PHY_RST0_GPIO": 40, "ETHERNET_SPI_PHY_ADDR0": 1,
    }
    for name, value in required.items():
        if flags.get(name) != str(value):
            raise SystemExit(f"Unexpected {name} = {flags.get(name)} (expected {value})")
    if "OPENTHREAD_BORDER_ROUTER" in flags or "AUTO_UPDATE_RCP" in flags:
        raise SystemExit("Vendor BR or radio updater enabled")

    for filename in ["open_br_ping.map", "build.ninja"]:
        if "libopenthread_br.a" in (build / filename).read_text():
            raise SystemExit(f"Vendor BR archive in {filename}")
    nm = subprocess.check_output(
        ["xtensa-esp32s3-elf-nm", "--defined-only", build / "open_br_ping.elf"], text=True)
    names = {line.split()[-1] for line in nm.splitlines() if line.strip()}
    required_funcs = {"otBorderRouterAddRoute", "otBorderRouterAddOnMeshPrefix",
                      "otBorderRouterRegister", "lwip_hook_ip6_route",
                      "lwip_hook_ip6_input", "echo_route", "otIp6Send"}
    if missing := required_funcs - names:
        raise SystemExit(f"Missing functions: {sorted(missing)}")
    if "esp_openthread_border_router_init" in names:
        raise SystemExit("Unexpected ESP BR entry point")
    print("PASS  Espressif S3/H2 + W5500, no libopenthread_br.a, OT routes and lwIP hooks linked")
    for path in ["bootloader/bootloader.bin", "partition_table/partition-table.bin", "open_br_ping.bin"]:
        data = (build / path).read_bytes()
        print(hashlib.sha256(data).hexdigest(), len(data), path)


if __name__ == "__main__":
    verify(Path(sys.argv[1] if len(sys.argv) > 1 else "build-s3"))
