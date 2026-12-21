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

**Experimental firmware.** The router image and standalone USB probe have
different layouts. Neither should be written over an existing router
without a separate attended backup and partition review. The host waits
for the radio before starting OpenThread. No CDC reconnect or supervisory
restart hooks are enabled in this OpenBR experiment. Do not infer physical
radio traffic, recovery, or network interoperability from a passing build.

## Bench setup

- With Ethernet on the left, the ZBT-2 uses the adjacent lower Type-A
  socket, port 1, with the jumper set to HOST. Ports 2–4 use the CH334
  hub and are outside this test. See the [Waveshare port photo](https://docs.waveshare.com/assets/images/ESP32-P4-USB-6848eed08e2e1a2477a910ccc822e6c4.webp).
- Use the native USB-C port for programming and the interactive USB
  Serial/JTAG console at 115200. The separate UART Type-C port was used
  by the earlier UART console build. The Mac does not enumerate the
  radio attached to the P4. Opening the native port can reset the host.
  Keep one console session open through the test.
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

## Attended check on December 21, 2026

A revision 1.0 P4 with 16 MB flash was backed up and verified before
changing layouts. All three written regions passed readback verification.
The native USB console reported application ELF SHA-256
`51100bf35b9fe322b9e450ab136fd2ecaa5d64673e3e57eb3f865436e5c6307e`.

- The ZBT-2 identified as 303a:831a with SL-OPENTHREAD 2.7.2.0 at
  460800 baud. A new isolated OpenBR-Lab dataset reached leader on
  channel 25. Manual publication added the Thread prefix
  `fd5a:33b4:1701:2::/64` and external route `fd5a:33b4:1701:1::/64`.
- IP101 negotiated 100 Mbps full duplex. Mac-to-P4 link-local IPv6
  returned 4/5 replies starting immediately after link-up (sequence 0
  missing), then 10/10 with 1232-byte echo payloads and 20/20 with
  standard payloads. The initial loss has no confirmed cause.
- Stopping Thread before withdrawal completed produced a deferred
  withdrawal warning. There were no other nodes on this test dataset.
  After USB reset the host retained the network name and channel,
  reported Thread disabled and forwarding off, and answered neither of
  two wired probes while idle.

These checks stop at the P4. They do not establish forwarding to a
Thread peer, automatic routing, USB hotplug recovery or failover.
