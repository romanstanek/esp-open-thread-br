# Waveshare ESP32-P4-Module-DEV-KIT with a USB Thread RCP

This experimental OpenBR factory profile targets **pre-3.0 P4 silicon,
16 MB flash and IP101GRI Ethernet**. It uses the public
[USB CDC-ACM component](https://github.com/romanstanek/esp-thread-usb-rcp)
pinned by Git commit in `idf_component.yml`. It has a dedicated component
lock and build directory. No KinCony checkout is required.

From the repository root with the pinned ESP-IDF environment active, run
`tools/build-p4-usb.sh`. The first build fetches the dependency through
HTTPS. The script checks the transport revision and Git source before
building, then verifies both the cached component hash and a fresh hash
of the installed component against the lock. It checks the image, USB callbacks, PHY, routing hooks,
partition layout and absence of the vendor border-router archive. It never
flashes a device.

For the opt-in [SRP and mDNS experiment](../../docs/srp.md#discovery-with-automatic-routing),
run `tools/build-p4-usb.sh --mdns`. It uses `build-p4-mdns-project` and
`build-p4-mdns`, separate from the standard P4 project and image.
Both use the same factory partition layout and USB transport lock.
The mDNS profile has passed build and link checks only.

For the isolated [Backbone TMF experiment](../../docs/multicast.md#isolated-backbone-tmf-transport),
run `tools/build-p4-usb.sh --btmf`. This stages the same pinned UDP
adapter rules as the UART builds in `build-p4-btmf-project` and places
the factory image in `build-p4-btmf`. The verifier checks that the
staged Ethernet adapter matches the repository source. The profile
includes discovery and listener tracking. Starting the Backbone Router
role and forwarding one multicast group require separate explicit
commands. USB operation under multicast load still needs bench testing.

For an offline recheck of an existing installation, run
`python3 tools/p4_transport.py build-p4-router-project/managed_components/esp_thread_usb_rcp`
from the repository root with the pinned environment active. This verifies
the P4 target, manifest hash, direct dependency records, Ethernet version
pins and USB transport contents. It rejects local overrides, symlinks and
extra component files even in normally excluded directories. It does
not inspect the connected radio or verify installed Ethernet driver files.

Save a raw `lab status` privately after boot. Run
`python3 tools/verify.py build-p4-router --status-log private/p4.status`
to compare the running ELF digest, host target, configured USB VID/PID
and baud rate against the verified build. The VID/PID fields describe
the configured transport. Check actual radio readiness separately.

### USB recovery diagnostics

Once the console is running, use `lab usb` before and after a suspected
disconnect. It reads the transport directly without acquiring the
OpenThread lock. The first three fields describe the current link and
halt state. The remaining counters accumulate since boot. A disconnect
can race a snapshot, so repeat it if the state is changing. Compare
`reopens` with `restore_requests`. Neither proves that Spinel recovered.
Check the RCP version, Thread role, learned route and fresh peer replies
separately. This command cannot diagnose a radio missing before the
console starts.

### Opt-in USB recovery candidate

Run `tools/build-p4-usb.sh --usb-recovery` to stage
`build-p4-recovery-project` and verify `build-p4-recovery`. This is a
separate factory image. The default, mDNS and Backbone TMF images leave
these hooks off. Only this profile can restart the host after a prolonged
USB fault. Keep it off the running endurance bench.

After the first CDC connection, the firmware starts `usb_watch` and
registers both failure handlers before starting OpenThread. The initial
wait for the device is unchanged. On Spinel hardware reset fallback,
the owner invalidates forwarding grants, calls the pinned CDC recovery
routine and sends one HDLC stack reset for IID zero. OpenThread still
requires a reset notification and completes its own initialization or
property restoration. The transport specifically allows three recovery
episodes in a rolling 24-hour window per boot. Each has up to five open
attempts with delays of 1, 2, 4, 8 and 12 seconds plus device open time.

A lost link immediately blocks new transit at the lwIP input and route
hooks. The owner hook and independent one-second monitor invalidate
the route generation on a fault. A reopened link stays blocked until
the monitor can acquire the OT lock and recheck the USB state. This
allows normal routing qualification to proceed. Lock availability
alone cannot establish that a peer is reachable.

An idle unplug or a failed send may never reach the Spinel timeout
path. The monitor also samples the USB fault directly. Exhausted
retries, a failed reset write or a missing reset notification park the
owner. The supervisor restarts the host after 900 seconds of persistent
failure or unavailable samples. A busy lock counts as an unavailable
sample. A healthy idle link needs no Thread attachment. The extra
`lab usb` line reports recovery episodes and the scheduled restart time
in milliseconds since boot, with zero meaning no deadline. The
`restore_requests` counter counts explicit transport calls, so native
OpenThread property restoration need not increment it.

For physical qualification on an isolated bench, save the running
digest, `lab usb`, `lab health`, Thread partition and wired routing
table before each fault. Check the digest against `build-p4-recovery`.
Keep the other gateway active and log numbered wired and peer probes.

1. Disconnect the radio during traffic, reconnect within the retry
   window and measure the last successful reply, alternate forwarding,
   radio reset, reattachment and first new reply through the P4.
   Confirm that old traffic permissions stay revoked. Check for a
   second reset if the physical device also emits a startup notification
   independently of the explicit reset request.
2. Repeat during idle operation. Record whether the timeout hook ran or
   only the supervisor detected the outage. An uninterrupted route
   through the alternate cannot prove that the P4 recovered.
3. Leave the radio disconnected through retry exhaustion. Check that
   the supervisor remains runnable and the restart respects the full
   grace interval. Reconnect, verify the dataset identity and startup
   policy, then demonstrate fresh traffic through the P4. Record reset
   cause, downtime and `usb_watch` stack minimum. Use
   `tools/endurance.py` for this profile's separate health log.
   The four-board soak checker remains bound to the stock P4 image.

### Offline radio recovery

The host suite runs `bash tests/spinel_reset.sh` with the pinned
OpenThread driver and a simulated transport. It checks software reset,
hardware fallback after two simulated seconds without a reply and
failure after two more seconds without a reset notification. The
failure runs in its own process with a test callback enabled. The
driver calls the callback once and exits with status 1.

With the full SDK environment active and the verified P4 component
cached in the build project, also run these tests from the repo root.

```sh
bash tests/p4_recovery.sh
bash tests/p4_dispatch.sh
```

The first uses the pinned transport callbacks and fake CDC host.
It checks disconnect, stale byte removal, retry exhaustion and the
15-minute supervision deadline. A missed health sample leaves an
existing fault countdown in place. With no known fault, the deadline
runs from the last healthy sample or boot. The tests check the final
millisecond, a 32-bit uptime rollover, cancellation by a healthy
sample and suppression in observation mode.

The second links the SDK's custom Spinel interface, OpenThread's
driver and HDLC codec to the same simulated USB host. With no failure
handler, the interface returns success from `HardwareReset` without
opening CDC. The test explicitly registers the recovery handler and
checks reopen on attempt three and a parked caller on exhaustion.
Separate processes queue a valid reset frame before disconnecting.
The fixture verifies the new reset write byte for byte against
OpenThread's HDLC encoder. With a fresh notification the driver exchanges
version and capability messages with a scripted RCP. Without it,
startup fails even though CDC reports ready. The dispatch fixture uses
a returning failure callback to observe the driver exit. A separate
test checks the firmware callback that parks the owner instead. The old queued frame
cannot satisfy the new handshake.

These tests exercise startup and explicitly invoked recovery hooks.
Runtime property restoration, network reattachment and resumed peer
traffic still require testing on the board.

**Experimental firmware.** The router image and standalone USB probe have
different layouts. Neither should be written over an existing router
without a separate attended backup and partition review. The host waits
for the radio before starting OpenThread. Only the opt-in recovery profile enables CDC reconnect and supervisory
restart hooks. Do not infer physical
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

### Automatic forwarding to an independent C6

The same installed image used transport `893f17c`. The C6 initially tried
its cached parent. An explicit `ot state detached` triggered a new attachment.
Both nodes reported partition 1688670744, with the P4 as leader and the
C6 as child. The Mac learned the Thread /64 via the P4 link-local address
on the isolated wired interface without manual route or address changes.

| Mac to C6 echo probes | Replies |
| --- | ---: |
| Default payload | 10/10 |
| 512-byte payload | 5/5 |
| 1232-byte payload (1280-byte IPv6 packet) | 5/5 |
| After `lab stop` and `lab auto` | 5/5 |
| After stopping and starting Thread on the C6 | 5/5 |

The P4 counted 30 requests, 30 replies and zero denials. Both explicit
routing stops removed the learned route. During the short C6 outage its
child entry remained cached with a 240-second timeout. This did not test
withdrawal after child expiry. The C6 logged three receive failures after
interface shutdown. Its original active dataset was restored and compared
byte for byte. Both Thread interfaces finished down.

### Repeat with USB transport 31224791

The December 21 app-only update used ELF SHA-256
`1fa58d3227c63e6b021b41c88bd40897d9da324794d820781c277889f9f2cba9`.
The previous app slot and Thread storage were backed up and verified.
Readback matched the new app, unchanged bootloader, partition table and
Thread storage. The running console confirmed that ELF and RCP 2.7.2.0.

The same five probe batches above passed again (30/30). Both nodes
reported partition 1849315040 on channel 25. The P4 admitted 30 requests
and 30 replies, with no denials or route update failures. The C6 reported
zero MAC receive security errors. Both stops withdrew the wired route.
The C6 reattached in under a second after the short stop, while the
child entry was still cached. The three receive warnings after C6
interface shutdown recurred. Both original datasets matched byte for
byte after cleanup and both nodes were left disabled.

Peer-initiated echo, physical USB hotplug and multi-router failover
remain unverified on this P4.
