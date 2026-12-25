# Waveshare ESP32-P4-Module-DEV-KIT with a USB Thread radio

This profile targets **pre-3.0 P4 silicon, 16 MB flash and IP101GRI
Ethernet**. The radio is a USB CDC-ACM Spinel co-processor, driven by the
public [USB transport component](https://github.com/romanstanek/esp-thread-usb-rcp),
which `idf_component.yml` pins by Git commit. The profile has its own
component lock and build directories.

## Build

From the repository root, with the pinned ESP-IDF environment active:

```bash
tools/build-p4-usb.sh [--ota] [--diag] [--usb-recovery]
```

The options are described in [Building and testing](../../docs/building.md).
The first build fetches the transport over HTTPS. The script checks the
transport revision and source before building, then checks the installed
component against the lock and runs `tools/verify.py` on the image. It
never flashes a device.

To recheck an existing installation offline:

```bash
python3 tools/p4_transport.py build-p4-project/managed_components/esp_thread_usb_rcp
```

This verifies the target, manifest hash, dependency records, Ethernet
version pins and transport contents, and rejects local overrides. It does
not inspect the connected radio.

To match a running board to a build, save the output of `lab status` and
run `python3 tools/verify.py build-p4 --status-log <file>`.

## Wiring

- Ethernet is IP101GRI over RMII: MDC 31, MDIO 52, reset 51, external
  clock input 50. See `p4.defaults`.
- The radio goes in the Type-A socket next to Ethernet (port 1), with the
  jumper set to HOST. The reference radio enumerates as USB 303a:831a,
  interface 0, at 460800 baud.
- Use the native USB-C port for flashing and the console. Opening it can
  reset the host, so keep one console session open during a test.

## USB link

`lab usb` reads the transport state without taking the OpenThread lock:
the current link and halt state, then counters since boot. Compare
`reopens` with `restore_requests`. Neither proves that Spinel recovered,
so also check the radio version, Thread role and fresh peer replies.

Images built with `--usb-recovery` add a supervisor for a lost USB
link. Forwarding grants are invalidated, the OpenThread owner reopens the
device and resets the radio stack, and forwarding stays closed until the
radio answers again. Recovery is bounded to three episodes in a rolling
24 hours per boot, each with up to five open attempts. If it does not
succeed, the owner parks and a restart deadline takes over. The detailed
design notes and bench history are in the Git history of this file.
