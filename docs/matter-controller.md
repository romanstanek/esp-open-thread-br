# Direct Matter controller trial

Check the [device requirements](matter-device-readiness.md) before selecting lights.
Use the macOS controller on an isolated wired bench with two authorized
On/Off lights already attached to the test Thread network. One must be
always on and the other a sleepy end device. Establish their actual
radio roles, OMR addresses, commissioning windows, UDP 5540 service and
OnOff endpoint numbers independently. For a composed device, use the
light's endpoint number, even if it sits below another endpoint. The
controller checks the exact endpoint for a Boolean OnOff value after
commissioning and subscription. A wrong number can therefore leave a
fabric installed even when the pair command fails. Check the device and
saved fabric before retrying. The controller pairs over IP.
It does not provision Thread credentials, scan with BLE or discover peers.
The optional [group trial](#two-light-group-control) changes device settings.
Keep the active endurance network undisturbed.

## Prepare and verify

Run from the project root with Node.js 26 and npm. Preparation installs
the locked Matter.js dependencies under `build-matter-bench`, tests
address restrictions and runs two virtual lights over process-local
IPC. The basic trial places one light below an aggregator and checks
that neither the aggregator nor a missing endpoint can substitute for
the light. A separate replay enables long idle time (LIT) mode for one light.
A fresh controller process performs each operation using temporary
storage. No controller credentials are required for preparation.

Preparation also moves both virtual lights to a new /64 in four
separate trials. The first replays the original six commands and four
retained controls using their IPC payloads and synthetic Ethernet
paths. The second checks a registered long-idle light through two
Check-Ins. The third verifies multicast On/Off with the original group
after the move. A fourth trial moves the lights between group On and
Off and checks that both keep their state. Each trial starts with its own
temporary fabric.

Every controller result includes a `transport` field. The direct controller
reports `node-udp6`. Virtual lights report `ipc`, including when the harness
forwards their datagrams through simulated routers. Keep the two sets of
results separate. The label records the selected network adapter and cannot
establish that a physical light or a specific router carried the traffic.

```sh
tools/matter-bench.sh prepare
umask 077
mkdir -m 700 -p private/matter-controller
```

Create `private/matter-controller/network.json` with mode 0600. Substitute
actual values for every example below. The controller must own the wired
ULA on exactly one interface. Use two distinct addresses on the same
Thread /64 and a separate wired /64.

Before every physical action, including pairing, the Mac checks the
interface type, carrier, MAC, address ownership and route to each
selected peer. Each route needs `UP` and `GATEWAY`, a link-local next
hop scoped to that interface and either the exact peer host route or
its Thread /64. A default route or a route flagged `REJECT`, `LOCAL`
or `BLACKHOLE` fails. A light address or next hop belonging to the
selected Mac interface also fails. A cached host route cannot establish which router
advertised the prefix. The Mac repeats these checks after reading the
pairing input, after controller startup, before commissioning or
actuation and before reporting success. It refreshes the interface
inventory each time. A gateway change is allowed while the controller
retains the same wired interface, MAC and sole ownership of its address.
The checks do not advertise a service. They cannot detect a temporary path
change between observations. Confirm the physical path independently
with a tap. If a final check fails, inspect the device and fabric before
retrying because the action may already have taken effect.

```json
{
  "interface": "en0",
  "controller": "fd11::2",
  "port": 5550,
  "always_on": { "address": "fd22::3", "endpoint": 1 },
  "sleepy": { "address": "fd22::4", "endpoint": 1 }
}
```

Before opening either commissioning window, check the two paths together.

```sh
tools/matter-bench.sh preflight
```

This macOS command checks the prepared controller's direct dependency
versions, private workspace permissions, configuration, saved binding
consistency and wired routes for **both** lights. It reads no setup code,
opens no Matter session, sends no probe and creates no controller files.
A failure identifies the stage without printing addresses or file contents.
If the workspace is busy or has an unfinished renumbering, resolve that
condition before repeating the check. Never remove a lock from a running
controller.

The result is a snapshot. It cannot prove UDP delivery, the origin of a
cached route, endpoint identity, the saved fabric's authenticity or the
actual radio role of either device. Each physical command still rechecks
its selected paths. Use exact integers for the controller port and endpoint
numbers. The two devices can use the same endpoint number.

Keep this directory dedicated to one trial. Its contents include fabric
keys. Back up the complete directory privately while the controller is
closed. The runner refuses links, shared files, changed bindings and a
missing or changed saved fabric. Even changing the spelling of a bound
address requires review. Before starting a restored peer, the controller
checks the SDK's stored operational address against that role's OMR
address and UDP port 5540. It checks again after subscription and before
reporting success, including for newly paired devices. This prevents
swapped records from passing a joint watch even though its socket allows
both addresses. If a peer renumbers, stop and verify its identity and
stored address independently. Never delete the store to retry a pairing.
Only use this tool with known test devices. It rejects hard attestation
errors and permits SDK warnings, including unavailable offline trust
data. It cannot establish production device trust.

## Pair and check both paths

1. Use the [two-peer grant](application.md#automatic-matter-pair) on both
   routers. Check counters, remaining time and two live peers on each.
   Keep both paths available throughout pairing. The grant expires after
   five minutes. Repeat explicitly as needed and record each renewal.
2. Open the commissioning window on the intended device only. Give the
   corresponding command its numeric Matter setup PIN through redirected
   standard input. Use a protected source outside the checkout. Never pass
   the PIN in command arguments, configuration or logs. A manual pairing
   code or QR payload is a different input format. Supply one to eight
   ASCII digits, optionally followed by LF or CRLF, then close the
   input. The setup watchdog remains active while a pipe is open.
3. Pair the other device in its own window. Save the returned role,
   action, fabric fingerprint prefix, subscription status and before/after
   values privately. Each pairing permanently adds a fabric to the device.

```sh
tools/matter-bench.sh always_on pair < "$AWAKE_PIN_FILE"
tools/matter-bench.sh sleepy pair < "$SLEEPY_PIN_FILE"
```

Verify the [sleepy Thread child](sleepy-child.md) on its parent before and
after the operation. A sleepy child may operate without Matter LIT mode. For a peer
operating in LIT, pairing also waits up to 30 seconds after subscription
for Check-In registration. Later operations require the registration to
survive restart. Before shutdown the controller asks the peer to close
its secure session. A stale subscription on the light can suppress the
next Check-In if that request is lost. A successful local close does
not confirm remote receipt. Verify the subsequent wake and response on
the bench. Record missed wakes and timeouts before any manual trigger.
The virtual replay triggers wake transitions in software while the
network stays reachable. It cannot measure radio sleep or wake latency.

The offline `--lit-cold` test clears only the virtual light's cached
controller address after session closure. A wake then fails to reach
the controller despite retained registration. The fixture restores the
address explicitly and triggers another wake. This test does not
simulate a physical reboot or DNS resolution. On macOS, preparation
also runs `--lit-resolve` with a synthetic controller fabric, the
macOS LocalOnly publisher and a test resolver. After the first failed
wake the fixture derives the controller's operational name from the
light's registration. It reads the SRV target and port and then the AAAA
record, injects this result into the simulated light's cache and triggers
a new wake. No advertisement leaves the Mac. This exercises the host
resolver and the protocol separately from real Thread discovery.

After a suspected missed close, use `sleepy status` to check recovery.
For a restored LIT registration, the controller polls for a subscription
for up to 150 seconds within its 180-second process deadline. Other actions
retain the 30-second polling window. A long wait for a read does not
queue a delayed switch command. These limits do not guarantee that the
device will wake or abandon its old subscription in time.

To check that a fresh Check-In preceded recovery, use a **previously
registered LIT peer**. Start a new process after the previous session
closes and save the status result separately from the command trial.

```sh
tools/matter-bench.sh sleepy status --require-check-in
```

Add `--advertise` if the device must rediscover the controller.
The `--require-check-in` option observes the pinned SDK's acceptance callback on the restored
sleepy peer and refuses Matter sends until it fires. A received packet
or recognized duplicate is insufficient. A premature send attempt
invalidates the check even if the SDK retries. A successful result
includes `check_in_before_send: true` and `check_in_accepted_ms` in
Unix milliseconds. The latter measures SDK acceptance on the controller.
It does not time the radio wake. Keep the independent device observation
and tap capture. This check does not apply to ordinary sleepy children
without LIT registration.

For each role, establish the initial state and command a transition.
The controller samples the initial value inside the On or Off action
so a report received while the action is queued cannot earn credit for
a transition. After the subscription shows the requested value, the
controller explicitly reads OnOff from that endpoint without a cached
version filter. Pair and status also require this read. Exactly one
decoded boolean report must match the requested endpoint, cluster,
attribute and any explicit peer ID. Matter.js can combine reports
before decoding and update local state during the read. The value
must agree with the local state
after the final subscription check. Loss of the last CASE session or
an inactive subscription during this observation invalidates the result,
even if the peer reconnects. The extra read needs an awake peer and can
fail after a command has already reached the device.

If an operation fails after the controller starts an On or Off invocation,
the CLI prints `Command outcome unknown` and exits without a success
record. Keep the original failure. After checking routes and grants,
run `tools/matter-bench.sh always_on status` or
`tools/matter-bench.sh sleepy status` for the affected light before
another actuation. If status fails, the state remains unknown. A fresh
status records the current value. It cannot prove which operation caused
it. Never infer that the light stayed unchanged from an absent reply.

Preparation exercises this distinction with the virtual always-on light.
A connection failure before dispatch left the light Off. In a separate
trial the light executed On once, then the harness suppressed its replies
and reports through process exit. Both controller processes failed and
returned no success record. Only the second issued the command warning.
Fresh status processes on the original fabric observed Off and On,
respectively. A separate explicit Off restored the light. The
[timed loss trials](application.md#missing-matter-acknowledgements)
also measure the SDK's retransmissions.

Observe the intended physical light and confirm that the other stays
unchanged. Repeat in the opposite direction. For `watch`, wait for
`waitingForChange`, then switch that light locally after one minute.
The controller waits up to 90 seconds for the changed value. The
process watchdog allows 180 seconds for setup. At readiness it starts
a new 120-second timer covering observation and up to 30 extra seconds
for cleanup. A slow setup can consume much of the five-minute gateway
grant. Check its remaining lifetime before triggering a fault.

```sh
tools/matter-bench.sh always_on status
tools/matter-bench.sh always_on on
tools/matter-bench.sh always_on watch
tools/matter-bench.sh sleepy status
tools/matter-bench.sh sleepy on
tools/matter-bench.sh sleepy watch
```

For a short handoff, start `tools/matter-bench.sh both watch`. This
read-only action opens both subscriptions on one socket. Wait for
`waitingForChange`, perform the planned handoff, then switch both lights
locally within the same 90-second window. Both must end in the opposite
state. A reported reversal after the first change invalidates the watch
even if the light returns to the target. Repeated reports of the same
value are allowed. The check fails if the SDK signals an inactive subscription
during observation. The controller also checks for a usable CASE session
on each peer and records a gap if the last session closes. A sleepy
subscription can remain marked active after that closure. A later
reconnection cannot clear the gap. This check also applies to group
operations. Packet loss alone may leave both checks healthy.
Use the continuous capture below to verify timing and path. A longer outage
can exceed the watch window and needs a separate recovery trial.

After the authorized path change and again after recovery, repeat the
status, control and watch steps without pairing. Confirm the same fabric
prefix, independently verify the path with
[Ethernet captures](application.md#automatic-matter-pair) and compare
the times with grant counters. Each invocation starts fresh subscriptions. A reported
value alone cannot establish physical actuation or the device's sleep
behavior. A timeout or error can occur after pairing or actuation.
Inspect both devices and the saved state before taking further action.
Restore the lights to their initial states. End with `lab service off`
and check both live grant fields on each router. Retain the fabric for
the planned recovery tests.

## Move both commissioned lights to a new Thread prefix

Use this procedure only on an isolated bench after the endurance run.
Confirm each light's new address independently and check that both
devices are still on the original fabric. The controller does no
automatic address discovery. A change to just one peer or a move
within the same /64 is outside this procedure.

1. Close the controller and back up the entire private workspace.
   Leave `network.json` unchanged. Create a private mode 0600 copy
   named `network-next.json` alongside it and edit only the two peer
   addresses. Use distinct addresses on one new /64. Keep the wired
   controller address, interface, port, role assignments and endpoint
   numbers unchanged.
2. Check both Ethernet routes and explicitly grant both new addresses
   on the routers under test. An SRP restart does not grant access.
   Arrange for a registered long-idle light to wake and reach the
   controller at its existing address. A surviving subscription may
   delay Check-In beyond the three-minute command deadline.
3. Outside the command captures, run the following checks. No setup
   PIN is needed. Use the optional publication procedure below if a
   light needs to resolve the controller.

```sh
tools/matter-bench.sh both renumber &&
tools/matter-bench.sh always_on status &&
tools/matter-bench.sh sleepy status
```

The runner verifies both stored peer records on a private copy, opens
fresh CASE sessions to the new addresses and requires two live
subscriptions. It sends no On/Off command during migration. Check for
`subscribed: true` and the original fabric fingerprint prefix. After
shutdown and route checks, the verified copy replaces the working
store. The previous store and both configuration files remain in a
private `.renumber-previous-*` archive. A complete pair of group receipts
moves with the binding. Verify multicast delivery separately.

Only one runner may use this workspace. A failed attempt can advance
a light's Check-In state. Never run the archive or candidate independently,
remove markers to force a retry, or restore an older controller alongside
a live one.

### Finish an interrupted promotion

The runner writes a private `.renumber-pending/promotion.json` only
after both subscriptions succeed, the SDK closes, the final interface
check passes and the original store still matches its initial digest.
If interrupted during promotion, the active store may contain files
from different generations. Normal commands refuse to open it.

1. Confirm the original controller has exited. Preserve the entire
   workspace, including hidden directories. Leave the original in place.
   Recovery requires the original filesystem identities. If
   `.bench-running` remains, or there is no complete journal in the
   pending directory, stop and inspect the workspace. A forced kill
   or power failure can leave this state.
2. For an interrupted journaled promotion with the lock released,
   run `tools/matter-bench.sh finish-renumber` on the original machine.
   This command opens no network or controller sessions. It validates
   the original and staged file identities and contents, the archive
   and the exact sequence of completed moves. It only finishes the
   remaining moves forward. The last move preserves the journal in
   the archive's `proof/` directory and removes the pending marker.
   If verification fails, preserve the files for inspection. The
   journal detects inconsistent files in a trusted private workspace.
   It does not authenticate independently supplied files.
3. Recheck Ethernet paths and grants. Run both individual status
   commands above and check the fabric prefix, subscriptions and
   observed device states before issuing any further commands.

The offline test `node build-matter-bench/bench-test.mjs --group-recover`
interrupts promotion just after installing the verified SDK store.
It checks that group control is refused until recovery, then reconnects
both virtual lights and exercises their existing group on the new /64.

Finally, [capture the four retained controls](#replay-controls-after-a-thread-prefix-change)
and observe both physical lights.

## Publish a controller for a cold Check-In

The direct controller normally suppresses mDNS. A registered light
that lost its cached controller address may need operational DNS-SD
to send its next Check-In. On an isolated macOS Ethernet bench, use
the optional flag with an existing fabric. Start with a read.

```sh
tools/matter-bench.sh sleepy status --advertise
```

This publishes the controller's operational instance and fabric subtype
under `_matter._tcp.local.`, with its bound UDP port and a host AAAA for
the configured wired ULA. It exposes the compressed fabric ID, node ID,
MAC-derived hostname and address on the selected link. Keep captures
private. The publisher requires a running controller socket, rejects
automatic renaming and checks wired address ownership throughout.
The controller blocks new sends until registration is ready and after
it observes publisher or socket loss. A failed withdrawal also fails the
operation. The flag is unavailable for pairing. It does not enable
peer scanning or change stored credentials.
A publisher error can follow an already executed command. Check device
state before deciding whether to retry.

Enable the reverse discovery proxy on the test routers. Use a separate
Thread client to confirm that the operational name resolves to the
intended host and port while the publisher is active. Confirm that its
AAAA is the exact wired ULA in the grants. Record the light's wake and
Check-In separately and verify that the service expires or is withdrawn
after shutdown. A device may retain a cached address, skip discovery or
miss the brief advertisement. A successful local registration alone
does not prove that the light rediscovered the controller.

### Confirm the controller from a separate Thread client

Obtain the expected operational instance from the test fabric or a
private, independent wired observation. Verify the wired MAC, bound
port and ULA on the controller, and get the router mesh-local EID
from `ot ipaddr mleid`. Save those values before checking the client
response. For example, `private/controller-expected.json` might contain

```json
{
  "instance": "0123456789ABCDEF-0000000000000001",
  "server": "fd33::1",
  "mac": "02:11:22:33:44:5a",
  "ipv6": "fd11::2",
  "port": 5550
}
```

While the controller advertises, substitute the exact instance and EID
in this command on the independent Thread client.

```text
ot dns servicehost INSTANCE _matter._tcp.default.service.arpa. SERVER 53
```

Keep just the echoed command and its full response through `Done` in
`private/controller-dns.txt`. Remove prompts. Use mode 0600 for both files.

```sh
python3 tools/matter_dns.py private/controller-dns.txt private/controller-expected.json
```

Repeat for the survivor and restored gateway with separate expected
files and transcripts. The check covers the explicit DNS server,
instance, MAC-derived host, address, port and positive record lifetimes.
An empty CLI TXT list cannot prove the wire encoding. Correlate with
the independent tap and check the device itself for a fresh lookup.
An answer to the observer cannot establish what the light queried.

## Two-light group control

Use a dedicated test fabric with two commissioned lights that support
Groups, Group Key Management and Access Control. This procedure changes
both lights permanently until the test fabric or its group settings are
removed. Record the initial state of both lights. Confirm they can be
controlled separately, put both in the off state and keep the two-peer
unicast grants current throughout the test. Allow no concurrent device
or fabric changes. Never use a production fabric for this procedure.

```sh
tools/matter-bench.sh both enroll-group
```

Enrollment checks both peers for existing group records on this fabric
before installing a fresh key set with ID 1, mapping group 0x1234 and
adding the configured endpoint on each light. It preserves the existing
access list and adds group Operate permission only for that endpoint's
OnOff cluster. The controller requests fresh records before writing,
checks for intervening changes and reads back both peers at the end.
It checks the wired path to both lights immediately before the local
group write and before each remote key, mapping, membership and access
list write. If a check fails, earlier writes can remain in place.
These writes are unconditional. Keep exclusive access through shutdown. The SDK stores controller
keys in the private workspace. The `group-started.json` marker prevents a
second enrollment attempt. A successful shutdown also produces
`group-ready.json`. If enrollment fails, inspect both devices and the
controller store before any repair. The writes are separate and a
failure can leave partial membership. Keep both markers intact.

Use the returned `group` IPv6 address in the
[automatic multicast procedure](multicast.md#multicast-with-automatic-routing).
Confirm the intended primary, both listener registrations and the
specific wired source. Grant only that group on UDP 5540. Check the
unicast grants again. Capture both links before issuing each command.

```sh
tools/matter-bench.sh both group-on
tools/matter-bench.sh both group-off
```

Run the second command after independently confirming the first result.
Each invocation reopens the fabric, establishes both unicast subscriptions
and checks group membership, access and key metadata. Both lights must
start opposite the target. The controller permits one encrypted group
datagram on the configured interface with multicast hop limit 8. It
requires one reported change per light within the observation window
and checks that both subscriptions are still active. A timeout can
follow successful actuation. Check both lights before deciding how to
restore their states.

### Inspect an uncertain group outcome

A `group report timeout` means at least one expected state change was
missing at the 30-second deadline. The count (for example, `1/2 changes
observed`) includes only lights with exactly one change to the target
after transmission and within the deadline. It measures subscription
reports. The command may have reached neither,
one or both lights. Do not infer that a retry is safe. Preserve the failed
attempt separately and verify both physical states.

After the wired routes and both unicast grants recover, check the
existing enrollment in a fresh process. If addresses changed, follow
the [migration procedure](#move-both-commissioned-lights-to-a-new-thread-prefix)
first. Keep this traffic outside the individual group command captures.

```sh
tools/matter-bench.sh both group-status
```

After a failed group invocation the CLI directs the operator to this
command, including when the warning follows a partial report count.
It opens both unicast subscriptions, checks the saved group address,
membership, access lists and key metadata, and explicitly reads OnOff
from each endpoint. Each read must agree with the initial subscription
value for that role. Mixed states are valid. Both must stay stable during
the check. It does not enable a group send, issue an On/Off command or
repair missing membership. A missing enrollment receipt or failed
membership check stops the operation. This checks current state only.
It cannot establish which command caused a change. The controller never
resends a group command automatically.

In the Nexus `--group-partial` trial, a fresh group-status process
identified the sole light that switched in each direction. The
controller refused both group On and group Off while states differed.
An explicit unicast Off restored the virtual pair. In `--group-outage`,
neither light received the group Off at primary loss. Fresh reads
found both still On after takeover and a prefix change. Both trials
passed with seed 3 in radio-only and TREL-enabled builds. They use
encrypted Matter.js group traffic with simulated Thread delivery and
virtual devices.

### Verify group commands on Ethernet

Save each successful command's JSON privately. For each invocation,
use one complete classic Ethernet pcap on the controller link, with
the tap clock synchronized to the controller to millisecond precision.
Include setup and shutdown. Use an isolated capture with no other Matter
traffic from the controller. Run the following once for each capture.

```sh
python3 tools/matter_group_wire.py CAPTURE HOST ALWAYS_ON SLEEPY \
    --macs HOST_MAC A_MAC B_MAC --command RESULT_JSON
```

The verifier matches one encrypted UDP payload on the expected group,
VLAN, source port and hop limit. It checks the pinned SDK's public
header flags, the sequence of unicast payloads in each direction for
each light and an inbound datagram after multicast by the time each
subscription changes. The controller requires each change after the
socket send completes and within 30 seconds of invocation. The output
lists gateway counts for unicast and elapsed milliseconds in always-on,
sleepy order. Keep the endpoint in each state record. Older results
without endpoint numbers cannot establish continuity and are rejected.
Each light needs fresh encrypted unicast traffic in both directions
before the group command and a fresh encrypted return afterward by the
recorded change time. Retransmissions count toward digests but cannot
supply those observations again, even across the two captures. An
encrypted inbound packet could be an acknowledgment.
The capture alone cannot identify a report or prove actuation.

To compare On before removal of A with Off after B has taken over
and the grants have been renewed, keep the same MAC labels throughout.

```sh
python3 tools/matter_group_wire.py ON_PCAP HOST ALWAYS_ON SLEEPY \
    --macs HOST_MAC A_MAC B_MAC --command ON_JSON \
    --after OFF_PCAP OFF_JSON --survivor b
```

Use `--survivor a` for the reverse trial. The windows must be ordered
and disjoint. Opposite commands must use distinct payloads on the same
fabric, group, binding, port and VLAN stack. The departed gateway must
have carried some unicast traffic before removal. The survivor must
carry all unicast traffic for both lights in both directions afterward.
Ethernet multicast has no destination gateway MAC. Use independent
primary status and forwarding counters to identify the forwarding router.

Check the Thread capture and both devices independently. Verify one
delivery per member, no change on a nonmember and no link-local multicast
forwarding. Repeat after gateway replacement and explicit regrant on
the same fabric. Restore the initial states and revoke temporary grants
on both gateways. The controller does not remove membership or erase
the saved fabric.

### Keep the group across an OMR change

Capture group On on the original addresses, then stop that capture.
After the gateway change, independently check that both lights are
still on, identify both new preferred addresses and follow the
[controller migration procedure](#move-both-commissioned-lights-to-a-new-thread-prefix).
Keep migration traffic out of both command captures. Restore the
two-peer and multicast grants on the surviving gateway, confirm fresh
listener registrations and capture group Off. Do not repeat pairing
or enrollment to complete this trial.

```sh
python3 tools/matter_group_wire.py ON_PCAP HOST OLD_ALWAYS_ON OLD_SLEEPY \
  --macs HOST_MAC A_MAC B_MAC --command ON_JSON \
  --after OFF_PCAP OFF_JSON --after-peers NEW_ALWAYS_ON NEW_SLEEPY --survivor b
```

Require `renumbered` to be true. Each pair must share its own Thread /64.
The replay checks each ordered address binding and rejects UDP 5540
traffic between the controller and either address from the other phase.
Keep the wired controller, source port, group, fabric, per-role endpoint
numbers and VLAN stack unchanged. Verify physical state and device
identity separately. A matching log cannot establish which router sent
the multicast onto Thread.

### Replay with virtual lights

`prepare` matches IPC traffic against synthetic Ethernet captures and
tests damaged and incomplete evidence. In `transit` the encrypted
command also traverses host-built lwIP with a simulated listener.
The disabled grant and immediate duplicate must both drop.

With ESP-IDF active, run `tools/test-return-path.sh` both with and
without `--radio-only` to prepare both Nexus builds. After `prepare`,
run `tools/matter-bench.sh group-nexus`. The simulator injects the
accepted On payload before primary loss and Off after takeover. It
requires both UDP receipts and a new sleepy-child poll. Separate
synthetic probes cover awake-only, primary loss and sleepy-only
delivery. Nexus rebuilds the UDP packets with its own hop limit.
Only the encrypted command bytes cross both harnesses. Subscription
reports stay on IPC. The harness holds Off until takeover, so this
trial cannot measure real outage latency or prove delivery during an
outage. Physical listener registration and radio delivery remain open.

The `--group-switch` case in `prepare` checks two complete synthetic
captures. In `transit`, `--group-switch-transit` also moves real Matter.js
unicast datagrams from split A/B forwarding to B in both directions
through two host-built lwIP instances. The multicast bridge runs separately
per command. Before Off it replaces the Thread /64 under an active
grant and requires rejection until explicit regrant. The `group-nexus`
runner adds `--group-switch-nexus` on seed 3 for both builds. It sends
the accepted encrypted group payloads through simulated MPL and sleepy
polling. The unicast bridge and Nexus have separate addresses and clocks.
These timings describe the individual simulations only.

The additional `--group-outage` trial uses an actual Matter.js Off
datagram for the loss step instead of a synthetic probe. Nexus injects
it at the survivor immediately after primary power loss. Neither
simulated receiver may see it before takeover. The controller must
time out with no success record and no state transition. The simulator
signals takeover only after the listener and forwarding permission are
active. A separate negative probe checks an expired standby reservation
before the fixture renews it.

After renumbering, the fixture runs `both group-status` on the original
fabric and requires both virtual lights to remain on. Only then does it
start a separate Off command. Reusing the dropped bytes fails the trial.
This is a test harness decision for controlled virtual devices. An
operator must assess any physical retry independently. The controller's
real-time 30-second wait runs concurrently with the simulated clock.
Their difference is not a measurement of physical downtime.

The `group-nexus` runner also exercises `--group-partial` with seed 3
on both the radio-only and TREL builds. Both virtual lights belong to
the Matter group. In each of the two windows below, one encrypted
group On datagram reaches only the active Thread listener.

| Simulated delivery window | Always-on light | Sleepy light |
| --- | --- | --- |
| Before the second Thread listener joins | On | Off |
| After gateway recovery and the always-on listener leaves | Off | On |

Each attempt must time out after 30 seconds. A fresh `both group-status`
process checks the mixed state on the original fabric. The controller
must refuse both `group-on` and `group-off` without sending another
multicast. The fixture sends a unicast Off to the light that turned on
and verifies both are off before continuing. These checks exercise
virtual devices and simulated Thread delivery only.

To repeat the outage and partial delivery cases after preparation and the two Nexus builds,
run from the repository root with the ESP-IDF environment active.

```sh
bash tests/matter_transit.sh
bash tests/matter_group.sh
for build in build-ot-radio build-ot-return; do
  python3 tests/matter_outage.py "$build" || exit 1
  for seed in 1 3 56; do
    OT_NEXUS_SEED="$seed" OPENBR_MLR="$PWD/$build/openbr-mlr" \
      node build-matter-bench/bench-test.mjs --group-outage || exit 1
    OT_NEXUS_SEED="$seed" OPENBR_MLR="$PWD/$build/openbr-mlr" \
      node build-matter-bench/bench-test.mjs --group-partial || exit 1
  done
done
```

## Match commands to the wired path

Plan this capture **before pairing**. Use the private store, grants and
independent device checks above. Begin with both lights off. Keep an
isolated controller-side tap running on the same clock as the controller.
Save one command's JSON output per line to a new private log, in order.
For each light run `pair`, `on`, then `off` exactly once, with no other
controller operations during the capture. The two roles can interleave.
Avoid overlapping processes and confirm each physical transition.
Keep status checks and watch sessions in separate captures. Do not pair
a commissioned light again to recreate missing evidence.

For example, if A forwarded all requests and B returned all replies,
run the following against the six records and classic Ethernet pcap.

```sh
python3 tools/matter_commands.py private/initial.pcap "$CONTROLLER" "$AWAKE" "$SLEEPY" \
  --macs "$HOST_MAC" "$A_MAC" "$B_MAC" --expect-path a b --commands private/initial.jsonl
```

After a fault or restoration, capture four operations on the same fabric.
Start with both lights off and run `on` then `off` for each role without
pairing. For a recovery using B in both directions, run

```sh
python3 tools/matter_commands.py private/recovery.pcap "$CONTROLLER" "$AWAKE" "$SLEEPY" \
  --macs "$HOST_MAC" "$A_MAC" "$B_MAC" --expect-path b b \
  --commands private/recovery.jsonl --retained-from private/initial.jsonl \
  --paired-capture private/initial.pcap --paired-path a b
```

The second invocation checks continuity with the earlier results.
It replays the original six commands on path A/B before checking the
four recovery commands on path B/B. Keep both captures on the same tap
with the same three MAC identities and VLAN stack. Priority may change,
but the tag types, nesting and VLAN IDs must match. Check for `paired_capture_verified`
in the report. Keep the original capture and its separate replay result.
By default the checker requires one endpoint per role, the same address binding, port and fabric,
a subscription, and reported state changes. Each command requires an
outbound encrypted unicast packet followed by an inbound encrypted
unicast packet in capture order. The checker requires nonzero session
IDs and room for the exchange header and authentication tag. It cannot
verify the tag or read the encrypted command. During pairing this
exchange must follow a matching public Secure Channel parameter request
and response. Either datagram can repeat within its pairing command.
Reusing either across lights fails the check, even when the subsequent
encrypted traffic differs. These parameter messages are rejected during control. Each direction has a count
and SHA-256 digest over the ordered UDP payloads, each prefixed with its
two-byte big-endian length. Retransmissions contribute to counts and
digests. They cannot supply either half of a fresh exchange if already
observed for either peer in either direction in either capture. If the addresses
are unchanged and the earlier capture is unavailable, omit both
`--paired-capture` and `--paired-path`.
That weaker comparison can reject a repeated whole direction using the
earlier log but cannot detect individual datagrams reused across runs. Missing or extra traffic, reordering within
a direction, or a path change can invalidate this strict observation.
Keep the logs private. The CLI requires `node-udp6`. Packet matching
correlates observations but cannot authenticate a log, establish the
device's Thread role or prove physical actuation.

### Record both gateway grants during commissioning

For an isolated two-gateway run, use this optional console-owner helper
in place of manually issuing `lab service matter`. Only use it with
exclusive control of both consoles and both service policies. Establish
which console maps to MAC A and MAC B independently. Verify the firmware
and gateway identities before and after. Both automatic routers must
have ready routes with standard ND timing, reverse echo off and no active
service grant. Leave endurance testing undisturbed.

Add `tools` to the console owner's Python module path. Bind
`exchange(label, command)` to the existing serial sessions using labels
`a` and `b`. Return complete echo-free outputs without prompts and bound
each exchange to two seconds. The ownership callback must check that
the console owner still holds both reservations. Supply the controller
and peer addresses as in the current network configuration.

```python
from ipaddress import IPv6Address
from matter_grants import GatewayPair, window

pair = GatewayPair(build_root, expected_report_sha256, ('mp10', 'p4'))
endpoints = tuple(map(IPv6Address, (controller, awake, sleepy)))
with window("private/grants-01.jsonl", endpoints, port, exchange,
            exclusive=holds_both_reservations, pair=pair):
    run_planned_controller_commands()
```

For a qualified trial, supply the retained fleet checkout and its
independently recorded report digest after `qualify_fleet.py --check`.
The board order corresponds to A and B. Keep one `GatewayPair` for every
window in the same capture. This selects `lab status` in place of
`lab stats` so each read includes firmware and boot identity alongside
the grant counters. Both boards must be distinct, share a channel and
partition and have different router locators. Role, locator, radio,
firmware and boot ID must remain stable for each board. Each later window
requires the same socket and peer addresses and the preceding closing
grant and service totals. An incomplete window stops further grants on
that object. Prepare a new pair object for a separate recovery capture.
When replaying both sets of logs together, a gateway that has stayed up
must retain its radio and channel and its grant and service counters
cannot decrease. A new boot ID permits a reset on that gateway alone.

For these logs, append the same selection to each `matter_commands.py`
example below, including the paired replay when both sets of grant logs
are supplied.

```sh
--build-root "$BUILD_ROOT" --report-sha256 "$EXPECTED_REPORT_SHA256" --gateways mp10 p4
```

To correlate the lights with the Thread parent, plan
[timed parent observations](sleepy-child.md#replay-parent-observations-with-command-and-grant-logs)
before the first command. Use `--child-observations` on the current
capture and `--paired-child-observations` on the initial capture.

The report includes `gateway_boards` and `fleet_report_sha256`. A change
between separate commissioning and recovery captures may be intentional.
Review it independently. Legacy counter-only logs omit both the Python
`pair` argument and these CLI options. They cannot establish gateway
identity. Neither format proves which MAC belongs to which console.

The body runs only after both gateways acknowledge the exact two-peer
command and report a fresh five-minute grant. Keep the controller and
tap on the same clock as the console owner. Complete each controller
command inside one window, leaving time for the closing stats reads.
Split a long trial across fresh windows between commands. Keep one
continuous capture and one controller log. There is no automatic grant
renewal or command retry. The owner attempts `lab service off` and
checks both live fields for every attempted installation while ownership
holds, including after a timeout. If cleanup fails, check the actual
service state on both routers. Retain incomplete evidence privately.
The files contain addresses and are created exclusively with mode 0600.

Append the window paths in chronological order to the command for the
current capture. For example, for two windows during pairing and control:

```sh
python3 tools/matter_commands.py private/initial.pcap "$CONTROLLER" "$AWAKE" "$SLEEPY" \
  --macs "$HOST_MAC" "$A_MAC" "$B_MAC" --expect-path a b --commands private/initial.jsonl \
  --grants private/grants-01.jsonl private/grants-02.jsonl
```

Replay requires the same prefixes and counter continuity across windows.
It checks both routers' independent remaining times against the grant
command intervals with 250 ms tolerance, and rejects clock steps larger
than that between wall and monotonic observations. Each command must
fit between the opening and closing reads. Each gateway's service
request and reply increments must match its tap counts, including retries
and unused directions. Service errors or unreachable increments invalidate
this clean run. Firmware counts admission before output. Independent
controller and device evidence is still needed to show delivery. Console
observations alone cannot prove uninterrupted access between reads.
For retained controls, `--grants` covers the current four commands.
To verify the original six in the same replay, include the initial
capture and its grant logs. For example, after both gateways return
with B handling both directions, run

```sh
python3 tools/matter_commands.py private/recovery.pcap "$CONTROLLER" "$AWAKE" "$SLEEPY" \
  --macs "$HOST_MAC" "$A_MAC" "$B_MAC" --expect-path b b \
  --commands private/recovery.jsonl --retained-from private/initial.jsonl \
  --paired-capture private/initial.pcap --paired-path a b \
  --paired-grants private/grants-01.jsonl private/grants-02.jsonl \
  --grants private/recovery-grants.jsonl
```

Check that `paired_grant_windows` covers six commands and `grant_windows`
covers four. The last initial cleanup must finish before the first
recovery baseline on the shared wall clock. Each capture uses its own
addresses and expected path. After a prefix change also supply
`--paired-peers` as below. With a pinned pair, counters are also checked
across captures on each gateway whose boot ID is unchanged. Verify boot history
separately and use the single-capture handoff procedure during active
gateway loss.

### Replay controls after a Thread prefix change

Keep the original six-command log and capture. Record the preferred
addresses of both devices before and after the change. Verify which
physical light owns each address independently. Once both lights use
the new Thread /64, start a separate capture for the four retained
`on` and `off` operations. Keep the address change itself and any status
checks outside both command captures. Close any temporary migration
or status grants on both gateways before starting the recovery window.
Use a new `GatewayPair` for the new addresses even if neither board
rebooted. Keep the same A and B assignments and fleet digest.

For initial path A/B and recovery path B/B, supply the **new** addresses
positionally and the **original** addresses after `--paired-peers`.
Use always-on first and sleepy second in both pairs.

```sh
python3 tools/matter_commands.py private/renumbered.pcap "$CONTROLLER" "$NEW_AWAKE" "$NEW_SLEEPY" \
  --macs "$HOST_MAC" "$A_MAC" "$B_MAC" --expect-path b b \
  --commands private/renumbered.jsonl --retained-from private/initial.jsonl \
  --paired-capture private/initial.pcap --paired-path a b \
  --paired-peers "$OLD_AWAKE" "$OLD_SLEEPY"
```

This mode requires both captures. Look for `paired_capture_verified` and
`thread_prefix_changed` both set to `true`. Each peer pair must share one
Thread /64 and the two prefixes must differ. Interface identifiers may
change. The controller address, port, fabric, MAC assignments and endpoint
number for each role must stay fixed. Each log's binding must match its
own address set. UDP 5540 traffic between the controller and either
peer from the other address set invalidates that capture. Moving an
earlier encrypted payload to another address cannot make it count as a
fresh exchange. The replay cannot establish that the devices kept their
identities or measure connectivity during the address change.

## Firmware handoff replay

After `tools/matter-bench.sh prepare`, source the pinned ESP-IDF
environment and run `tools/matter-bench.sh transit`. This rebuilds
the host bridge against the SDK lwIP core and runs two independent
instances of the firmware forwarding and policy code. It uses the
temporary controller store and virtual lights. No board or persistent
bench store is accessed.

The `--renumber-transit` case begins with requests through A and replies
through B. It disables A's Ethernet link and replaces B's Thread prefix
while B is still up. B must reject both addresses of each light until
a new grant, then accept only the new pair. The test uses copies of
earlier datagrams as isolated forwarding probes. Those probes never
reach the devices or enter the capture comparison. The controller
then verifies both devices and runs the retained controls through B
in both directions. The harness chooses the gateway explicitly.
It does not test host route selection or a real Thread election.

For a shorter policy test without Node.js, run `bash tests/matter_transit.sh`
and `python3 tests/matter_prefix.py` under the same SDK. This exercises
both directions, a third ungranted peer, a change of controller port,
reconnect, the exclusive five-minute deadline and 1,280-byte packets.
A second run switches back to the original prefix without link loss.
It submits the initial grant request again while the session and
addresses match but the discovery epoch is stale. The firmware must
reject that request, then accept an explicit current grant.

The separate subscription test sends controller traffic through A and replies through B.
Once both subscriptions are active, it changes both virtual lights,
records the first inbound datagram from each at a simulated tap and
withholds them from the controller. It then takes B's Ethernet link
down, invalidates B's routing session and sends subsequent replies
through A. Both lost datagrams must recur byte for byte on A. The
controller must observe both changes without an SDK subscription loss.

While B is disconnected, fresh controller processes switch each light
Off through A. B rejects the original packets while disconnected. Reinstalling the
same prefixes must reject the stale grant request and leave both
datagrams blocked. After an explicit new two-peer grant on B, the
test restores the split path and switches each light On through a
fresh controller process on the retained fabric. Each command requires one
change at the selected simulated endpoint and none at the other light.
The replay matches both directions of each command to the forwarded
packet counts and payload digests within separate survivor and restored
windows. The Ethernet capture
is reconstructed in memory from the forwarded datagrams with synthetic
MACs and packet headers. The replay delays the cut and inbound survivor
deliveries by 5 ms to separate events at millisecond resolution. It checks
that each specific withheld payload returns through A before the matching
state change. The test controls the path change directly. Both lights are
awake and no router election, physical link or Thread radio is timed.

The `--paired-transit` run saves all six initial Pair, On and Off results
and the corresponding forwarded datagrams in memory. It starts a separate
capture for the joint watch and recovery on the same virtual fabric.
The replay checks both captures together, including endpoint 2 below
the aggregator on the first device and endpoint 1 on the second.
The test requires `paired_capture_verified` and a retry from each light.

The `--lit-transit` run configures the second light as a virtual LIT
device. Each fresh controller handling that light after pairing must
receive an accepted Check-In from the registered node. The harness also
requires distinct Check-In messages forwarded through B during initial
setup, A during the outage and B after restoration. The first controller
observes both lights switch on during handoff. Fresh processes switch
the LIT and always-on lights Off through A. After restoration both lights
switch On again. The simulator drives idle and wake transitions with
the network still available. For each direct LIT control, it waits for
the UDP listener and Check-In registration, then triggers one wake.
The Off trial delays controller startup by 1.4 seconds to exercise
that ordering in both routing modes. The controller must accept exactly
one Check-In before sending.

The `--lit-symmetric-transit` case also moves controller requests.
Both directions use B before the cut, A while B is down and B again
after restoration. Both virtual lights must switch off on A and on
again on B using the same fabric. This run checks both lost reports,
the three distinct Check-Ins and the selected gateway for each packet.

The `--lit-expiry` case tests one missed wake. A fresh controller
on the retained fabric requests On after its first process paired the
light and closed the subscription. The simulator waits for the new UDP
listener and restored Check-In registration before triggering a wake.
Both firmware paths accept a test copy of that Check-In at 299,999 ms
and reject it at 300,000 ms. The harness discards the earlier copies.
After explicit renewal on both routers, the light must stay off for
500 ms with no subscription or outgoing controller traffic. Only a
distinct second Check-In may reach the controller. The SDK must accept
it before the controller sends anything. The light must switch on once
and retain one registration and no subscription after shutdown.
Only the firmware clocks advance to expiry. The test does not measure
physical sleep, a five-minute wait or the timing of real wake intervals.

The macOS LocalOnly restart test pauses a lookup between SRV and AAAA
and republishes the same instance and hostname at a new address.
Rechecking SRV after AAAA rejects the old port when it changed and
accepts an address-only change. A fresh lookup resolves the replacement
in both cases. This exercises the system daemon with a simulated Thread
client. Physical Matter commissioning and Ethernet discovery remain open.

On macOS, `transit` also runs `--lit-proxy`. After pairing, B goes
offline. The test clears only the virtual light's cached controller
address. A fresh controller publishes on LocalOnly. After its socket,
registration and publisher are ready, the light wakes but cannot send
a Check-In. A simulated OpenThread client then requests the controller
instance from the light's fabric and registration. The DNS-SD proxy
uses LocalOnly SRV, TXT and AAAA records. The harness checks the
returned endpoint and supplies it to the light's cache. Only a new
wake may enable On through A. B must drop a copy of this Check-In
both while down and after link restoration before a new grant.

With B restored and the grant renewed, another fresh controller and
empty light address cache must repeat discovery and enable Off with
a distinct Check-In through B. Both commands must retain the original
fabric and one registration. The DNS simulator runs separately from
the two forwarding processes. The test drives the cache update and
route selection explicitly. Physical discovery, automatic recovery
and radio wake timing still need independent measurements.

## Lost session close replay

After preparation, run `tools/matter-bench.sh lost-close` for two
isolated IPC trials. Each drops exactly one CloseSession sent by the
controller after a successful status read. The virtual light must retain
its subscription. In the first run the controller stays offline until the
light abandons the subscription. The harness counts outbound datagrams
without stimulating wakes during that wait. It then switches the light
On locally while the controller is offline. The next status read must
recover On without changing the light. The harness restores Off locally
before exercising both commands. In the second run a new
controller requests status immediately and the simulator drives wakes
once per second while it waits. Both runs require a new accepted Check-In,
control in both directions and the original fabric. Allow several minutes.
This IPC experiment does not route through the lwIP bridge.

## Single-capture handoff check

On a physical bench, use the [tap setup](application.md#automatic-matter-pair)
and record one unbroken Ethernet pcap. Identify the actual wired MACs
and record the cut and return times independently in Unix nanoseconds
on the capture clock. Keep these inputs private. For this particular
test B is the interrupted router and A is the survivor. B must carry
replies before the cut and after restoration, with A carrying replies
during the outage. In the default `split` mode A carries all requests.
For a trial where both directions move together, append
`--path-mode symmetric` to the replay command. This requires every
request to move from B to A and back with the replies. Choose the
expected mode independently and record it with the physical topology.
The report includes `path_mode`. Mixed intervals and a host staying on
A after B returns do not establish the specified return to B.
Exercise both peers in both directions in every phase. Keep the capture
running through restoration and repeat status checks then. An `on` or
`off` result with `transitioned: false` confirms only an already matching
state. Choose the opposite command to demonstrate a transition and verify
the physical light separately.

For a timed subscription trial, use the same clock for the controller,
tap and markers. Use a new private file for each trial. Start the capture
before running this command and confirm both subscriptions are ready in
the first JSON line before the cut. Wait for the second line and successful
exit before restoring the path. Preserve the file unchanged.

```bash
umask 077
WATCH=$(mktemp private/watch.XXXXXX) || exit 1
set -o pipefail
tools/matter-bench.sh both watch | tee "$WATCH"
```

To verify retained commands in the **same capture**, keep B down
after the watch exits. Save four direct command results to a new
private file. Each command must change its light. For example, if both
finished the watch On, run these through A alone.

```bash
CONTROLS=$(mktemp private/controls.XXXXXX) || exit 1
tools/matter-bench.sh always_on off >> "$CONTROLS" || exit 1
tools/matter-bench.sh sleepy off >> "$CONTROLS" || exit 1
```

Record restoration after both commands have completed. Once B has
returned and the required grants and paths are verified, return each
light to its state at watch completion.

```bash
tools/matter-bench.sh sleepy on >> "$CONTROLS" || exit 1
tools/matter-bench.sh always_on on >> "$CONTROLS" || exit 1
```

Reverse the commands for any light that finished the watch Off.
Check the actual lights separately. A failure may follow actuation.
Keep failed trials separate and inspect the devices before proceeding.
Do not interleave status requests or other controls within either pair.

For the four-command trial, retain at least one Ethernet frame before
the watch starts and one after the final completion millisecond. Unrelated
frames count for timing only. Keep the tap running through any quiet
period until the later frame arrives. Save the tap statistics separately
and verify zero drops before accepting a physical trial. Classic pcap
cannot establish continuous recording or rule out packet loss between
these frames.

After restoration and the final checks, stop the capture and replay it.

```sh
python3 tools/matter_handoff.py "$PCAP" "$HOST" "$ALWAYS_ON" "$SLEEPY" \
    --macs "$HOST_MAC" "$A_MAC" "$B_MAC" \
    --cut-ns "$CUT_NS" --restore-ns "$RESTORE_NS" --watch-log "$WATCH"
```

Append `--control-log "$CONTROLS"` for the four-command trial. This
option also works with the pairing options below. The verifier checks
the fabric, ordered address binding, endpoints, command timing and
transitions against the watch. It matches the count and digest of
each direction to the continuous capture, including retries, and
requires a fresh encrypted request followed by a fresh encrypted
reply for each command. Watch shutdown packets may precede the first
command. They cannot count as fresh traffic later. Each pair must fit
entirely on its side of the restoration marker. In split mode the
expected paths are A/A then A/B. In symmetric mode they are A/A then
B/B. The `controls` output lists roles, actions, durations and packet
counts. It cannot establish which encrypted message carried the read.

With `--watch-log`, the command requires `transport` to be `node-udp6` on
both lines and a numeric On/Off `endpoint` for each light in both state
lists. It rejects IPC logs and older logs missing these fields. Use
path-only analysis for those older captures and collect a new watch log
for a physical trial. The checker matches the ordered peer and controller
addresses and controller port to the log. Both records must agree on
fabric, per-role endpoints, starting states and the setup interval. Between `started_ms`
and `ready_ms`, each peer needs encrypted unicast traffic outbound
through the selected initial gateway then inbound through B. Packets in either boundary millisecond
cannot establish ordering. After the cut and before its first observed
state change, each peer needs encrypted inbound traffic through A with
an inbound session ID seen in that setup exchange. Each peer also
needs a fresh encrypted outbound packet after the cut and strictly
before the watch completion millisecond. Its outbound session ID must
have appeared on a fresh outbound packet to that same light before a
setup reply. The two directions can use different IDs. A delayed setup
retry or a later command cannot establish this. After restoration
require an ordered encrypted outbound and inbound exchange. Each direction
must include a UDP payload absent from earlier phases. A reflected
request or a payload copied from the other peer cannot establish a new
exchange. Retries can accompany this exchange. A restarted controller
can use new session IDs. Public pairing parameter exchanges
are rejected from watch start onward. The replay checks visible header
fields and lengths and cannot authenticate the ciphertext. The final states
must be opposite the starting states with no reported subscription
interruptions. The controller records Unix milliseconds. The checker uses
the start of the change millisecond for `change_after_cut_ns` and rejects
ambiguous ordering at the cut, first inbound packet and restoration.
Clock skew can invalidate this comparison. Correlation alone cannot tell
which encrypted packet carried an update. Omit `--watch-log` only for a
path-only replay.

To bind the watch to the [original six command results](#match-commands-to-the-wired-path),
use all three pairing options together. For example, if B carried both
directions for commissioning and the watched path moves to A and back,
run the following with the same MAC assignments in both captures.

```sh
python3 tools/matter_handoff.py "$PCAP" "$HOST" "$ALWAYS_ON" "$SLEEPY" \
    --macs "$HOST_MAC" "$A_MAC" "$B_MAC" --path-mode symmetric \
    --cut-ns "$CUT_NS" --restore-ns "$RESTORE_NS" --watch-log "$WATCH" \
    --paired-commands private/initial.jsonl --paired-capture private/initial.pcap --paired-path b b
```

Require `paired_capture_verified` to be true. This repeats the initial
command replay and checks the reported fabric fingerprint prefix, ordered
addresses, per-role On/Off endpoints, controller port and VLAN stack against the watch. The watch
must start and its first matching datagram must arrive after the final
command's completion millisecond. The second capture must be free of
pairing parameter exchanges even before watch startup. Repeated
encrypted datagrams from commissioning cannot establish a watch
exchange. Preserve independent device identities, physical observations
and any intervening logs. Two captures cannot rule out changes during
an unrecorded gap.

The checker requires a single VLAN stack and controller port. A packet
at exactly a marker time is ambiguous. Record a failure if the actual
paths differ from this scenario. Preserve the original event timestamps.
The report gives inbound gaps and event-to-first-inbound times per peer.
Both include idle time. They cannot measure election or command latency
on their own.

Use `--require-retries` for a controlled loss trial. Each peer must repeat
an inbound UDP payload from B through A within 30 seconds of its original
transmission. Each original can match once. With a watch log, the
original must follow the readiness millisecond and the repeat must
precede that peer’s first change millisecond in the matching inbound
session. Copies of inbound payloads already observed through the
readiness millisecond cannot support a state change or count as a
watch retry. Path-only replay has no watch window. A repeat is compatible with
retransmission. The capture alone cannot prove loss, Matter identity,
actuation or uninterrupted subscriptions. Keep the controller observations
and physical results alongside it.
