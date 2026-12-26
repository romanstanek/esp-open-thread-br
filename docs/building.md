# Building and testing

## SDK

Use Bash and a dedicated ESP-IDF checkout at these revisions.

| Dependency | Revision |
| --- | --- |
| ESP-IDF v6.2-beta1 | `9675f1c40ed1233502d2764767edf4537dec13e0` |
| OpenThread (overrides the IDF submodule) | `66adc00a6b3ec68a866a63d9b1cb6650a760ffdf` |
| esp-lwIP (as pinned by IDF) | `1fca0d20768f2339815dbf90dc07532fd630fe17` |
| Ethernet components | Locked in `dependencies*.lock` |

```bash
repo="$PWD"
git clone --recursive --branch v6.2-beta1 https://github.com/espressif/esp-idf.git ../open-br-idf
cd ../open-br-idf
git -C components/openthread/openthread fetch origin 66adc00a6b3ec68a866a63d9b1cb6650a760ffdf
git -C components/openthread/openthread checkout --detach 66adc00a6b3ec68a866a63d9b1cb6650a760ffdf
git -C components/openthread/openthread submodule update --init --recursive
git apply "$repo/tools/idf62-host.patch"
./install.sh esp32s3,esp32c3,esp32p4
source ./export.sh
cd "$repo"
```

`tools/idf62-host.patch` adapts the IDF host port to the newer OpenThread
return values. An IDF warning about the OpenThread submodule revision is
expected. For an existing offline bundle with `esp-idf/` and `toolchain/`,
set `LAB` to its directory and source `tools/lab-env.sh` instead.

## Firmware

```bash
tools/build.sh [--ota] [--diag] [board]       # s3 (default), waveshare, mp10, c3
tools/build-p4-usb.sh [--ota] [--diag] [--usb-recovery]
```

Every board gets one image that contains the whole router. The options
only choose what surrounds it.

| Option | Effect | Build directory |
| --- | --- | --- |
| none | Single factory application slot | `build-<board>`, `build-p4` |
| `--ota` | Two application slots with rollback of an unconfirmed image | `build-ota-<board>`, `build-p4-ota` |
| `--diag` | Adds the bench recorders: the packet trace commands, `lab echoqueue` and `lab fragtimeouts` | `-diag` in the directory name |
| `--usb-recovery` | P4 only: USB radio restart supervisor | `-recovery` in the directory name |

The scripts never flash a device. Each one runs three checks around the
build.

1. `tools/check-sdk.sh` refuses an SDK whose ESP-IDF, OpenThread or lwIP
   revision differs from the pins, or that has unexpected local changes.
2. The CMake modules in `boards/` patch a few pinned OpenThread and ESP
   netif sources at build time. Each checks the SHA-256 of its input and
   fails if a replacement no longer matches. Review them when the SDK
   moves.
3. `tools/verify.py <build dir>` checks the result: board and Ethernet
   settings, partition layout and rollback settings, that the vendor
   border router archive is absent, that the patched sources were compiled
   exactly once, and that the routing, service and recovery symbols are
   linked. It prints `app_elf_sha256`, which `lab status` on the board
   repeats, so a running board can be matched to a build.

ESP-IDF keeps the generated `sdkconfig` in the build directory. If the
build script reports changed settings, move that file aside and rebuild.
The UART boards share `managed_components`, so `tools/build.sh` queues
concurrent builds. P4 builds in its own staged project tree,
`build-p4*-project`.

Flash with `idf.py -B <build dir> -p <port> flash` after backing up the
board. Both layouts keep `nvs`, `phy_init` and the Thread dataset
partition `br_lab` at the same offsets, so changing layout does not move
stored data.

### Adding a UART board

Copy a profile to `boards/<name>.defaults`, set the IDF target, flash
size and wiring, install the matching toolchain and run
`tools/build.sh <name>`. The verifier checks the UART port and baud rate
against the target, and the compiler checks GPIO capability. Check the
module schematic for flash, PSRAM and strapping pins yourself.

## Host tests

The tests compile the firmware sources against the pinned lwIP and
OpenThread on the build machine. They need native C and C++ compilers,
CMake, Ninja, Python 3, zlib headers and `IDF_PATH`. A full ESP-IDF
install is not required: `.github/workflows/host-tests.yml` shows the
sparse checkout that is enough.

| Command | Covers | Time |
| --- | --- | --- |
| `tools/test.sh --core` | Policy, forwarding hooks on real lwIP, routing worker, storage, OTA trial, health, build tooling | Minutes |
| `tools/test.sh --ot-fast` | OpenThread simulations: routing, SRP, discovery, Backbone Router, multicast | About 15 minutes |
| `tools/test-matter.sh` | Virtual Matter controller against the packet filter (Node.js 26) | Minutes |
| `tools/test-return-path.sh [--radio-only]` | Two-router Nexus simulations of handoff, renumbering and return paths | Long |
| `tools/test-srp-retry.sh`, `tools/test-matter-nexus.sh` | SRP handoff and Matter over simulated Thread | Long |

`tools/test.sh` without arguments runs the first two and the TREL
return-path simulations.

## CI

| Workflow | When | Runs |
| --- | --- | --- |
| Firmware builds | Push and pull request | Builds and verifies every board: factory, `--ota` and `--diag` |
| Host tests | Push and pull request | `--core`, `--ot-fast` and the Matter test |
| Nightly simulations | Nightly | The long Nexus simulations |
