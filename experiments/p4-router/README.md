# Waveshare ESP32-P4-Module-DEV-KIT with a USB Thread RCP

This experimental OpenBR factory profile targets **pre-3.0 P4 silicon,
16 MB flash and IP101GRI Ethernet**. It uses the public
[USB CDC-ACM component](https://github.com/romanstanek/esp-thread-usb-rcp)
pinned by Git commit in `idf_component.yml`. It has a dedicated component
lock and build directory. No KinCony checkout is required.

From the repository root with the pinned ESP-IDF environment active, run
`tools/build-p4-usb.sh`. The first build fetches the dependency through
HTTPS. The script verifies the image, USB callbacks, PHY, routing hooks,
partition layout and absence of the vendor border-router archive. It never
flashes a device.

**Build evidence only.** The router image and standalone USB probe have
different layouts. Neither should be written over an existing router
without a separate attended backup and partition review. The host waits
for the radio before starting OpenThread. No CDC reconnect or supervisory
restart hooks are enabled in this OpenBR experiment. Do not infer physical
radio traffic, recovery, or network interoperability from a passing build.

## Bench setup

- With Ethernet on the left, the ZBT-2 uses the adjacent lower Type-A
  socket, port 1, with the jumper set to HOST. Ports 2–4 use the CH334
  hub and are outside this test. See the [Waveshare port photo](https://docs.waveshare.com/assets/images/ESP32-P4-USB-6848eed08e2e1a2477a910ccc822e6c4.webp).
- The application console is UART0 at 115200 on the UART Type-C connector.
  Native USB-C provides a separate programming path. The Mac does not
  enumerate a radio attached to the P4.
- The [board guide](https://www.waveshare.com/wiki/ESP32-P4-Module-DEV-KIT-StartPage)
  and board defaults use IP101GRI RMII, MDC 31, MDIO 52, reset 51
  and external clock input 50. The existing W5500 router profiles do not
  describe this interface. Use an isolated network.

The reference device uses USB 303a:831a, interface 0 at 460800 baud,
8N1. DTR and RTS are asserted without bootloader pulses. Disable Espressif's
optional RX-on-idle capability for this MG24 profile. The
[standalone USB probe](https://github.com/romanstanek/esp-thread-usb-rcp/tree/main/examples/p4-usb)
can check descriptors on a dedicated test board.

For physical qualification first identify the host revision and confirm
the existing radio firmware. Verify the reported RCP version, idle startup,
Ethernet link and independent Thread peer traffic before routing tests.
