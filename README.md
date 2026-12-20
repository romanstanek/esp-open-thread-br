# Portable OpenThread Border Router for ESP32

This project aims to connect Ethernet and Thread networks over IPv6 across
multiple ESP32 host boards and compatible radios. It uses upstream
OpenThread, ESP-IDF and lwIP without Espressif's precompiled
`libopenthread_br.a` library. The first bench setup pairs an ESP32-S3
with a W5500 Ethernet controller and an ESP32-H2 running UART Spinel.

**Automatic IPv6 routing is experimental.** Run [the automatic route test](#automatic-route-test)
on an isolated link. The manual baseline is still available after a reboot.

**Milestone 1 is awaiting a physical peer ping.** The host tests exercise
both forwarding directions with a simulated peer. The remaining test is
an IPv6 echo round trip from a wired computer to a separate Thread device.

The [roadmap](ROADMAP.md) covers the next hardware test, automatic IPv6
routing, service discovery, Matter and recovery testing.

## Bench results on December 20, 2026

These results and hashes describe the original bench image. The revised
firmware still needs a physical test.

The spare 8 MB Espressif board booted `open_br_ping` version `0.1.0-lab`
at offset `0x20000`. The boot log's ELF digest prefix `88150c09d`
matches the verified build. The application image is 894,608 bytes with
SHA-256 `bcc24fe9e543ad92342f822b8eee63e5b8974a29af256f59bbcbcd717fd1d71e`.

| Check | Result |
| --- | --- |
| S3 host | ESP-IDF 6.2-beta1 with OpenThread `66adc00` |
| H2 radio | Existing UART Spinel firmware `9a97f6c5-8a6c3d6` responded |
| W5500 | 100 Mbps full duplex, `fd5a:33b4:1701:1::1/64` configured |
| Mac to S3 Ethernet link-local | 1/3 during startup, then 5/5 with 2.208 ms mean RTT |
| Thread | `OpenBR-Lab` on channel 20 reached leader |
| Thread Network Data | `fd5a:33b4:1701:2::/64` on-mesh and `fd5a:33b4:1701:1::/64` external |
| Transit | Awaiting independent peer. Baseline counters were zero in both directions. |

Reopening the console without toggling DTR/RTS preserved leadership,
the private dataset and `lab enabled=1`. A USB reset requires restarting
Thread and publishing again. Keep dataset exports and flash backups private.

## Board profiles

| Profile | Host and wiring | Evidence |
| --- | --- | --- |
| [s3](boards/s3.defaults) (default) | ESP32-S3 on ESP Thread BR-Zigbee GW with GW_SUB | Bench results above with an H2 RCP |
| [c3](boards/c3.defaults) | ESP32-C3 with external W5500 and UART RCP | Experimental build only, no hardware test |

Both profiles require 8 MB flash, USB Serial/JTAG and a radio configured
for 460800 baud, 8N1 without flow control. Cross host TX to radio RX and
host RX to radio TX. Confirm the Spinel firmware and board wiring before
use. A successful host build cannot establish radio compatibility.

The C3 profile proposes UART1 RX/TX on GPIO 0/1 and SPI2 (host index 1) at 20 MHz with
SCLK/MOSI/MISO on GPIO 4/6/5 and CS/interrupt/reset on GPIO 7/3/10.
Check your module's flash size and pin availability. The C3 profile
does not describe a specific commercial board.

### Reference bench hardware

Use the 8 MB **ESP Thread BR-Zigbee GW** with its **GW_SUB** W5500
daughterboard. Some early samples have 4 MB. The partition table requires
8 MB. The Waveshare S3 Ethernet board has different wiring.

| Connection | ESP32-S3 settings |
| --- | --- |
| H2 Spinel RCP | UART1, RX 17, TX 18, 460800 baud, 8N1 |
| W5500 | SPI3 (host index 2), 36 MHz, SCLK 21, MOSI 45, MISO 38 |
| W5500 control | CS 41, interrupt 39, reset 40, PHY address 1 |
| Console and host programming | S3 USB Serial/JTAG |

The H2 must already run compatible UART Spinel RCP firmware. This project
builds only host firmware. It does not program the RCP or control its reset/boot pins.
A separate Thread CLI device, such as a spare C6, is the ping destination.

## What this implements

The fixed addresses below apply to the manual baseline.

```text
Ethernet host                  ESP + W5500      RCP             Thread peer
fd5a:33b4:1701:1::2  ──────  …:1::1 / lwIP ── UART RCP ── RF ── …:2:<peer IID>
```

- [main.c](main/main.c) starts Ethernet and the ESP-IDF OpenThread FTD
  port. The USB command `lab publish` uses upstream OpenThread Network Data
  APIs to advertise a stable on-mesh SLAAC prefix and a specific Ethernet
  return route. It requires a leader named `OpenBR-Lab`.
- `lab auto` runs upstream OpenThread's routing manager. [CMake](CMakeLists.txt)
  adds its sources directly to the IDF OpenThread target and keeps the IDF
  vendor BR switch off. [infra.c](main/infra.c) joins the Ethernet all-routers
  group, delivers discovery messages to OpenThread and follows its favored
  on-link and off-mesh-routable (OMR) prefixes. [nd.c](main/nd.c) checks
  incoming ICMPv6 checksums and sends discovery traffic with hop limit 255.
- [forward.c](main/forward.c) supplies the IPv6 input and route hooks.
  lwIP decrements the hop limit and transmits via the selected interface.
  ESP-IDF's source-built OpenThread network interface handles transfer to and
  from OpenThread. The vendor BR option stays disabled.
- [policy.c](main/policy.c) allows only direct ICMPv6 echo requests from the
  designated Ethernet host in manual mode or the selected Ethernet /64
  in automatic mode to the Thread /64, plus replies in the reverse direction. Transit excludes extension headers, fragments and IPv6 packets
  over 1280 bytes. Local traffic and neighbor discovery stay with lwIP.
  This is a lab filter, with no session tracking.
- The automatic data path handles one pair of distinct /64s. It does not
  forward general application traffic or multicast. Service discovery,
  NAT64, Matter and production recovery remain outside this experiment.

## Build and verify

Use Bash and a dedicated ESP-IDF checkout. The tested S3 build used
the following revisions.

| Dependency | Revision |
| --- | --- |
| ESP-IDF v6.2-beta1 | `9675f1c40ed1233502d2764767edf4537dec13e0` |
| OpenThread override | `66adc00a6b3ec68a866a63d9b1cb6650a760ffdf` |
| esp-lwIP (as pinned by IDF) | `1fca0d20768f2339815dbf90dc07532fd630fe17` |
| Ethernet components | ethernet_init 1.5.0, w5500 2.0.1, wiznet_common 1.1.0 |

Start in the repository root. The patch adapts the IDF host port to updated
OpenThread return values. The H2 uses its existing firmware.

```bash
repo="$PWD"
git clone --recursive --branch v6.2-beta1 https://github.com/espressif/esp-idf.git ../open-br-idf
cd ../open-br-idf
git -C components/openthread/openthread fetch origin 66adc00a6b3ec68a866a63d9b1cb6650a760ffdf
git -C components/openthread/openthread checkout --detach 66adc00a6b3ec68a866a63d9b1cb6650a760ffdf
git apply "$repo/tools/idf62-host.patch"
./install.sh esp32s3,esp32c3
source ./export.sh
cd "$repo"
tools/test.sh
tools/test-routing.sh
tools/build.sh s3
tools/build.sh c3
```

An IDF submodule warning is expected for the deliberate OpenThread override.
The standalone setup recipe has not been exercised from a fresh clone.
The tested build used a prepared SDK. The host tests require a native C
compiler and the SDK's lwIP Unix port. The firmware build checks resolved
GPIOs, SDK settings, the Ninja build graph, linker map, and ELF symbols.
It prints SHA-256 hashes of the three host images. Run `tools/build.sh`
without arguments for the reference S3. Recheck an existing build with
`python3 tools/verify.py build-s3` or `python3 tools/verify.py build-c3`.

Board profiles supply wiring and serial settings on top of the shared
[sdkconfig defaults](sdkconfig.defaults). ESP-IDF retains the generated
sdkconfig across builds. If the build script reports stale settings, move
the generated sdkconfig aside and rebuild to apply the new defaults.

To add another UART/W5500 board, copy a profile to `boards/<name>.defaults`,
set its IDF target and wiring, install the matching toolchain and run
`tools/build.sh <name>`. Use lowercase letters, digits, underscores or
hyphens. Keep the generated dependency lock for each new target. Verify
the chip supports the selected UART, USB Serial/JTAG and all assigned
pins before testing on hardware.

## Automatic route test

Use a spare router, an independent Thread peer and an isolated wired link.
The board sends IPv6 router advertisements in this mode. Keep it off a
shared LAN. The host needs SLAAC and support for IPv6 Route Information
Options (RIOs). Use the [reference boot procedure](#1-start-the-s3) through
`ot state` and wait for the `OpenBR-Lab` leader. Skip `lab publish` and
all manual address and route commands. Connect Ethernet before starting
automatic routing. Reboot to change modes after a successful start.

1. Run `lab auto`, then check `lab status` and `ot netdata show`. Allow
   time for router discovery, prefix selection and duplicate address detection.
   Wait for `routes ready ethernet=… thread=…` and a rising ND sent count.
   `enabled=1` alone only means automatic routing was requested.
2. [Join the separate peer](#2-join-the-independent-thread-peer) using the
   private dataset. Choose its address under the **reported Thread /64**
   instead of the fixed example. Exclude the router's own `ot ipaddr` entries.
3. On macOS, set `IFACE` to the isolated interface and `PEER` to that address.
   Confirm the host has an address under the reported Ethernet /64 and the
   route uses the router's link-local gateway on that interface.

   ```bash
   ifconfig "${IFACE:?Set the dedicated interface}"
   route -n get -inet6 "${PEER:?Set the peer OMR address}"
   ping6 -n -c 5 "$PEER"
   ```

4. Check that the host received replies and both `lab stats` counters
   advanced. Inspect Router Advertisements for the Ethernet prefix and
   Thread RIO if the route is missing. ND counts measure local packet
   handling and cannot establish delivery.
5. Use `lab stop` with Ethernet connected to stop forwarding and request
   withdrawal. Check that the host loses the Thread route. Run `lab auto`
   again and repeat. Also test a cable disconnect and reconnect. A disconnected
   router cannot send withdrawals, so the host may retain a route until expiry.

Loss of leadership or a dataset change disables forwarding. Recheck the
mesh before restarting. The adapter samples Ethernet state at least every
500 ms under normal load and updates both prefixes on the lwIP thread.
Only direct ICMPv6 echo transit is enabled. The host tests exercise the
adapter's packet handling and policy, and `tools/test-routing.sh` runs the
upstream manager separately with simulated platform hooks. Neither test
proves physical interoperability.

## Physical ping test

These instructions apply to the S3/H2 reference bench.
Use an isolated Ethernet link and spare devices. Leave devices participating
in a soak alone. Keep a private recovery backup of the spare before writing.
All flashing is manual and attended over USB. The lab partition table
replaces the existing S3 boot layout and uses a dedicated `br_lab` NVS
partition at 0x500000. Do not use this image on the installed fleet.

### 1. Start the S3

Confirm the S3 USB port, the 8 MB flash size and the compatible H2 RCP.
After a successful build, the operator can run this command with `S3_PORT`
set to the verified host port. It writes the bootloader, partition table
and application at the offsets in `build-s3/flash_args`.

```bash
idf.py -B build-s3 -p "${S3_PORT:?Set the spare S3 USB port}" flash monitor
```

Check for `open-br>` and `Ethernet up, IPv6 link-local configured`.
Only a successful `lab publish` enables the fixed Ethernet address
`fd5a:33b4:1701:1::1/64` for the manual test.
On a fresh lab board, create a new random dataset once. Use a channel clear
of other bench traffic. The example uses channel 20.

```text
ot dataset init new
ot dataset networkname OpenBR-Lab
ot dataset channel 20
ot dataset commit active
ot ifconfig up
ot thread start
ot state
```

Wait for `leader`, then record `lab status` before publishing. It prints
the host target, UART wiring and speed, Thread role and channel, RCP version and
forwarding counters. The radio version comes from the Spinel handshake.
Use a physical peer ping to check that the radio still passes traffic.

```text
lab status
lab publish
ot netdata show
ot ipaddr
lab stats
```

Look for `fd5a:33b4:1701:2::/64` under Prefixes and
`fd5a:33b4:1701:1::/64` under Routes. On reboot reuse the saved lab dataset
with `ot ifconfig up` and `ot thread start`, then repeat `lab publish`.
Loss of leadership, a network name change or an active dataset change
disables forwarding. Check the lab network and repeat `lab publish` once
the router is leader again. Disabling forwarding does not withdraw Network
Data. Reboot before switching datasets.

### 2. Join the independent Thread peer

Transfer the lab dataset privately from `ot dataset active -x` on the S3.
It contains keys. Disable terminal logging for that step and keep the value
out of Git, test reports and chat. On a spare, idle Thread CLI device run
the following commands, omitting the leading `ot` on a bare OpenThread CLI.

```text
ot dataset set active <private-lab-dataset-hex>
ot ifconfig up
ot thread start
ot state
ot ipaddr
```

Wait for the peer to attach as child or router. Select its address under
`fd5a:33b4:1701:2::/64`. Verify the address is absent from the S3's own
`ot ipaddr` list. Mesh-local and link-local addresses are unsuitable.
Stop if the peer has no address in the advertised prefix.

### 3. Ping from the Ethernet computer

On macOS, use a dedicated wired interface. Set `IFACE` to its BSD name
and `PEER` to the address read from the peer. Check for existing addresses
and routes first. Only remove settings created for this test.

```bash
: "${IFACE:?Set the wired interface}" "${PEER:?Set the Thread peer IPv6 address}"
HOST=fd5a:33b4:1701:1::2
GW=fd5a:33b4:1701:1::1
sudo ifconfig "$IFACE" inet6 "$HOST" prefixlen 64 alias
# Wait for duplicate address detection to complete.
ping6 -n -S "$HOST" -c 3 "$GW"
sudo route -n add -inet6 -net fd5a:33b4:1701:2::/64 "$GW"
route -n get -inet6 "$PEER"
ping6 -n -S "$HOST" -c 5 "$PEER"
```

Verify the gateway and interface in the route output. The gateway ping
only tests Ethernet. Run `lab stats` on the S3 before and after the peer
ping. The counters measure packets admitted for forwarding. The filter
rejects transit if either link is down or the destination is an address
on the router's other interface. Check actual replies at the host.

**Pass condition** — receive an echo reply from the independent peer and
observe both counters advance. Record the firmware digest, peer address,
route output, packet loss and counter deltas. Aim for 5/5 replies. As a
negative control, stop Thread on the spare peer and confirm replies stop,
then restart the peer and retest. Remove only the temporary test settings.

```bash
sudo route -n delete -inet6 -net fd5a:33b4:1701:2::/64 "$GW"
sudo ifconfig "$IFACE" inet6 "$HOST" -alias
```

If requests stay at zero, check the source address, route, Ethernet link,
Thread interface and `lab publish`. If only requests increase, check
`ot netdata show` on the peer, its SLAAC address and radio connectivity.
If both increase without a reply at the host, inspect Ethernet neighbor
discovery and the host packet capture.
