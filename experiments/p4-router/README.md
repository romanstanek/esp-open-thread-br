# Waveshare ESP32-P4-Module-DEV-KIT with a USB Thread RCP

This experimental OpenBR profile targets **pre-3.0 P4 silicon,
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
these hooks off. The [dual-slot recovery profile](#dual-slot-usb-recovery)
also includes these hooks, with an additional boot selection check. Keep it off the running endurance bench.

The firmware starts `usb_watch` before waiting for the first CDC
connection. Once connected, it registers both failure handlers before
starting OpenThread. On Spinel hardware reset fallback,
the owner invalidates forwarding grants, calls the pinned CDC recovery
routine and sends one HDLC stack reset for IID zero. OpenThread still
requires a reset notification and completes its own initialization or
property restoration. The transport specifically allows three recovery
episodes in a rolling 24-hour window per boot. Each has up to five open
attempts with delays of 1, 2, 4, 8 and 12 seconds plus device open time.

A lost link blocks new transit at both lwIP hooks. An idle unplug or a
send failure may never trigger the Spinel response timeout. To handle
this case, the candidate registers a workflow after the SDK radio
workflow under the OpenThread lock. It uses the pinned IDF private
workflow API. CDC normally wakes the loop immediately. The workflow
also caps the select timeout at one second while preserving shorter
deadlines. A blocked owner may take longer to respond.

When the radio workflow leaves a latched USB fault, the new workflow
starts the same recovery procedure as hardware reset fallback. Only the
OpenThread owner reopens CDC. It invalidates grants before reopening.
The independent watchdog never issues a Spinel command or opens USB.

Two checks keep forwarding closed after reopening.

1. A passive HDLC decoder checks for a complete reset notification on
   interface and transaction zero. It starts fresh for each attempt and
   passes the original bytes through unchanged. A missing notification
   parks the owner on the first check after two seconds if the link
   still has no fault. The owner rechecks for a disconnect just before
   parking. A fault latched since the first snapshot starts another
   bounded reopen attempt without extending the supervisor deadline.
   A disconnect after that final check can still coincide with timeout.
2. After the SDK processes the notice, the owner reads transmit power
   through `otPlatRadioGetTransmitPower`. This performs a fresh Spinel
   exchange on the pinned SDK. A new fault or recovery during that call
   invalidates its result. A successful response on the same attempt
   releases the USB guard. Normal routing qualification still applies.

During initialization an unplug can interrupt a property write or
the wait for its reply. Both recovery profiles park the Spinel owner
on an explicit transport failure during those queries. They also park
when RadioSpinel calls the SDK compatibility handler. This keeps the
existing restart deadline and OTA validation guard in control. An
empty nonblocking read is normal. If CDC stays open but a property
query times out, the pinned driver can request termination without
another transport callback. During startup an OpenThread exit handler
parks the owner on generic failure or protocol incompatibility after
a non-reset transaction begins. The handler records a generic failure
because the exit code alone cannot identify a timeout. The OT instance
cannot resume after this point. Successful startup clears the handler
under the OT lock before ordinary operation.

A second disconnect can interrupt a Spinel property write while the
radio is still quarantined. The recovery transport parks the owner
on such a write failure before the SDK can take its fatal exit.
A failed IID 0 stack reset command still returns to the SDK so it can
request hardware fallback. The transport's own reset after a reopen
must succeed. Exhausted retries, a failed reopen reset or a failed
power query also park the owner. The supervisor restarts the host after 900 seconds of
persistent failure or unavailable samples. A busy lock counts as an
unavailable sample. So does an idle lock if the owner workflow has
never run or its last entry is at least three seconds old. The owner
normally wakes at least once per second, including idle select timeouts.
This checks loop progress without sending new radio commands. An unknown first sample starts a fresh grace period
so time spent waiting for the USB device cannot cause an immediate reset.
After a healthy sample, a missed lock counts from the last healthy
sample. A known fault observed first counts from its detection time.
Switching between those two conditions preserves the original deadline.
Only a healthy sample cancels the running countdown.
No Thread attachment is needed for healthy idle
operation. A power query cannot establish successful radio traffic.

Both recovery profiles start supervision after USB host startup and
before waiting for the first CDC open. An absent dongle or retryable
open failure can wait indefinitely. Only a latched transport halt starts
the 900-second countdown during this stage. The supervisor reads cached
USB statistics without taking the OpenThread lock. The OTA profile still
requires a confirmed slot. On hardware verify the `usb_watch` stack
low-water mark after a delayed first open. Its 4096-byte stack now also
holds a startup statistics snapshot of roughly 1 KiB.

The two recovery profiles disable console logging in the pinned USB
transport component. This keeps its fault callbacks and restart path
independent of a console writer holding the log lock. The build verifier
checks that the transport object imports restart and no ESP logging
functions. The event ring and statistics remain available.

The additional `lab usb` lines show recovery episodes, scheduled restart
uptime in milliseconds (zero means no deadline), `usb_quarantined`,
`idle_attempts` and `spinel_confirmations`. The idle counter records
attempts started by the new workflow, including failures during active
traffic. The confirmation counter records successful post-reset power
queries. Native property restoration need not increment the transport's
`restore_requests` counter.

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
2. Repeat during idle operation. Compare `idle_attempts` and
   `spinel_confirmations` before and after the fault. Require an
   increment in both for an idle workflow recovery, and verify the
   P4 forwards new traffic. Check both counters again after a second
   disconnect during the first recovery.
3. Leave the radio disconnected through retry exhaustion. Check that
   the supervisor remains runnable and the restart respects the full
   grace interval. Reconnect, verify the dataset identity and startup
   policy, then demonstrate fresh traffic through the P4. Record reset
   cause, downtime and `usb_watch` stack minimum. Use
   `tools/endurance.py` for this profile's separate health log.
   The four-board soak checker remains bound to the stock P4 image.

### Verify a single live USB recovery

Use the dedicated factory recovery image on an isolated bench with
the P4 as the only path in both directions. Preserve continuous console
logs, host timestamps and the dataset comparison privately. Keep other
forwarding permissions off. Use a separate trial for permission revocation,
nested disconnects, retry exhaustion or an OTA reboot.

1. Record unprefixed output of `lab status`, `lab boot`, `lab usb` and
   `lab health` in order as `before.log`, starting at `boot_restore=`.
   Confirm active routes. Disconnect and reconnect only the USB radio.
2. Once routing returns, stop background probes and wait for in-flight
   replies to finish. Check that `usb_quarantined=0` and
   `restart_due_uptime_ms=0`. Keep those polling records separate.
   Record the same commands as `ready.log` on the quiet link. Then run
   `ping6 --apple-time -n -B "$INTERFACE" -c 2 -s 1232 "$THREAD_PEER"`
   on the Mac, saving stdout as `wired.txt`. Record `after.log` using
   the same command sequence. Allow uptime to advance between snapshots.
3. Run `python3 tools/usb_trial.py "$DIRECTORY"` from the repository root.
   Add `--idle` for a trial without forwarded echo traffic during the
   disconnect. This also requires the idle workflow to initiate recovery.

The checker compares the running ELF with `build-p4-recovery` and requires
the same per-boot diagnostic ID, partition, routes and startup settings.
It checks a single disconnect, recovery episode, reopen and successful
Spinel confirmation, followed by exactly two forwarded echo pairs.
Reverse echo and service traffic counters and the Matter grant count
must remain unchanged across all three snapshots. Activity before the
trial may leave nonzero totals. An unused reverse grant opened and
closed between polls can escape detection.
A reconnect may change the router ID or role before the ready snapshot.
From ready through the final snapshot, role and partition counters
must stay stable. Both wired replies must fit the observed uptime window.
The report separates native Spinel counters from USB events. Its time
window spans the first two samples and includes any polling delay.
Review the original records for event order and outage duration. A boot
ID correlates samples but cannot authenticate a capture. An idle workflow
observation cannot establish complete radio silence.

### Offline radio recovery

The host suite runs `bash tests/spinel_reset.sh` with the pinned
OpenThread driver and a simulated transport. It checks software reset,
hardware fallback after two simulated seconds without a reply and
failure after two more seconds without a reset notification. The
failure runs in its own process with a test callback enabled. The
driver calls the callback once and exits with status 1.

The host suite also runs `bash tests/spinel_live.sh`. This links the
pinned Spinel driver and radio implementation to a scripted co-processor.
An unsolicited reset while receiving triggers a second stack reset
from OpenThread. The test checks that the PHY, channel 20, raw receive
stream and clock synchronization recover before the power query. With
the radio disabled, the same notice allows a power read without
enabling the PHY. The fixture bypasses USB and does not transmit over
the air or exercise secured frames.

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

The second also runs `tests/p4_spinel_disconnect.sh`. This injects a
second unplug at the PHY enable command during restoration. It checks
the original fatal exit in a separate process, the guarded halt, a
normal recovery and reset fallback. The simulated CDC host handles
transmit and a scripted RCP supplies replies.

Two startup controls unplug CDC just before or just after writing
the first protocol query. Each unguarded process exits inside driver
initialization. Each guarded process records one disconnect and parks.
Additional controls keep CDC open and either withhold the protocol
response or supply an incompatible version. The unguarded processes
exit with codes 1 and 3. Guarded processes park without reopening CDC.
Pre-query failures and invalid arguments retain the original exit
behavior. These are simulated transport tests.

The dispatch test links the SDK's custom Spinel interface, OpenThread's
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
test checks the firmware callback that parks the owner instead. The
observer tests also split frames byte by byte, reject stale fragments,
invalid checksums and other interfaces, and compare every byte returned
to Spinel with the original input. The old queued frame
cannot satisfy the new handshake.

These tests exercise startup and explicitly invoked recovery hooks.
Runtime property restoration, network reattachment and resumed peer
traffic still require testing on the board.

**Experimental firmware.** The router image and standalone USB probe have
different layouts. Neither should be written over an existing router
without a separate attended backup and partition review. The host waits
for the radio before starting OpenThread. Only the two opt-in recovery
profiles enable CDC reconnect and supervisory restart hooks. A passing
build cannot establish radio traffic, recovery or network interoperability.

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

## Dual-slot trial

Run `tools/build-p4-usb.sh --ota` with the pinned SDK active. It stages
`build-p4-ota-project` and verifies `build-p4-ota`. The bootloader starts
at `0x2000` and must fit before the table at `0x8000`. The two 2 MiB
slots start at `0x20000` and `0x220000`. Initial metadata at `0xF000`
is erased. The default factory build is unchanged.

This profile excludes mDNS, Backbone TMF and the USB recovery supervisor.
The [trial checkpoint](../../docs/ota-rollback.md#trial-health-and-recovery)
requires a live Spinel response on a healthy CDC link for pending images
with a verified fallback. In a physical trial check for a confirmed first
slot before exercising the other slot. Test loss of CDC before the
checkpoint and verify the previous image, dataset and connectivity after
rollback. Do not remove the radio from a sole pending image. It can wait
indefinitely for USB before console startup. No P4 migration, update
transport or physical rollback has been verified.

## Dual-slot USB recovery

Run `tools/build-p4-usb.sh --ota-recovery` in the pinned SDK environment.
This stages `build-p4-ota-recovery-project` and verifies the isolated
`build-p4-ota-recovery` image. It combines the USB recovery workflow
and dual-slot layout above. It excludes mDNS, Backbone TMF and fast NUD.
The factory and plain OTA builds keep their existing feature sets.

The combined image adds two fields to `lab usb`.

| Field | Meaning |
| --- | --- |
| `usb_restart_allowed` | The selected running slot was read back as VALID on this boot. The USB watchdog may now schedule a host restart. |
| `usb_trial_interrupted` | A USB recovery started during this boot. This stays set after a successful reopen. A pending image that observes this at its checkpoint fails the trial. |

A verified, previously confirmed image enables supervision before
OpenThread starts. This covers a parked owner during radio startup.
For a pending candidate, the [OTA checkpoint](../../docs/ota-rollback.md#trial-health-and-recovery)
controls the initial decision. The supervisor cannot initiate its own
restart while validation is outstanding. Untracked or uncertain metadata
keeps it disabled. A recovered link can resume normal routing on a
confirmed image even when the historical interruption field is set.

Use an isolated spare with a known-good alternate slot for physical tests.
Record `lab ota`, `lab usb`, `lab health`, slot digests and private dataset
identity. Interrupt CDC during the pending checkpoint and verify the
previous image boots. Repeat with a healthy candidate and check that the
supervisor becomes eligible only after validation. Then repeat the hotplug
and sustained-outage checks above. Verify the same network, packet path
and application reports after recovery. Do not infer that a confirmed
slot has passed radio or end-to-end acceptance. No physical results are
claimed for this combination.
