# Multicast listener tracking and forwarding decisions

The listener tracker, Ethernet MLDv1/MLDv2 snooper and Thread listener
adapter use fixed memory. These modules are standalone C11/GNU11 with no
ESP-IDF, lwIP, OpenThread, heap, or wall-clock dependencies.

## Thread listener events in simulation

[`thread_listeners.h`](../main/thread_listeners.h) accepts aggregate
group additions, removals and complete snapshots. Activate the adapter
only while its event source is authoritative. A role change clears
Thread memberships. Reconcile a complete snapshot after activation or
missed events. Check the result's `full` and `ignored` counts before
treating a snapshot as complete. Supply remaining lifetimes in milliseconds.
Zero selects the configured default. Use a removal for expired groups.
A snapshot counts each valid group once and uses its longest remaining
lifetime regardless of input order. The adapter owns the Thread side of
the tracker. Reconciliation discards non-aggregate Thread listener IDs,
and removing a group clears every Thread listener ID for that group.

Serialize both sources on the same tracker and monotonic clock.
The tracker counts Thread expiries even when Ethernet activity prunes
both links. The active adapter picks up those counts on its next prune.
A replacement adapter excludes expiries from before activation. Its
expiry function returns only the Thread entries removed during that call.
Reinitialize the adapter when replacing or resetting its tracker.

The combined host test joins one group through an Ethernet MLDv2 report and
a simulated Thread event. It checks both egress decisions, role loss and
independent expiry. There is no live Backbone Router callback or packet
transmission in this test. The separate BBR image observes both links.

## OpenThread Backbone Router integration on the host

Run `bash tools/test-bbr.sh` after loading the pinned SDK environment.
The test builds the upstream multicast listener table and the
[observer](../main/bbr_observer.c) in `build-ot-bbr`. Set `LAB_BBR_BUILD`
to select another directory. The Backbone Router (BBR) simulation
uses OpenThread's actual table,
callback and public iterator with a simulated clock and injected BBR roles.
It does not register devices over the radio or elect a Primary BBR.

The caller must own the single callback, serialize access to the tracker
and OpenThread, and stop the observer before releasing the instance.
Pass the current role to each poll. Signal detach or dataset replacement
by stopping the observer. A callback marks the table dirty so the next
poll reads it after the mutation finishes. Registration can replay
existing listeners synchronously. Renewals of existing registrations
produce no callback in the pinned SDK, so poll at least once a second
and before relying on membership after a change.

The iterator reports whole seconds remaining. Dropping a zero-second
entry can end observation up to one second early and prevents accidentally
granting a new default lifetime. The adapter filters unsupported groups.
On capacity loss the observer clears the Thread view and retries a full
snapshot on the next poll. Neither overflow nor role loss clears unexpired
Ethernet memberships. The observer never enables forwarding.

Stopping the observer discards its sample time and pending callback flag.
The host test binds it to a fresh tracker whose clock starts at zero,
overflows the first sample and verifies recovery on the next poll after
the table fits. A non-primary poll also clears inherited Thread entries
on a replacement tracker before the observer binds to it.

The simulation checks a prefix-based site-local group, a rejected global
group, silent renewal, independent expiry, explicit removal, overflow
recovery, role changes and clock rollback. The OpenThread callback must
never edit the live lwIP tracker directly. Firmware integration goes
through the serialized handoff below.

## Offline snapshot handoff toward the Ethernet tracker

[`listener_snapshot.h`](../main/listener_snapshot.h) carries a complete
Thread listener table from the OpenThread side to the context that owns
the tracker. The BBR host simulation calls `bbr_capture()` on the real
OpenThread table and delivers the bytes to the receiver with simulated
delay. It checks that a renewal after capture only affects a later frame.
The experimental BBR image uses the same encoder and receiver.

The same simulation delivers a checksummed Ethernet MLDv2 report and
a serialized primary BBR snapshot to one tracker. Only the test explicitly
enables packet decisions. `listener_snapshot_prepare()` rejects disabled
forwarding, invalid ingress and missing packet or length pointers without
advancing the tracker clock. It then checks freshness before deciding
either direction. A missing or expired primary view
blocks both paths, even when an Ethernet membership is still valid.
A fresh, empty Thread table permits Thread traffic to a subscribed LAN
group but gives Ethernet traffic no Thread destination.

On approval, the helper decrements the IPv6 hop limit once and returns
the declared IPv6 packet length without link padding. Callers must use
that length and avoid a second forwarding decrement. A denial preserves
the bytes and length. The test checks duplicates, expired hop limits,
link-local scope, independent membership expiry, detach and recovery
after missing updates. It uses synthetic UDP datagrams and never sends
traffic or exercises MPL or Matter commissioning.

Under the OpenThread lock, supply the current attachment state, role and
capture time to `bbr_capture()`. Keep one zero-initialized `bbr_producer`
across role changes. Send every successful result, including role-loss
and incomplete-table markers. Encoding failures leave the sequence unchanged.
The producer reads the table and calls `listener_snapshot_encode()`. The result is one self-contained frame of
at most 2,588 bytes with a sequence number, the capture time, up to 128
groups with their remaining lifetimes and a CRC-32. The producer never
touches the tracker.

The OpenThread host simulation passes each capture through a single-slot
mailbox. The producer and consumer use separate frame buffers. A host
mutex serializes `listener_snapshot_post()` and `listener_snapshot_take()`.
The test releases it before applying the frame to the Ethernet tracker.
Before each UDP decision the consumer services the slot, including a
pending role-loss marker. Posting validates the complete frame and CRC before comparing
sequences. A damaged sequence cannot displace a pending role-loss marker
or block future updates. Allow for the checksum time under the lock.
A newer valid frame replaces any pending copy. The mailbox remembers
the highest accepted sequence even after a take, so a late table cannot
replace a newer role-loss marker. A short destination buffer leaves the
frame pending. Provide `LISTENER_SNAPSHOT_MAX_LEN` bytes.

After releasing the lock, the consumer calls `listener_snapshot_service()`
with the copied length, including zero when the slot is empty. Service
checks freshness on every call. Waiting in the slot counts toward age.
The consumer validates the full frame, including its CRC, before applying
it. Initialize the mailbox and receiver together on sequence restart.
The simulation exercises these cases with the upstream listener table
and a checksummed Ethernet MLDv2 report.

- A secondary-role marker replaces a queued primary snapshot. Reposting
  the old bytes fails both before and after the consumer takes the marker.
- A one-second lease expires in the slot even though OpenThread renews
  it before delivery. The new lease takes effect on the next capture.
- Two groups exceed a one-entry Thread limit. Neither direction passes
  traffic until a complete table fits again. The Ethernet listener
  survives and expires independently at three seconds.
- A frame held for 5,001 ms fails the five-second freshness check even
  if Ethernet membership was just refreshed. A new primary capture
  restores both directions.

The test schedules producer and consumer calls sequentially. It does
not measure concurrent task races, ESP-IDF lock timing, delivery on the
TCP/IP thread or propagation of a demotion posted after a take.

Producer rules:

- Use one sequence counter that starts at 1 and only increases, across
  tables and markers alike. Before restarting the sequence, drain old
  frames and reinitialize the consumer. Initialization alone has no
  tracker reference. Poll immediately to clear inherited Thread entries,
  or stop the old consumer before reuse. Activation starts a fresh expiry
  count after removing old memberships. Unexpired Ethernet listeners and
  duplicate history survive the restart.
- Read the capture time from the same monotonic clock the tracker uses.
- Send a frame at least once per `max_age_ms` (default 5 s), changed or
  not. Once a second matches the observer's poll and carries renewals.
- Drop entries with no whole second left before encoding. A zero
  lifetime is refused so that it can never become a default lease.
- On detach, dataset change or loss of the Primary role, send a frame
  without `LISTENER_SNAPSHOT_FLAG_AUTHORITATIVE`.
- When the table does not fit or iteration fails, send an authoritative
  frame with `LISTENER_SNAPSHOT_FLAG_OVERFLOW`. Marker frames carry no
  entries. A partial table is never handed over.

A complete snapshot activates the Thread view. Replays leave it active
only while `listener_snapshot_poll()` still returns true. Call the poll at least once per `max_age_ms`.

| Input | Status | Thread entries |
| --- | --- | --- |
| Complete, authoritative, newer, fresh | `ok` | replaced by the snapshot |
| Sequence not newer than the last accepted frame | `replay` | unchanged |
| Role-loss marker | `role_lost` | cleared |
| Overflow marker, or more than 128 entries | `overflow` | cleared |
| More in-scope groups than the Thread link may hold | `full` | cleared |
| Captured more than `max_age_ms` before arrival | `stale` | cleared |
| Capture time regressed (including across role loss), future capture, or time behind the tracker | `clock` | cleared |
| Bad length, magic, version, flags, CRC, zero sequence or lifetime | `malformed` | cleared |
| No accepted frame for longer than `max_age_ms` | poll returns false | cleared |

A cleared view also deactivates the adapter, so stray listener events
are refused until the next complete snapshot. A rejected frame with a
valid checksum still advances the sequence, so nothing older can follow
it. A damaged frame does not. Replays cannot extend the age limit.

Lifetimes are measured at capture. The consumer subtracts the time spent
in transit and leaves out entries that ran out, which removes them from
the tracker. Out-of-scope groups are ignored as in the adapter. The
consumer checksums each frame in full and keeps a 2,560-byte decode
buffer in its own state.

## Passive Thread observation

The separate `tools/build.sh --bbr s3` profile adds upstream BBR support
and the Thread listener producer to the mDNS image. Substitute `waveshare`
or `c3` for the corresponding W5500 build, or `mp10` for CH390.
This profile is excluded from
the ordinary qualification matrix. The ESP-IDF vendor BR option stays off.

On an isolated bench with routing active, start with `lab mld on`.
The usual Ethernet counters are followed by a `thread_mlr` line.
Check with `lab mld status`. Stop both observations with `lab mld off`.

- `live=1` means the monitor accepted a fresh primary table, including
  an empty one. `groups` counts unexpired in-scope Thread groups.
- `applied` counts accepted tables. `role_lost` counts inactive
  snapshots, including each poll while the local BBR is disabled.
  It does not count state transitions.
- `aged_out` counts expired views after producer silence. `incomplete`
  counts overflow markers and tables too large for the tracker.

The monitor never enables a BBR, owns no OpenThread listener callback
and sends no multicast traffic. The upstream CLI in this image can
change BBR state independently. Enabling that role advertises services
and requires a working Backbone TMF transport. The pinned non-vendor
build leaves `OPENTHREAD_CONFIG_PLATFORM_UDP_ENABLE` off. In that
configuration the upstream UDP multicast join returns
`kErrorNotImplemented`. The SDK contains a source UDP adapter.
Before enabling it, verify network interface binding, task ownership,
multicast join completion and cleanup on link loss. The adapter queues
a join on the TCP/IP worker, so a successful return alone cannot prove
membership. Expect an inactive table without a primary role. Do not infer physical
MLR operation, forwarding or Matter support from the console counters.

The infrastructure worker attempts a capture no more than once per
second per session. It samples attachment, role and the table under the
OpenThread lock. It releases that lock before posting a copy. A single
pending TCP/IP callback suffices for any number of replacement frames.
The [exchange](../main/listener_exchange.c) uses an atomic flag with
one attempt and no spinning. Each owner keeps its frame in static
storage. The TCP/IP task alone updates the shared tracker. A busy OT
lock skips capture while still requesting a freshness check. A failed
post invalidates the observation token so the next consumer pass drops
the prior Thread view. A failed callback enqueue retries on the next
poll. Status reads also service pending frames and expiry.

Turning observation off and back on changes the token even in the same
millisecond. Queued updates from the old session cannot populate the
new tracker. Losing primary status clears Thread memberships while
keeping Ethernet observations. Routing invalidation clears both.
The [pthread test](../tests/listener_exchange.c) exercises concurrent
handoff. The worker and lwIP tests exercise delayed callbacks, lock
failure, expiry, stop and restart. Physical task timing remains open.

## Isolated Backbone TMF transport

Use `tools/build.sh --btmf s3` (or `waveshare`, `c3`, `mp10`) for UART
Spinel or `tools/build-p4-usb.sh --btmf` for the pre-v3 USB P4 with
IP101 Ethernet. Each separate factory image includes the passive
monitor. The build checks
the pinned OpenThread UDP source digest, then generates a local copy that
dispatches only backbone sockets to [the Ethernet adapter](../main/btmf.c).
It leaves the SDK tree intact. Only the `--btmf` build includes this
transport. Both manual and automatic routing require explicit activation.

Use an isolated Ethernet segment and test dataset with no other active
Backbone Router. Enabling this role changes Thread network data. Do not
use the upstream CLI to override the role during this procedure.

1. On the leader run `lab publish` and wait for Ethernet address checks
   to finish. Start observation with `lab mld on`. Confirm `ot bbr state`
   shows disabled. Begin a wire capture for IPv6 MLD and UDP port 61631.
2. Run `lab btmf on`. This queues setup. Poll `lab btmf status`.
   `requested=1` records intent. `prepared=1` requires a bound IPv6 PCB
   and lwIP membership in the link-local All Network BBRs group derived
   from the mesh-local prefix. `owned=1` means the worker has enabled
   the role. `subscribed=1` confirms the OpenThread socket joined.
3. Check `ot bbr state` separately for primary election. Register a
   routable multicast group on a Thread peer. Compare `lab mld status`
   with the registration and expiry times. Look for a Backbone MLR
   notification from a link-local address with hop limit one. Verify
   actual reception on a second Ethernet endpoint.
4. Disconnect Ethernet and verify withdrawal. Restore the link and
   repeat the explicit start after readiness returns. Run `lab btmf off`
   and wait for all four flags to clear. Verify disabled state, group
   departure and resource reuse. Stop observation with `lab mld off`.

For an isolated single-group registration, check the full Ethernet
capture at the receiving endpoint. Use the mesh-local /64 from the
Thread network, the registered group, the negotiated timeout in seconds
and the primary's independently recorded Ethernet MAC and link-local
address. Supply the address without its interface suffix.

```sh
python3 tools/bmlr_wire.py "$MESH_LOCAL" "$GROUP" "$TIMEOUT_S" \
    "$BEFORE_PCAP" "$PRIMARY_MAC" "$PRIMARY_LL" \
    --after "$AFTER_PCAP" "$SURVIVOR_MAC" "$SURVIVOR_LL"
```

Omit `--after` for a single phase. For two phases use the same tap and
clock, with a new registration after takeover. Capture short, separate
windows without competing traffic to the All Network BBRs group.
The checker derives that group from the mesh-local prefix, validates
Ethernet and IPv6 destinations, both UDP ports, checksum, hop limit,
CoAP NON POST path `b/bmr`, the single IP6 Addresses entry and Timeout.
Repeated message IDs within a phase, mixed VLANs, an unchanged sender
or reversed notification timestamps invalidate the comparison. The
reported gap spans notifications and includes any wait for registration.
It cannot measure the outage or establish Thread reception, application
delivery or expiration. Keep the listener table and receiver evidence.

The adapter caps each direction at four queued datagrams of up to 1232
bytes. Output is restricted to the local backbone group on UDP 61631.
Input requires a link-local source, hop limit one and the group or local
link-local destination. `tx` counts lwIP send successes, `rx` counts
deliveries to the OpenThread callback and `drops` counts discarded
datagrams. These cumulative counters cannot establish wire delivery or
CoAP processing. The pinned Backbone TMF resource handler has no inbound
BMLR case. Application forwarding requires a separate group grant.

Loss of the routing session, mesh-local prefix, link epoch or local
membership cancels the request. In automatic mode, a change to the
installed Ethernet or OMR prefix also cancels it, even if the previous
prefix returns before the next poll. An outstanding TCP/IP check or missing subscription times
out after 50 worker polls. This bound depends on the worker running.
Cleanup retries after queue pressure. The adapter checks the interface,
membership, session and subscription again after copying the payload,
immediately before calling lwIP UDP. In the host test, advancing either
the link epoch or discovery epoch inside the copy suppressed the send
and released the packet buffer. A control copy and a fresh send after
reopening both reached the simulated output. The check cannot recall
a packet already handed to UDP.

Automatic startup copies the routing worker's sampled Ethernet
link-local address into the request. The TCP/IP callback checks that
address against preferred slot zero before binding UDP or joining
the backbone group. A replacement requires a new request. Manual
startup still selects its address on the TCP/IP thread at setup.

The automatic worker checks the bound socket during inspection and
again when it applies routes. Manual mode checks during gateway
maintenance. These checks run before the OpenThread worker drains
queued packets. The lwIP host tests replace the link-local address
or remove the backbone membership, sample that change, then restore
the address or join independently before the next OpenThread poll.
Across eight cases covering primary and secondary roles with normal
and blocked cleanup, neither the queued unicast nor multicast reached
the callback. The role tokens became unusable, UDP port 61631 was
released after cleanup and independent joins survived. An outage
entirely between checks can still escape observation.

Host tests in `tests/btmf.sh` exercise
real lwIP with simulated role callbacks. `tests/eth_membership.sh` shows
that lwIP membership can survive a rejected Ethernet filter update.
Physical multicast reception needs independent verification.

Run `bash tools/test-btmf-dispatch.sh` for the integrated checks. The first
records upstream socket operations and checks that ordinary Thread UDP
sockets stay internal. It also reproduces successful agent startup after
a rejected join. The second links the real OpenThread notifier, CoAP,
adapted UDP dispatch, firmware transport and lwIP. It simulates the
attachment gate and TCP/IP scheduler. Each cycle sends a synthetic POST
to `b/bmr` without registration TLVs and injects a separate inbound POST.
The test checks packet headers, callback delivery and cleanup across
restart and link epoch change. It does not run a primary election or a
listener registration exchange.

## Single-group forwarding on the isolated bench

The `--btmf` image starts with forwarding disabled. After the procedure
above reaches primary state and `thread_mlr live=1`, use an isolated
test group, for example `lab group ff35:40:fd12:3456:789a:bcde::1234 5540`.
This grants one validated prefix-based site-local group and UDP destination
port. The lab accepts no mDNS or Backbone TMF ports in either direction.
The command does not pair devices, create a Matter fabric or register
any Thread listeners. Only use a group and port under test.

- For Ethernet to Thread, register that group on a Thread peer. Check
  `lab group status` for `active=1 joined=1`. The primary joins on Ethernet
  while a Thread listener exists. Send from the manual wired host
  `fd5a:33b4:1701:1::2`. The four-entry queue copies validated datagrams.
  The worker rechecks the grant, actual role and current listener table
  under the OpenThread lock before `otIp6Send`. It drops queued packets
  older than 500 ms. The worker checks age again after message assembly
  so time spent on earlier packets and the copy counts toward this limit.
  OpenThread adds the MPL tunnel.
- For Thread to Ethernet, join on a wired peer **after** granting access.
  Verify a fresh MLD report reaches the router. This profile accepts
  MLDv1 reports and unrestricted MLDv2 EXCLUDE reports. A Done, leave or
  source filter clears the aggregate for that group. A fresh report is
  required even if another wired host remains subscribed. Use an external
  querier for long tests. Send from a peer on `fd5a:33b4:1701:2::/64`.
  The TCP/IP task emits the authorized copy directly on Ethernet.
- Capture both endpoints. Compare UDP payloads and verify one inner hop
  decrement, duplicate suppression, and no egress after listener expiry.
  Repeat with hop limit one, another port, an unregistered group and
  link-local multicast. Verify the original local traffic still works.
  Check `queued` against `sent` and `dropped` on the Thread path and
  `ethernet` on the wired path. These are cumulative local counters.
  Queue submission failures can count in both `errors` and `dropped`.
- Run `lab group off` before stopping the role and monitor. An observed
  primary loss, stale snapshot, monitor restart or manual withdrawal
  cancels the grant. Re-arm explicitly after recovery.

The host test in `tests/group_stack.cpp` runs the real OpenThread leader
and primary state machines with simulated radio buffers. It inserts one
listener directly into the upstream table, then exercises the firmware
snapshot, lwIP input hook, queue and OpenThread MPL output. It checks a
separate synthetic Thread ingress against the Ethernet frame and drops
queued traffic on shutdown. `bash tools/test-mpl.sh` checks that a
1,280-byte packet reaches the pre-radio queue in a 1,328-byte tunnel.

The integrated host test also queues a UDP packet and removes one
Ethernet membership while leaving the other intact. Losing the
`ff32` backbone group invalidates the primary token. Losing only
the `ff35` data group revokes the forwarding grant while the primary
remains available. In both cases the routing sample records the loss
before a different user rejoins. The worker drops the queued packet
before asynchronous cleanup, and the other user's join survives.
Inspection of the OpenThread transmit queue found no matching MPL
packet for either stale datagram. After data group loss, a fresh
grant produced exactly one matching packet for the next datagram.
These tests use simulated Ethernet and do not measure hardware filters.

Loss of the last Thread listener differs from loss of the Ethernet
membership. When an authoritative snapshot shows no listener for the
granted group, the worker leaves that Ethernet group and changes the
queue token. The grant stays active with its original deadline. An
uninterrupted renewal keeps the same token.

The integrated test queued a packet 50 ms before observing an empty
listener table. Registration returned before the worker drained the
queue at packet age 150 ms. Previously the new listener allowed the
old packet through. With the fix the worker counted one drop and the
OpenThread transmit queue contained no matching MPL packet. After
the next snapshot, a fresh packet produced exactly one match under
the same primary. A departure and return entirely between observations
can still go undetected.

The queue also checks the age of the last listener snapshot serviced
by TCP/IP. A snapshot remains valid through 5,000 ms from capture.
Receiving it four seconds late leaves one second of validity. A timely
refresh keeps the same grant, capped by the original five-minute
deadline for promoted standby requests. Once the view expires, a new
snapshot can restore the listener table but forwarding requires an
explicit grant.

In `bash tools/test-btmf-dispatch.sh`, the simulated primary queued a
packet when its view was 4,950 ms old. The OpenThread worker drained
the queue 51 ms later while a new capture awaited TCP/IP service.
The worker dropped the packet despite its short queue time. The transmit
queue contained zero matching MPL packets. Servicing the new capture
left the old grant inactive. After explicit rearming, one fresh datagram
produced exactly one match. `bash tests/group.sh` covers the inclusive
boundary, delayed capture and renewal across consecutive snapshots.

The integrated host test also assigned the automatic controller address
to Ethernet and then, in a separate trial, to Thread. Each trial queued
a datagram first and removed the address before the worker ran, without
an intervening status poll. Previously the worker sent the stale packet.
The lwIP address callback now revokes the grant when the address becomes
valid. Neither trial produced a matching MPL packet. The primary stayed
up and a fresh grant delivered the next packet once to the transmit queue.
This check cannot recall packets already handed to OpenThread.

The fixed wired sender in manual mode must also remain remote.
The gateway refuses to enable forwarding if either interface already
owns that address. In the integrated test, assigning the address
briefly to Ethernet or Thread after enqueue revoked the manual grant.
The worker dropped each queued datagram before MPL transmission, even
though the address was gone by the time it ran. Neither case stopped
the primary. After explicit rearming the next datagram passed once.

The standalone promotion test repeats the conflict with a deprecated
address on either interface. It cancels the standby reservation even if
the conflict clears before promotion and a new listener report arrives.
An unrelated address leaves the reservation intact. A fresh reservation
can activate on the next promotion.

## Multicast with automatic routing

Use the isolated Backbone TMF profile above. For a handoff trial, keep
only the two test routers on the backbone and use a dedicated dataset.
Do not change the running four-board endurance workload. On each test
router run `lab auto` and wait for a stable partition, a neighbor and
`routes ready`. Confirm both use the same Ethernet and OMR prefixes.
The automatic routing manager remains enabled throughout this trial.
SRP and mDNS are independent and can remain off.

Start observation with `lab mld on`, then run `lab btmf on`. Check the
four socket flags above. Confirm one primary with `ot bbr state` and
wait for `thread_mlr live=1` on that router. Have an always-on peer
and a sleepy child register a test group. On the primary only, run the
following commands, substituting the actual group, UDP destination port
and controller address for the examples.

```text
lab group ff35:40:fd12:3456:789a:bcde::1234 5540 fd31:42::20
lab group status
```

The last argument selects one non-router, global or unique-local
unicast address on the installed Ethernet /64. Automatic grants allow
Ethernet-to-Thread group traffic only. Source matching cannot authenticate
a sender. No reverse multicast permission follows from an Ethernet
listener report. Unicast Matter traffic requires its [own grant](application.md#automatic-matter-pair).

1. Require `active=1 joined=1` and matching peer registration. Check
   one delivery per subscriber and none on an unsubscribed control.
   Repeat from a different wired source, on another port and with a
   link-local group. Verify none of these controls cross the router.
2. Run `lab btmf off` on the primary. Record the last delivery, new
   primary election, listener registration and first delivery on the
   replacement separately. For the baseline, leave standby off. The
   replacement must have no active grant until the operator grants
   access there. Record that delay separately from election time. Repeat
   with the standby procedure below and then reverse the roles.
3. Change the advertised OMR on the isolated bench. Confirm the old
   grant and socket close, including when the original prefix returns.
   Wait for route readiness, explicitly restart the role and recheck
   listener registration before granting again. Finish with
   `lab group off`, `lab btmf off` and `lab mld off` on both routers.

The worker checks routing readiness before and after socket setup and
polls at most 100 ms apart while the transport is busy, subject to task
scheduling. A partition change stops the service even during the
temporary unicast election hold. Returning to readiness never creates
a new grant. Separate host tests exercise the routing worker with fake
socket callbacks and the real lwIP adapter with a simulated scheduler.

### Six-packet receiver trial

Use a dedicated lab with automatic routing and one primary. Perform
this check before a fault and again after the replacement has joined
Ethernet. Use a fresh private directory for each trial. Keep the
endurance bench undisturbed. This test needs three Thread receivers in
addition to the routers, two assigned wired ULAs on one interface and
an independent Ethernet capture point.

1. Bind three dedicated OpenThread CLI receivers with `udp open` and
   `udp bind ff35:40:fd12:3456:789a:bcde::1234 49170`. Subscribe an
   always-on receiver and a sleepy child with
   `ipmaddr add ff35:40:fd12:3456:789a:bcde::1234`. Leave the third
   always-on receiver unsubscribed. Use an attached sleepy child in
   mode `-` with a five-second poll period. Verify its parent lists the
   group for that child with `childip`. Check the primary listener
   table with `ot bbr mgmt mlr listener`. The group needs a positive
   lifetime. An aggregate registration cannot identify both subscribers.
2. On the primary, use
   `lab group ff35:40:fd12:3456:789a:bcde::1234 49170 fd31:42::20`
   for a direct grant. For a standby trial reserve those same parameters
   on the secondary before withdrawal and skip the direct grant after
   promotion. Wait for an active join. Save two snapshots in
   `router.log`, one immediately before and one after the trial. Each
   snapshot must include the commands and results in this order.
   Keep other traffic to this group quiet.

   ```text
   lab btmf status
   ot bbr state
   ot bbr mgmt mlr listener
   lab group status
   ```
3. Record unprefixed CLI logs as `awake.log`, `sleepy.log` and
   `control.log`. Include command echoes and each `Done`. Use the
   following order on all three receivers, adding `ot ` on ESP consoles.
   Pause after the first `extaddr` until all six packets have been sent.
   On the sleepy receiver only, after both permitted receipts, run
   `counters mac`, wait for at least four further child polls and run
   `counters mac` again. Insert these two commands **between** the
   two `extaddr` commands shown below. Keep all three logs recording
   continuously until the second counter reading finishes, then resume
   the remaining commands on all three receivers.

   ```text
   state
   mode
   ipmaddr
   netstat
   counters mac
   extaddr
   extaddr
   state
   mode
   ipmaddr
   netstat
   counters mac
   ```

4. Capture full Ethernet frames on an independent tap as classic
   `wired.pcap` with no FCS. Avoid sender-side checksum offload artifacts.
   During the pause, run the sender once from the wired host. Substitute
   the assigned addresses, interface and test group consistently.

   ```sh
   python3 tools/group_trial.py send private/group-before --interface en7 \
     --host fd31:42::20 --other fd31:42::21 --group ff35:40:fd12:3456:789a:bcde::1234
   ```

   The sender creates `trial.json` exclusively, binds both sources on
   UDP 49172 and sends six numbered messages two seconds apart. It
   makes no interface changes. Keep the manifest and captures private.
   After closing the capture and logs run
   `python3 tools/group_trial.py check private/group-before --require-drain`.

For a paired handoff comparison, include `ot extaddr`, its result and
`Done` immediately before the first router snapshot and again after the
second. Do this in each phase on the active primary. Keep the same
receivers, sender interface, source addresses, test group and tap clock.
Run the sender again in a new directory after takeover. Then run

```sh
python3 tools/group_trial.py check private/group-before --after private/group-after --require-drain
```

The two phases require different primary extended addresses, fresh
markers, matching receiver identities by role, the same Ethernet sender
and VLAN stack, and strictly ordered marker windows. The output omits
addresses. `marker_gap_ns` includes setup and operator time between
the last pre-fault marker and the first post-fault marker. Measure
recovery time separately against the recorded fault.

Replay requires at least 1.9 seconds between tap markers, allowing
100 ms of early variation. Longer scheduling delays are allowed.
`--require-drain` verifies a rise of at least four in `TxDataPoll`
between the extra readings, after both receipts and before the closing
identity check. A receipt interleaved with a command invalidates the
capture. For older captures without the two extra commands, omit the
flag. Such captures can only show four polls across the whole trial.

| Sequence | Difference from permitted packet | Expected router outcome |
| --- | --- | --- |
| 0 | Selected sender, destination port 49170, hop limit 8 | Sent |
| 1 | Other source | Rejected |
| 2 | Destination port 49171 | Rejected |
| 3 | Hop limit 1 | Rejected |
| 4 | Link-local transient group with same low 32 bits | Bypasses forwarding hook |
| 5 | New payload from selected sender | Sent |

The replay requires all six on the same VLAN stack from one Ethernet
sender, two queued and sent, three rejected and no other group counter
changes. Backbone TMF traffic can advance during the trial, but a new
drop or counter decrease invalidates it. It checks group-specific socket
bindings, receiver identities, attachment, membership, sleepy poll
progress and exact payloads. Preserve receiver logs without filtering
boot, panic or UART fault messages. Any such event invalidates the
capture, even inside a counter read. Paired replay requires each
receiver's opening `TxDataPoll` count in the second trial to equal
or exceed its closing count in the first. A decrease cannot distinguish
reset from wrap. Collect a fresh pair in that case.
Both subscribers must receive sequences
0 and 5 exactly once. The control must see neither. The CLI omits
destination and hop limit. Validate the inner hop decrement and
link-local isolation separately on a Thread capture. Brackets cannot
detect every console outage or establish election time. These are
plain UDP probes and do not establish Matter control.

### One-shot standby

On a subscribed **secondary** with automatic routes and observation
running, reserve the same group, destination port and controller address
as the primary. Use this only on the isolated test network.

```text
lab group standby ff35:40:fd12:3456:789a:bcde::1234 5540 fd31:42::20
lab group status
```

Expect `pending=1`, `active=0` and `joined=0`. A secondary can retain
registrations from an earlier primary role. The command refuses a
matching retained entry or an incomplete listener scan. Check the
secondary role and listener table before retrying.

Withdraw the current primary within five minutes. Do not issue another
group command on the replacement. Only its next promotion can use the
reservation. The router waits for a new authoritative listener table
that includes the group before joining Ethernet. Check for `pending=0`,
`active=1` and `joined=1`. Send a uniquely numbered datagram and verify
delivery on the subscribed peers. Measure the first delivery separately
from role election, registration and Ethernet join. Check for duplicates.

The deadline runs for five minutes from reservation, including time
spent waiting for promotion. Neither promotion nor traffic extends it.
Confirm that a command queued before expiry cannot leave after expiry.
A second role change, session loss, route replacement, stopping observation
or `lab group off` cancels the permission. Repeat the baseline with no
reservation to confirm the replacement stays closed. A direct grant on
a primary retains its existing session lifetime.

**Abrupt power loss can outlast standby.** Even a failure two seconds
after reservation can leave the old primary advertised beyond the
deadline. After expiry check the new primary, automatic routes and
fresh listener table before granting access again. Do not renew the
reservation on a timer.

### Four-board power return comparison

After the endurance run, use four boards and an isolated wired sender.
Run the [four-router preflight](../README.md#four-board-backbone-tmf-preflight)
while all four boards are routers. Keep those captures separate from
the fault logs. The preflight checks a live Spinel response on each
board and expects a clean P4 USB history. It rejects a child role,
so verify the trial topology separately after changing roles.

This comparison uses a single subscribed child. The six-packet trial
with three independent receivers still needs additional hardware.
Assign the surviving secondary as Thread leader, the original primary
as a different router, a third router as parent and a fourth board as
the sleepy subscriber. Verify the actual topology with `ot state`,
`ot neighbor table`, `ot parent` on the child and `ot leaderdata`.
Both senders must have a direct link to the primary. Save its
`ot ipaddr rloc` before each run. Treat leader or partition changes
as separate trials. Record the negotiated listener lifetime and the
poll interval. On the child use `ot udp open`, bind the example group
on port 5540 with `ot udp bind` and subscribe with `ot ipmaddr add`.
Keep the parent unsubscribed. Confirm the parent lists the child group
and the primary has a live listener. Grant the wired sender on the
primary and verify a numbered payload reaches the child before each
trial. Reserve standby on the secondary using the same parameters.

Compare no additional traffic, leader only, and leader plus parent.
First run the probe cases with power connected. On each selected sender,
start the following command one second after the event, replacing the
placeholder with the saved IPv6 address.

```text
ot ping <original-primary-rloc> 8 4 5 64
```

For a fixed schedule beginning one second after reservation, use count
10 for a 30-second cut or 22 for a 90-second cut. These are fixed
traffic replays with eight payload bytes. They do not implement the
simulator's missing-reply stop condition. Record send times and retry
counter deltas on both neighbors. Avoid other diagnostic pings that
could change the routes. Use the original five-minute deadline.

Power off only the original primary, leaving the shared Ethernet and
the other radios powered. Preserve the consoles and packet capture.
Log first promotion, renewed listener, join and numbered delivery as
in the standby trial. If permission expires, record that outcome before
granting again. Restore power after measuring takeover. Check that the
same dataset and partition return. Record any manual startup or role
commands. Check both roles and listener tables for 30 seconds, send a
new numbered payload via the survivor and watch another 20 seconds for
duplicates. Confirm a spent reservation stays closed until a fresh
grant. Record startup, regrant and application recovery separately.

## Peer registration and handoff in Nexus

Run `tools/test-return-path.sh` with the pinned SDK. Its second executable
runs [the multicast scenario](../tests/mlr.cpp) in a separate process
for each `OT_NEXUS_SEED` from 1 through 100. The build binds the simulated
leader's backbone socket to the firmware adapter. The alternate uses
Nexus's own infrastructure stack. No physical ports or radios are used.
The first router is the only parent available to the sleepy child.

1. The router subscribes through `otIp6SubscribeMulticastAddress`.
   OpenThread registers the group with the primary. The test checks
   the outbound Backbone MLR CoAP path, group and 300-second timeout
   on the simulated Ethernet interface. A datagram from the wired side
   reaches the router's UDP socket exactly once, with hop limit 63.
2. For the other direction the test binds a peer address from the
   manual OMR prefix. It hands the leader's decapsulated receive callback
   to lwIP. Of three distinct UDP datagrams sent before a wired MLDv1
   report, during membership and after Done, only the middle one produces
   an Ethernet frame. The frame preserves the payload and costs one hop.
3. The lease renews before its original expiry and a second notification
   is observed. Ordinary unsubscribe leaves the registration in place
   until timeout. After expiry the primary drops its Ethernet membership.
4. The child subscribes via its parent and polls every five seconds.
   The parent proxies registration and forwards the inner datagram
   indirectly, consuming one more hop. The child's UDP callback checks
   hop limit 62, exact payloads of 8 and 1,232 bytes and delivery counts.
5. Withdrawing the role drops a queued packet and clears the grant.
   The test first restores the same primary, then adds another router,
   withdraws the original again and waits for the proxy to register
   with the alternate. A simulated wired host sends through the alternate.
   With the original adapter stopped, the test installs synthetic
   automatic prefixes and changes the wired sender. The original returns
   as secondary and reserves the group while the alternate still owns
   the role. A probe at this point is blocked. After the alternate
   withdraws, the original regains primary state and the proxy registers
   again. The standby joins without another command. The test sends
   from two addresses and verifies that only the selected sender reaches
   the sleepy child, exactly once.
6. The test queues a packet 100 ms before the five-minute deadline.
   At expiry the primary and listener are still live. The packet drops
   even though it is younger than the 500 ms queue limit. The child
   receives no further packet in the following ten seconds.
7. After a direct grant, the test queues another command, replaces the
   OMR and restores it before draining the queue. The old command is dropped. The child
   receives a fresh command after restarting the adapter, registering
   again and explicitly granting access. Nexus injects these prefixes
   directly into policy. It does not run the firmware routing worker.
8. After recovery, both the parent and sleepy child subscribe. The
   former primary binds an identical socket and remains unsubscribed.
   The [six-packet trial](#six-packet-receiver-trial) runs through the
   actual lwIP hook with a fixed test identifier and simulated Ethernet
   input. UDP callbacks check the group, sender, ports and payloads.
   The parent receives with hop limit 7, the child with 6. The test
   watches for duplicates for another 20 simulated seconds.

Read `build-ot-return/seed-runs/<seed>.log` for each run. Registration
times are sampled every 100 ms of simulated time from role withdrawal.
The return measurement also waits for the firmware's BMLR notification.
The standby timestamps measure the Ethernet join and sleepy child's
first UDP delivery separately from the alternate's withdrawal. The test
sends the authorized datagram when it observes the join. These timings
cannot establish an uninterrupted service interval. The simulated peers
use UDP ports 5540 and 49170 without Matter commissioning or application traffic.
Physical MLR, reassembly, multicast filtering and receiver delivery
remain bench checks.

### Abrupt loss of the alternate

The script also runs each seed with `--power-cut`. See
`build-ot-return/power-cut/<seed>.log`. At step 5 Nexus powers off the
alternate without withdrawing its service. The surviving Thread leader
still sees a primary immediately after the cut. The test checks that
the partition and leader stay unchanged during takeover. It samples
the actual lwIP membership and forwarding token without issuing status
commands that could service the worker. Both must remain absent until
promotion and fresh registration.

The five-minute reservation has 298 seconds left at the cut. When it
expires before the join, the test waits five seconds past both expiry
and observed registration, verifies forwarding is still closed and
issues a fresh direct grant. Logs separate these deliveries from
automatic standby. A sleepy child may receive an already transmitted
datagram after permission expires. Both paths check the sender and
watch for duplicate delivery for the remainder of a 20-second window.
After observing the deadline or direct grant, Nexus restores power to
the failed primary. The test explicitly starts IPv6 and Thread with
the saved settings, waits up to 200 seconds for a router on the original
partition, then starts the returning Backbone Router. The survivor must
remain primary and keep its listener. The returning router must stay
secondary with an empty listener table for 30 seconds and another 20
seconds of delivery testing. A still-active direct grant stays in use.
If the original standby expired, the test checks it stayed closed and
issues a fresh direct grant for this second delivery. The sleepy child
must receive the new payload once and the unsubscribed parent never.

### Probe traffic during primary loss

`python3 tests/mlr_recovery.py build-ot-return 200` runs seven scenarios
per seed after the Nexus build. The normal return-path suite runs 100
seeds. Each process writes `build-ot-return/<scenario>/<seed>.log`.
The [radio-only build](srp.md#radio-only-discovery) repeats all seven
scenarios under `build-ot-radio`. Across 100 seeds the standby delivered
without rearming in 60 passive trials, 72 leader-only trials, all 100
both-sender trials, all 100 periodic-30 trials and 23 periodic-90 trials.
The remaining trials required a fresh direct grant. The two live controls
retained the original primary throughout.

| Scenario | Thread traffic sent to the original primary's RLOC |
| --- | --- |
| power-cut | No added traffic |
| leader-probe | The surviving leader sends four ICMPv6 echoes |
| both-probe | The surviving leader and the sleepy child's parent each send four echoes |
| healthy-probe | Both senders, primary powered throughout |
| asymmetric-probe | Both senders, primary transmitter out of range for 17 seconds |
| periodic-30 | Both senders start at reservation, power cut 30 seconds later |
| periodic-90 | Both senders start at reservation, power cut 90 seconds later |

In the four event-triggered probe scenarios the echoes start at 1, 6,
11 and 16 seconds after the simulated event.
The test records echo reply bitmasks and changes in direct MAC retry
expiries at 17 seconds. Probes do not force router removal, change
OpenThread timers or renew a grant. Both live controls require the
original primary to retain its role for 310 seconds, standby to remain
closed and both senders to receive a new echo reply afterwards.

The periodic scenarios start one second after reservation and repeat at
five-second intervals. Each sender receives six or eighteen replies
before the cut. The two senders stop after four consecutive missing
replies. The simulated send schedule has no power-loss input. The two
senders share a clock and the test requires matching reply histories.
Both cuts fall at the same phase of the probe interval. Each hop must
show four direct MAC retry expiries during the outage.

These experiments assume two direct neighbors and a surviving leader
on an unchanged partition. The application runs on
the leader only. Its test adapter supplies ready routes and one-second
listener snapshots. The simulated listener lease is 300 seconds.
The standby deadline is independent of that lease. A real partition or
route change can revoke the reservation. No periodic probing, automatic
fault detector or reboot configuration was installed on the boards.

### Probe timing and the five-minute deadline

On 24 December we sampled both neighbors' router tables every 100 ms
in Nexus. The first zero outgoing link quality, loss of the established
link and removal of the router ID are distinct observations. A zero time
means the transition was unobserved and fails this regression. In these
builds the leader first reported the old router ID missing on the same
sample as local promotion. This does not resolve ordering within a tick.

The table shows medians in seconds after the cut for the default build
and the radio-only build, respectively. Each used seeds 1–100 with the
reservation two seconds old. The second column uses the later of the
two neighbors' first zero-quality samples in each run.

| Echo senders after loss | Both have reported zero | Leader loses direct link | Survivor becomes primary | Automatic joins per 100 |
| --- | ---: | ---: | ---: | ---: |
| None | 98.10 / 97.60 | 97.90 / 97.45 | 289.45 / 290.40 | 63 / 60 |
| Leader only | 97.95 / 97.60 | 121.60 / 121.60 | 288.25 / 287.20 | 71 / 72 |
| Leader and parent | 16.10 / 16.10 | 122.00 / 121.95 | 213.30 / 213.10 | 100 / 100 |

With both senders, promotion occurred a median 197.2 / 197.0 seconds
after the later zero-quality observation. An early warning alone cannot
authorize forwarding. In the passive runs, 61 of the 77 expired grants
missed promotion and the remaining 16 missed listener registration.

To separate probe timing from the age of the grant, run the following
after building both Nexus variants.

```sh
python3 tests/mlr_phase_replay.py
python3 tests/mlr_phase.py build-ot-return --seeds 100
python3 tests/mlr_phase.py build-ot-radio --seeds 100
```

The fixed schedule below starts each sender at its own offset from
reservation, repeats every five seconds and stops after four consecutive
misses. The same commands also run the adaptive comparison below. The cut
does not restart the schedules. Both senders must receive all pre-cut
replies and show four additional direct retry expiries at 25 seconds
after the cut. Each run checks the original partition, renewed listener,
sleepy delivery, duplicate observation window and delivery after the
old primary returns as secondary. The matrix reuses seeds across builds
and schedules. The synchronized one-second runs at ages 30 and 90
matched the original periodic controls on every measured outcome.

| Grant age at cut | Automatic joins | Late promotion | Late listener | Late Ethernet join |
| --- | ---: | ---: | ---: | ---: |
| 30 s | 800/800 | 0 | 0 | 0 |
| 60 s | 776/800 | 20 | 4 | 0 |
| 90 s | 193/800 | 537 | 64 | 6 |

Each expired grant appears once, at the first step still outstanding
when the original 300 seconds elapsed. Automatic refers to joining
Ethernet before expiry. The sleepy child may receive the packet later.
Elapsed times in the logs use milliseconds.

| Leader / parent offsets | Automatic at age 60 s, default / radio-only | At age 90 s |
| --- | ---: | ---: |
| 1 / 1 s | 97 / 97 | 24 / 23 |
| 0.5 / 3 s | 97 / 100 | 21 / 25 |
| 3 / 0.5 s | 96 / 97 | 20 / 26 |
| 4.5 / 4.5 s | 94 / 98 | 29 / 25 |

Changing offsets can exchange successes and failures. At age 90 s on
radio-only, moving from 1 / 1 to 0.5 / 3 seconds recovered 20 seeds
and lost 18 others. No tested offset guaranteed recovery across both
builds at age 60 or 90 seconds. A physical comparison still needs
independent observations of both neighbors, promotion and delivery.

### Faster retries after a missing echo

In Nexus on 24 December, both neighbors started probing 0.5 seconds
after reservation. We cut power to the simulated primary at age 90 s,
leaving 210 s on the original grant. Each sender independently checked
for a reply at the retry deadline, resumed its normal interval on
success and stopped after four consecutive misses. Neither sender
received a cut notification.

| Normal / retry interval | Healthy requests per sender before cut | Last request after cut | Automatic joins per 100, default / radio-only |
| --- | ---: | ---: | ---: |
| 5 s / 5 s | 18 | 15.5 s | 22 / 29 |
| 5 s / 1 s | 18 | 3.5 s | 64 / 69 |
| 1 s / 1 s | 90 | 3.5 s | 67 / 67 |

With one-second retries and five-second normal spacing, the median
paired change in time to sleepy delivery was −15.1 s / −15.0 s,
including runs requiring a fresh grant. Across builds, 93 trials
gained automatic joins and 11 lost them. Of the 67 remaining expiries,
59 were waiting for promotion, seven for listener registration and one
for Ethernet join. Continuous one-second probing used five times as
many healthy requests for one more automatic join in aggregate.
The fixed five-second control matched the existing phase mode at
0.5 / 0.5 s in all 200 timing traces.

We also left the primary powered and exercised the 5 s / 1 s schedule
for 20 more seconds. Dropping ACK-requested data from the parent
toward the primary for two seconds cost the parent two extra requests.
A five-second impairment stopped it after four misses. In both cases
the leader received every reply. When the same five-second loss
affected both senders, both stopped after four misses. Across these
controls and a healthy baseline, the standby never joined the Ethernet
multicast group through grant expiry and both neighbors reached the
original primary afterward (800/800). These short, one-way impairments
leave other frame types intact. No probe policy was installed on hardware.

Repeat with the existing Nexus builds using the same seeds 1–100.

```sh
python3 tests/mlr_cadence.py build-ot-return --seeds 100
python3 tests/mlr_cadence.py build-ot-radio --seeds 100
```

### Retry timing across different grant ages

On 25 December we paired five-second retries with one-second retries
at each of the four offset combinations above. Both schedules keep
healthy sends five seconds apart and stop after four misses. Neither
sender receives an outage signal. The simulator verifies actual first
and last unanswered send times and the reply mask. The runner matches
setup by seed and writes separate logs under `mlr-phase` and
`mlr-adaptive`. Run the [phase commands](#probe-timing-and-the-five-minute-deadline)
on each build. Each row pools 100 seeds per offset and build, reusing
seeds across conditions. Counts are paired observations.

| Grant age | Automatic joins fixed → adaptive | Sleepy receipts before expiry fixed → adaptive | Joins gained / lost | Median change in receipt time |
| --- | ---: | ---: | ---: | ---: |
| 30 s | 800 → 800 | 800 → 800 | 0 / 0 | −10 s |
| 60 s | 776 → 797 | 767 → 797 | 24 / 3 | −10 s |
| 90 s | 193 → 546 | 184 → 528 | 412 / 59 | −15 s |

A receipt on the deadline is excluded. A packet admitted before expiry
can still reach the child later. The paired time change includes explicit
rearming and its five-second wait. At age 90 s, 587 receipts came earlier,
149 later and 64 at the same tick. Of 254 adaptive expiries, 195 missed
promotion, 54 missed registration and five missed Ethernet join.

For example, on radio-only seed 3 at 60 s with leader and parent offsets
of 0.5 and 3 s, fixed retries yielded promotion at 233.6 s and receipt at
243.4 s after the cut. The 240 s remaining grant covered the join.
Adaptive retries lost both direct links earlier but promotion took
241.6 s. A new grant was required and receipt took 253.4 s. The tests
change neither firmware probe policy nor the five-minute permission.

### Why promotion still misses the deadline

We repeated the 600 simulated cuts above with read-only observations
of the leader's router table every 100 ms. Every recovery trace matched
the previous run after excluding the new observation line. The pinned
OpenThread implementation checks three conditions before releasing a
router ID in `mle_ftd.cpp`. The leader must have no next hop, the
direct link cost must have reached the maximum and the router entry's
age must be at least 90 seconds.

In every trial the age reset twice. The first reset coincided with
the direct link losing finite cost. The indirect route remained and
its cost increased. The second reset coincided with loss of the final
next hop, consistent with the update in `router_table.cpp` that clears
the next hop and sets the last-heard time. Age here measures a router
table timer. It does not imply a packet arrived from the powered-off
primary.

The trace records the first tick after the last finite direct cost
(`finite_until_ms`) and the last available next hop (`via_until_ms`).
`age_ms` comes from the last sample before removal, one tick earlier
than the removal timestamp. Across all 600 cuts, removal followed the
loss of the final next hop by 90.0–91.0 seconds. With five-second
probes and one-second retries, both neighbors reported zero outgoing
quality at 3.6 seconds, yet the leader lost its final next hop only
85.2–145.4 seconds after the cut. A next hop lasting to second 120
leaves no time for promotion before the remaining 210 seconds expire.
That threshold accounted for 56 of the 59 late promotions (30 default,
26 radio-only). Three more missed promotion during the final timer
tick. Seven other trials missed listener registration and one missed
the Ethernet join.
Physical trials still need separate observations of route loss,
promotion, listener registration and delivery.

## Passive Ethernet observation

The experimental `--mdns` and `--bbr` profiles include this monitor. On an isolated lab link with routing active, use `lab mld on`,
then `lab mld status` to inspect aggregate membership, report, join,
leave and capacity counters. Use `lab mld off` to erase the observations.
Disabling routing or changing the routing generation invalidates the
session, even if routing restarts before the next packet. Restart the
monitor explicitly.

The passive monitor uses one slot per group across all reporting hosts.
`leaves` counts observed in-scope leave records and Done messages. These
do not shorten membership because the monitor cannot query remaining
listeners. A group may therefore remain visible for 260 seconds after
the last report. `queries` counts accepted queries and `querier=1` means
one arrived within the last 260 seconds. Without periodic queries,
memberships can expire even if hosts are still listening. `rejected`
includes oversized candidates and parser failures. The hook can also
see unrelated multicast with a Hop-by-Hop header and hop limit one.

The lwIP input hook copies at most 1,500 bytes on the TCP/IP thread,
including split buffers, and leaves the original packet with lwIP.
The monitor observes only traffic delivered to the interface. It does
not join additional groups, send queries, or forward traffic. The switch
or Ethernet controller may filter reports before they reach the hook.
Host tests cover the input path. Hardware capture remains open.

## Standalone host tests

The host suite runs listener and MLD tests under sanitizers. To run both the listener
tracker and MLD snooper tests standalone from the repository root (using an
ignored scratch directory such as `build-ag-mld`):

```bash
mkdir -p build-ag-mld
cc -std=gnu11 -Wall -Wextra -Werror -I main tests/listeners.c main/listeners.c -o build-ag-mld/test-listeners
build-ag-mld/test-listeners
cc -std=gnu11 -Wall -Wextra -Werror -I main tests/mld.c main/mld.c main/thread_listeners.c main/listeners.c -o build-ag-mld/test-mld
build-ag-mld/test-mld
```

The host suite runs the snapshot handoff under ASan and UBSan. To run it separately, use

```bash
cc -std=gnu11 -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer \
    -Wall -Wextra -Werror -I main tests/listener_snapshot.c main/listener_snapshot.c \
    main/thread_listeners.c main/listeners.c -o build-ag-mld/test-listener-snapshot-san
build-ag-mld/test-listener-snapshot-san
```

Sanitizer check (ASan + UBSan):

```bash
cc -std=gnu11 -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer \
    -Wall -Wextra -Werror -I main tests/listeners.c main/listeners.c -o build-ag-mld/test-listeners-san
build-ag-mld/test-listeners-san
cc -std=gnu11 -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer \
    -Wall -Wextra -Werror -I main tests/mld.c main/mld.c main/thread_listeners.c main/listeners.c -o build-ag-mld/test-mld-san
build-ag-mld/test-mld-san
```

## Design summary

### Fail-closed initialization and bounded memory

- `struct mcast_tracker` stores all state in fixed-size arrays
  (`MCAST_MAX_LISTENERS = 32`, `MCAST_DEDUP_CAPACITY = 32`) with zero dynamic
  allocation and no global mutable state.
- `mcast_tracker_init()` validates configuration bounds and starts with
  forwarding disabled (`mcast_is_enabled() == false`). An invalid config or
  zeroed uninitialized struct fails closed.
- Per-link fairness (`max_per_link`, default `16`) prevents listener churn on
  one interface from starving registrations on the opposite interface.
- All timestamps are caller-supplied monotonic milliseconds (`uint64_t now_ms`).
  Expiries use elapsed-time arithmetic (`now_ms - start_ms >= duration_ms`) so
  timestamps near `UINT64_MAX` cannot overflow. Backwards clock jumps are
  clamped to the last observed timestamp and counted in `clock_regressions`.
  Invalid joins, invalid link arguments and disabled forwarding decisions
  do not advance the clock. Use a trusted monotonic clock. A future timestamp can stall expiry until
  the clock catches up. Reinitialize the tracker on clock resets, a change
  of routing identity or an implausible clock jump.

### Listener lifecycle (`join`, `leave`, `prune`)

- Entries are keyed by `(link, group[16], listener_id)`.
  - Pass `listener_id = 0` for aggregate link-level tracking (for example,
    OpenThread Backbone Router MLR table summaries or aggregate MLD state).
  - Pass distinct non-zero `listener_id` values to track independent subscribers
    so one subscriber leaving does not cut off another subscriber in the same
    group.
- Re-joining an existing `(link, group, listener_id)` refreshes its lifetime in
  place, even when the table or link cap is full.
- Zero TTL is rejected (`MCAST_ERR_INVALID_TTL`). Lifetimes above `max_ttl_ms`
  (default 1 hour) are clamped so no entry can persist indefinitely.
- When a link or total table reaches capacity, expired entries are pruned first.
  Active entries are never evicted by new joins; excess joins fail with
  `MCAST_ERR_FULL` and increment `listener_full`.
- `mcast_leave_group()` removes all listeners for `(link, group)`.
  `mcast_shorten_ttl()` and `mcast_shorten_group_ttl()` cap the remaining TTL
  of existing active listeners (used for MLD Last Listener Query Time grace)
  without creating absent entries or extending shorter lifetimes.
  `mcast_clear_link()` removes all listeners on one link (for Ethernet cable
  loss or Thread detach/dataset changes), or on both links for `MCAST_LINK_NONE`.
- `mcast_next_expiry_delay_ms()` reports the earliest remaining listener expiry
  for scheduling timer wakeups.

### Ethernet MLDv1/MLDv2 snooping (`main/mld.h`, `main/mld.c`)

`mld_process_packet()` connects validated Ethernet-side MLDv1 (RFC 2710) and
MLDv2 (RFC 3810) messages to `struct mcast_tracker` while keeping forwarding
disabled by default:

- **Strict cross-link isolation**: only `MCAST_LINK_ETHERNET` ingress is
  accepted. MLD packets arriving on `MCAST_LINK_THREAD`, `MCAST_LINK_NONE`, or
  invalid link values fail closed with `MLD_ERR_WRONG_LINK` without touching
  tracker state or advancing its clock. Accepted Ethernet reports update only
  `MCAST_LINK_ETHERNET` listeners (enabling Thread → Ethernet once forwarding
  is enabled) and never affect `MCAST_LINK_THREAD` listeners. Raw MLD control
  packets are always denied by `mcast_decide()`.
- **Two-pass atomic validation**: before mutating tracker state, the snooper
  verifies IPv6 version/length (`<= 1500` bytes, tolerating trailing Ethernet
  padding), `hop_limit == 1`, Hop-by-Hop Options with a single RFC 2711 Router
  Alert (`0x0000`) immediately followed by ICMPv6 (`58`), ICMPv6 code `0`,
  RFC 8200 pseudo-header checksum, link-local source address (with RFC 3590
  `::` allowed on Reports only, never on Queries or MLDv1 Done), exact RFC
  destination address (`ff02::16` for MLDv2 Report, `ff02::2` for MLDv1 Done,
  reported group for MLDv1 Report, `ff02::1` or queried group for Queries),
  bounded record count (`<= 64`), and exact MLDv2 record framing. Any framing
  error rejects the entire packet atomically.
- **Scoped group filtering**: out-of-scope records common in real host reports
  (such as mDNS `ff02::fb`, solicited-node `ff02::1:ff...`, realm-local
  `ff03::1`, SSM `ff3x:0000::/32`, or global groups above `cfg.max_scope`) are
  skipped and counted without aborting valid scoped records in the same report.
- **Standalone tracker modes**: outside passive observation, by default (`track_per_host = true`),
  each Ethernet `fe80::` host receives a deterministic non-zero 64-bit
  `listener_id`, so one host's MLDv2 `CHANGE_TO_INCLUDE(0)` /
  `MODE_IS_INCLUDE(0)` leave does not disrupt other subscribers in the same
  group. For MLDv1 Done (RFC 2710 report suppression) and aggregate mode
  (`track_per_host = false`), `leave_grace_ms` (default 2 s LLQT) shortens
  remaining TTL via `mcast_shorten_group_ttl()` / `mcast_shorten_ttl()` and
  sets `result.query_needed` with `result.query_group` so an integrated caller
  can emit a Group-Specific Query. `BLOCK_OLD_SOURCES` and unknown record types
  are ignored conservatively in `(*, G)` tracking, and unspecified `::` leaves
  never remove named `fe80::` hosts or aggregate memberships.
- **Queries**: valid MLDv1 and MLDv2 General and Group-Specific Queries record
  the external querier address/timestamp (`mld_reset_querier()` clears it on
  link loss) without adding, removing, or extending listeners.

### Safe scope and packet restrictions

Every listener join and every packet evaluated by `mcast_decide()` enforces
RFC 4291, RFC 3306, RFC 3956, and Thread border-router scope boundaries:

- **Always denied scopes**: `0x0` (Reserved), `0x1` (Interface-Local), `0x2`
  (Link-Local: `ff02::1`, `ff02::2`, mDNS `ff02::fb`, MLDv2 `ff02::16`,
  solicited-node), `0x3` (Realm-Local: Thread mesh-local `ff03::1`, MPL
  `ff03::fc`, `ff33::/16`), unassigned scopes (`0x6`, `0x7`, `0x9`–`0xD`), and
  `0xF` (Reserved).
- **Forwardable scopes**: `0x4` (Admin-Local), `0x5` (Site-Local), `0x8`
  (Organization-Local), and `0xE` (Global), bounded by `cfg.max_scope`. The
  default `max_scope` is `MCAST_SCOPE_SITE_LOCAL` (`0x5`), which permits
  Admin-Local and Site-Local groups (including Matter RFC 3306 groups such as
  `ff35:0040:fd...`) while denying Organization-Local and Global unless opted
  in.
- **Multicast flags and group ID**: allows only valid flag nibbles (`0x0`
  permanent, `0x1` transient, `0x3` RFC 3306 prefix-based, `0x7` RFC 3956
  embedded-RP), rejects reserved group ID `0`, enforces `1 <= plen <= 64` with zero
  trailing prefix bits for `P=1`, and enforces RFC 3956 `riid` rules for `R=1`.
  The lab additionally requires the entire embedded prefix to lie within
  `2000::/3` or `fc00::/7`. Enabled OMR and mesh-local prefixes must be
  from those blocks and must differ. This local filter does not establish
  reachability. Source-specific groups require source lists and are rejected.
- **Source address hygiene**: permits only IANA routable unicast sources
  (`2000::/3` GUA and `fc00::/7` ULA), rejecting `::`, `::1`, link-local
  `fe80::/10`, deprecated site-local `fec0::/10`, IPv4-mapped `::ffff:0:0/96`,
  and multicast sources. When `cfg.has_mesh_local_prefix` is set, packets
  sourced from the Thread mesh-local `/64` (ML-EID/RLOC/ALOC) are also denied.
  With `cfg.has_omr_prefix`, only Thread ingress can use a source inside
  `cfg.omr_prefix` and Thread sources outside that /64 are rejected.
- **Framing and hop limit**: IPv6 only, payload within buffer and total IPv6
  length `<= 1280` bytes (trailing Ethernet padding is tolerated), and
  `hop_limit > 1`.
- **Protocol filter**: allows UDP (`17`) with `payload_len >= 8`, matching UDP
  length, non-zero destination port and a non-zero checksum, plus
  optional ICMPv6 Echo Request (`58`, type `128`, code `0`, enabled by default).
  Both protocols require a valid IPv6 pseudo-header checksum. The tracker
  checks exactly the declared payload, excluding link padding. A bad
  checksum increments `denied_protocol` before the listener lookup or
  duplicate cache insertion. Corrupt packets cannot evict valid entries.
  Extension headers, fragments (`44`), TCP (`6`), No Next Header (`59`),
  ICMPv6 errors, Echo Replies, MLD, and Neighbor Discovery are denied.
- **Egress listener check**: a packet arriving on `ingress` may only forward to
  the opposite link when that egress link has at least one active listener for
  the destination group.

### Duplicate suppression

- Only packets that pass all checks and are approved for forwarding are
  recorded in the bounded duplicate cache (`dedup_capacity`, default 32 entries;
  `dedup_window_ms`, default 2 s). Denied packets never populate the cache.
- Cache keys compare `src[16]`, `dst[16]`, `next_header`, and `payload_len`
  verbatim alongside a 128-bit SipHash-2-4 digest (two fixed domain-separated
  keys) over the IPv6 payload bytes.
- Keys intentionally exclude `ingress`, Hop Limit, Traffic Class, Flow Label,
  and trailing Ethernet padding so both same-link MPL retransmissions and
  cross-link reflections (for example, via a second border router decrementing
  Hop Limit) are suppressed.
- Suppression uses a fixed window from initial forwarding time rather than
  sliding on duplicate hits, so periodic identical packets outside the window
  are not permanently starved.
- When all dedup slots are active and unexpired, a new distinct forwarded
  packet evicts the entry with the earliest expiry (tie-breaking by oldest
  sequence number) and increments `dedup_evictions`.

## Limitations and remaining M4 integration

- **Profile isolation**. The passive images never forward multicast.
  The isolated `--btmf` image limits forwarding to one explicit grant.
  No profile sends MLD Group-Specific Queries.
- **No internal locking**: callers must serialize access to both `struct
  mcast_tracker` and `struct mld_snooper` (for example, owning both on the lwIP
  TCP/IP thread and never taking the OpenThread lock from packet hooks).
- **Remaining protocol pieces**: MLD querier transmission (when no external
  querier is present or `result.query_needed` is set), hardware validation of Backbone TMF and MPL
  encapsulation/decapsulation remain to be integrated.
- **Small fixed tables**: linear scans over up to 32 listeners and 32 dedup
  entries are intentional for deterministic embedded memory usage; larger
  deployments would need higher bounds or indexed structures.
- **Deterministic fixed SipHash keys**: suitable for bounded loop, retransmit
  suppression, and per-host MLD listener IDs on a local border router, not a
  randomized WAN DoS defense.
- **No hardware or Matter bench evidence yet**: physical commissioning,
  always-on and sleepy Matter devices, and wire captures showing link-local
  isolation are still required before marking Milestone 4 complete.
