# Portable OpenThread Border Router for ESP32

Lab firmware that routes IPv6 between Ethernet and a Thread network on
ESP32 host boards. It builds upstream OpenThread, ESP-IDF and lwIP from
source and does not use Espressif's precompiled `libopenthread_br.a`.
The host talks to a separate Thread radio co-processor over Spinel.

**This is experimental lab firmware.** Run it on an isolated Ethernet
link with spare devices. It sends router advertisements in automatic mode
and has no update transport, no NAT64 and no production recovery story.
The [roadmap](ROADMAP.md) lists what has been shown on hardware and what
has not.

## What it does

- Starts Ethernet and an OpenThread full Thread device, with a USB console
  for the `lab` and `ot` commands.
- **Automatic mode** (`lab auto`) runs OpenThread's routing manager: router
  advertisements and neighbor discovery on Ethernet, an off-mesh-routable
  prefix and routes in Thread Network Data.
- **Manual mode** (`lab publish`) is a fixed-address baseline with one
  Ethernet /64 and one Thread /64 and no router advertisements.
- Forwards through lwIP with a deny-by-default filter. Out of the box only
  ICMPv6 echo from the Ethernet side to Thread, and its replies, pass.
  Everything else is an explicit, session-scoped grant from the console.
- Carries a Thread SRP server, Ethernet mDNS with the SRP advertising
  proxy and DNS-SD discovery proxy, MLD listener tracking, and a Backbone
  Router transport for forwarding one multicast group. All of these start
  off and are switched on from the console.
- Optional dual-slot layout with rollback of an unconfirmed image.

## Boards

| Board | Host and wiring | Status |
| --- | --- | --- |
| `s3` (default) | ESP Thread BR-Zigbee GW (ESP32-S3, 8 MB) with the GW_SUB W5500 board and its ESP32-H2 UART radio | Reference bench |
| `waveshare` | Waveshare ESP32-S3 Ethernet (16 MB), W5500, UART ESP32-H2 radio | Bench tested as second router |
| `mp10` | SONOFF Dongle-MP10: ESP32-S3, CH390 Ethernet, TI CC2674P10 radio | Flashed and bench tested |
| `p4` | Waveshare ESP32-P4 module (pre-v3 silicon, 16 MB), IP101 Ethernet, USB radio | Flashed and boot tested |
| `c3` | ESP32-C3 with external W5500 and UART radio | Builds only, no hardware test |

The radio must already run compatible Spinel RCP firmware at 460800 baud.
This project builds host firmware only. Pin assignments are in
`boards/<board>.defaults` and, for P4, `experiments/p4-router/p4.defaults`.

## Quick start

```bash
# In a shell with the pinned ESP-IDF environment (see docs/building.md)
tools/build.sh s3            # build-s3/
tools/build.sh --ota s3      # build-ota-s3/, dual-slot layout
tools/build-p4-usb.sh        # build-p4/
```

Flashing is manual, over USB, with `idf.py -B <build dir> flash`. The
partition table replaces the board's existing layout, so back up the
whole flash first. Then follow the [operating guide](docs/operating.md).

## Documentation

- [Building and testing](docs/building.md): SDK revisions, build options,
  host tests and CI.
- [Operating guide](docs/operating.md): console commands, the two routing
  modes, what is forwarded, startup, recovery.
- [Roadmap](ROADMAP.md): milestones and open work.

## Repository layout

| Path | Contents |
| --- | --- |
| `main/` | Firmware: forwarding hooks and policy, routing worker, neighbor discovery, services, recovery |
| `boards/` | Board profiles and the CMake modules that patch pinned OpenThread sources at build time |
| `experiments/p4-router/` | P4 profile, component manifest and lock |
| `tools/` | Build, SDK check and image verification scripts, test runners, capture analysis used by the simulations |
| `tests/` | Host tests and OpenThread Nexus simulations that run the firmware sources |

Bench journals, trial procedures and the bench automation that used to
live here are in the Git history before the simplification commit.

## License

MIT. See [LICENSE](LICENSE).
