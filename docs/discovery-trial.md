# Physical SRP and mDNS lifecycle trial

Use a spare border router, a separate Thread peer and a Mac on one
isolated Ethernet link. This attended procedure tests Thread registration
and LAN discovery. No application needs to listen on the advertised port.
Keep service forwarding and reverse echo disabled. This procedure uses
manual routing. For an automatic router follow the [automatic setup and
fault checks](srp.md#discovery-with-automatic-routing) instead of the
manual publication and leadership requirements below. Use the SRP
router's mesh-local EID for `<leader>` in either case. Leave any active
failover bench or soak intact.

## First four-board run after endurance

Start with the [split registration trial](srp.md#four-board-split-registration-trial).
It uses the four existing Thread radios and synthetic DNS-SD services.
It needs no Matter lights, controller fabric or setup codes. Real devices
are needed separately for [commissioning and control](matter-controller.md).
The single-server lifecycle below and the reverse discovery trial use
different registrations. Run them in separate sessions.

1. While endurance is active, limit preparation to an offline rehearsal
   with the pinned SDK. Run the candidate check inside its retained
   checkout and the rehearsal from the updated tools checkout. Use the
   independently recorded SHA-256 of the candidate fleet report.

   ```sh
   (cd "$BUILD_ROOT" && python3 tools/qualify_fleet.py --check)
   python3 -E tests/split_run.py --fleet "$BUILD_ROOT" --report-sha256 "$EXPECTED_REPORT_SHA256"
   ```

   The rehearsal uses simulated consoles and packets. On 24 December
   the retained `c1bf9e2` fleet passed all 48 queries with replies
   delivered in fragments of up to 17 bytes. A separate offline check
   replayed saved status bodies through four pseudo-terminals using
   synthetic line endings. The retained `a4313ea` fleet also passed all
   48 simulated queries with synthetic preflight records matched to
   all four initial registrations. Live USB and LAN collection remain open.

   On 25 December the retained `043dab1` fleet passed 48 simulated
   queries with both registration snapshots and all four preflight logs
   checked during replay. Changing the partition consistently in all
   four second snapshots passed the previous replay and now fails.
   Preserve the `prewithdraw/` directory and use the
   [combined replay](srp.md#four-board-split-registration-trial) with
   `--preflight` for the physical run.

   Before changing hardware, finish and preserve the endurance evidence,
   release its console reservations and follow the [factory transition checks](../README.md#compare-factory-applications-before-a-fleet-change).
   The four Backbone TMF builds already include SRP and mDNS.

2. After attended installation, collect the [four preflight sessions](../README.md#four-board-backbone-tmf-preflight)
   and run `python3 tools/qualify_fleet.py --check --status-dir private/btmf-preflight`.
   Require one leader, four distinct router locators, one channel and
   one partition. Check the actual boot and forwarding state before setup.
   Keep these logs unchanged and pass their directory as `preflight`
   to the five-phase runner. It compares all four boot IDs and attachment
   records with the initial registration before the first DNS query.
   If a board restarts or changes role, locator, partition or channel,
   repeat preflight and registration after the network stabilizes.
   Keep service, reverse echo and group forwarding off. Include
   `lab group status` and the complete `lab status` reply in the console
   adapter. A pending group standby or a change in grant or service
   counters stops the five-phase runner. Investigate unexpected activity
   before continuing. Do not disable another trial's permissions.

   | Board | Retained build | Split trial role |
   | --- | --- | --- |
   | MP10 | `build-btmf-mp10` | Automatic gateway and SRP server for S3 |
   | P4 | `build-p4-btmf` | Automatic gateway and SRP server for Waveshare |
   | S3 | `build-btmf-s3` | Attached with routing idle, publishes `desk` and queries both servers |
   | Waveshare | `build-btmf-waveshare` | Attached with routing idle, publishes `lamp` and queries both servers |

3. Arrange a receiving Ethernet tap with tcpdump access and a separate
   wired browser. Verify the tap sees both gateways and the browser,
   including unicast replies. Record all three unscoped link-local
   addresses. The [five-phase runner](srp.md#run-all-five-phases-from-the-console-owner)
   supplies the capture adapter. Use the [console adapter](../tools/split_console.py)
   with the four owned ports or supply equivalent bounded exchanges.
   Connect the [separate wired browser](srp.md#connect-the-separate-wired-browser)
   through the lab's existing process transport. Supply a live ownership
   callback and retain the raw replies. Use the tap clock for the recorder.
   Capture the initial browse and fresh multicast answers from both
   gateways. Announcements alone cannot qualify this phase.
4. Follow the split setup through both registrations with mDNS still off.
   Save the publisher lease settings and apply the split trial's 180-second
   lease and 900-second key lease before adding services. Check the granted
   TTLs and restore the saved settings during cleanup.
   Reserve the exact `left`/`desk` and `right`/`lamp` names in an empty
   `_demo._udp` namespace. Stop if they are occupied. Keep both original
   service-add receipts. Run the five phases once, without interleaving
   manual probes or removing `lamp` yourself. The runner removes that
   disposable host. Retain all four pcaps and 48 Thread queries, check
   `boot_id_checked` for all four profiles on current images, and finish
   the linked cleanup even if collection fails.

## Prepare the bench

For the single-server trial, the standard images have SRP and DNS clients.
The border router needs an mDNS-enabled build. For a dedicated spare,
build the actual profile in the pinned ESP-IDF environment, for example
`tools/build.sh --mdns waveshare` or `tools/build-p4-usb.sh --mdns`.
The [manual bench setup](../README.md#physical-ping-test) covers the
reference S3/H2 only. Use verified backups, the actual board's flash
layout and the matching build directory throughout.
After attended installation, save `lab status` privately and compare it with
`python3 tools/verify.py build-mdns-waveshare --require-mdns-interpose --status-log private/discovery.status`.
Substitute the actual profile throughout. A Thread-only SRP image cannot
test Ethernet discovery.

1. Start with a fresh boot in manual mode, automatic boot routing off.
   A previous `lab auto` requires a reboot even after `lab stop`.
   Confirm `ot networkname` is OpenBR-Lab, `ot state` is leader on the
   border router, and `ot partitionid` matches the attached peer. Keep
   only one SRP server. Stop on any unexpected server, identity change,
   loss of leadership, duplicate gateway address or unexpected command
   failure. A negative DNS answer is expected during withdrawal checks.
2. On the peer, record `ot srp client state`, `ot srp client autostart`,
   `ot srp client host` and `ot srp client service` **before** enabling
   the server. Require a stopped client (`state` prints `Disabled`),
   `name:(null)` and an empty service list. Autostart has its own setting.
   Record `ot srp client leaseinterval` and `ot srp client keyleaseinterval`
   so you can restore them. Never clear another registration.
3. On the Mac confirm the isolated interface name and substitute it for
   `en0` below. Keep this browser open through the trial. Choose unused
   instance and host names. The capture and lease checkers require the
   exact names below. If any is occupied, defer the checked trial until
   the namespace is clear. Different names work only for manual review.

   ```sh
   dns-sd -i en0 -B _demo._udp local.
   ```

   Record elapsed times on one clock. For wire evidence, use an authorized
   capture of IPv6 UDP 5353 on this interface. Keep captures and console
   logs private. Record the router's source, answer TTLs and goodbye
   records separately from browser events. A fresh browser can reuse the
   system cache.

## Register on Thread with Ethernet discovery off

On the leader run the following commands one at a time.

```text
lab publish
ot netdata show
ot ipaddr mleid
lab health
lab srp status
lab srp on
lab srp status
ot srp server lease
ot srp server ttl
ot netdata show
```

Confirm the manual on-mesh prefix `fd5a:33b4:1701:2::/64`, the external
route `fd5a:33b4:1701:1::/64` and a preferred address in the on-mesh
prefix on the peer (`ot ipaddr -v`). Wait for Ethernet duplicate address
detection. Before enablement expect `state=disabled owned=0`. Afterward
poll until the DNS/SRP entry appears and the server reports
`state=running owned=1`, a nonzero port, zero hosts and services, and
`mdns_lwip` with `open=0 socket=0` and `released=1`. Record the leader's mesh-local EID as
`<leader>`. Only read the upstream server settings. Use the lab commands
for control.

On the peer, request a 180-second lease and a 900-second key lease.
Confirm the selected SRP server belongs to this leader and its port
matches the status line before adding any records.

```text
ot srp client leaseinterval 180
ot srp client keyleaseinterval 900
ot srp client autostart enable
ot srp client state
ot srp client server
```

Wait for `Enabled` and the expected server address and port before
registering the test host and service.

```text
ot srp client host name lab-node
ot srp client host address auto
ot srp client service add bench _demo._udp 12345 0 0 03763d31
ot srp client service
```

Poll `ot srp client service` for `state:Registered`. The initial `Done`
only acknowledges the local add. The CLI takes an already encoded TXT
record, so keep the length byte `03` before the bytes for `v=1`.
Check `lab srp status` for one live host and one live service.
Record `ot srp server service` on the leader, including the granted
`lease`, `key-lease`, `remaining lease`, TTL and addresses. Use the
granted intervals for timing because the server applies its own limits.
Query from the peer, replacing `<leader>` with the recorded IPv6 address.
DNS uses port 53.

```text
ot dns browse _demo._udp.default.service.arpa. <leader> 53
ot dns service bench _demo._udp.default.service.arpa. <leader> 53
ot dns resolve lab-node.default.service.arpa. <leader> 53
```

Require the expected instance, host, port, TXT and peer address. The
server and DNS CLIs print the TXT value in hex (`[v=31]` for ASCII 1).
The client service list shows state and port but omits TXT.
Check for increases in `dnssd_srp` and `dnssd_success`. While these
queries succeed, observe at least 10 seconds with no matching Ethernet
announcement or browser addition. Treat silence alone as inconclusive
until the next positive control works.

## Enable the proxy and change the record

On the leader run `lab srp mdns on`. Poll `lab srp status` until
`mdns_lwip` reports `socket=1`. Record transmit, receive, failure and
drop counter deltas. Keep the client registered throughout this step.
The existing instance should appear on Ethernet. In separate Mac terminals
resolve it and the returned host name.

```sh
dns-sd -i en0 -L bench _demo._udp local.
dns-sd -i en0 -Q lab-node.local. AAAA IN
```

Verify port 12345, TXT `v=1` and the peer's on-mesh address. Check the
interface and source of fresh answers. If discovery fails, inspect the
[IPv6 binding limits](srp.md#experimental-ethernet-mdns-socket-binding)
and the socket counters. Record unresolved results as failures or
inconclusive observations, never as proof of absence.

On the peer run these lines back to back while the existing lease and
all four advertised records are still live. Allow enough time for both
changed records to reach Ethernet before the shortest TTL expires.
`clear` frees the local service without sending a deletion.
Reusing its name updates the registered record.

```text
ot srp client service clear bench _demo._udp
ot srp client service add bench _demo._udp 12346 0 0 03763d32
ot srp client service
```

Wait for registration, repeat the Thread queries and restart the Mac
lookup. Require one live instance with port 12346 and TXT `v=2`
(`[v=32]` on Thread). Check that old values disappear after their
observed cache lifetimes. Record any gap or duplicate.
Then run `ot srp client service remove bench _demo._udp`
and wait for the client list to empty and the leader's live service
count to fall to zero. The Thread browse is a single query, so issue it
again and check for no `bench` instance. Check the continuing Mac browse
for removal. Confirm the server remains running and the socket open.

## Rename, renew and expire silently

Register a replacement on the peer.

```text
ot srp client service add studio _demo._udp 12347 0 0 03763d33
ot srp client service
```

Repeat the positive checks using `studio`, port 12347 and TXT `v=3`
(`[v=33]` on Thread).
The original `bench` must stay absent. Sample `ot srp server service`
every 10 seconds while the client runs. With a 180-second grant the
pinned client schedules renewal at about 90 seconds from transmission.
Use the first sample time plus its remaining lease as the original
expiry. Observe the remaining lease rise on renewal and keep checking
through that expiry time. A registration that disappears and returns
fails the continuity check.

For the [timed replay](#record-the-server-replies-during-renewal), use
`clear_peer` in place of the manual clear. For manual observation only,
run `ot srp client host clear` on the peer. This clears
the test host and services locally without deregistering them. Leave
Thread, Ethernet and the server up. Confirm the client service list is
empty **and** the server still has the live record immediately afterward.
Record the last renewal and remaining lease at this point. If a late
renewal arrives, use its new expiry and record the change.

Sample more frequently near expiry. Bound disappearance between the last
live and first absent samples. Record separately the live count change,
Thread lookup result, any TTL-zero goodbye and Mac removal. Confirm
neither instance reappears after the last advertised TTL. A retained
`deleted: true` record may hold the key until its key lease expires.
A timeout without a working control is inconclusive. Repeat the registration
with a fresh host name and instance to confirm both paths still work.
Repeat the host name and address commands before adding the service
because the silent clear erased both. Run `ot srp client host remove 1`
while the client and server are still active. Confirm both live counts
return to zero and the control instance disappears on both networks.
This removes the control host's key lease only. Record any retained
names for the earlier host with `ot srp server host` and
`ot srp server service` before stopping the server. Server shutdown
clears those entries, so it cannot demonstrate natural key expiry.

## Cleanup and evidence

- If aborting with a registered test host, use
  `ot srp client host remove 1` while the server is reachable and wait
  for removal. After `host clear`, verify server expiry instead. A
  `service clear` leaves the host available for explicit removal. Keep
  any outstanding lease or cleanup failure in the report.
- On the idle test peer run `ot srp client autostart disable` and
  `ot srp client stop`. Disabling autostart alone leaves a running client
  active. Restore both saved lease intervals. On the leader run
  `lab srp mdns off`, then poll `lab srp status` for `open=0 socket=0`.
  Wait for `released=1` on that same status line. The socket flag can
  clear before the worker finishes closing the old socket. Run `lab srp off` and check
  `state=disabled owned=0`. Verify the DNS/SRP entry disappears
  from Network Data. The DNS responder follows the Thread interface.
- Restore the original client autostart setting. Stop the Mac tools with
  Ctrl-C. Record final `lab health`, then restore the spare devices to
  their prior state. To end a dedicated manual session that began idle,
  use `ot thread stop` and `ot ifconfig down` on the spares. Verify
  forwarding is off. Keep all dataset material private.
- Report firmware hashes, elapsed times, granted leases, live counts,
  browser events, packet evidence, counter deltas and cleanup outcome.
  This test covers publication from Thread to Ethernet. Reverse lookup,
  link-loss recovery, name conflicts and application traffic need separate
  tests.

## Check the Ethernet capture

Plan the capture and markers **before** registering the first service.
The optional [capture checker](../tools/discovery_trial.py) uses the
names above, an otherwise unused `_demo._udp` namespace and one stable
on-mesh address for the peer. Use it on an isolated link when the
granted service lease is 180 seconds. Keep the Thread CLI and browser
observations above. The checker only evaluates Ethernet records. It
cannot prove that the peer cleared its local state, a lease renewed,
the browser updated its cache or all packets reached the capture host.

Capture the whole trial in classic Ethernet pcap 2.4 format, with full
frames, on a passive observer that sees both directions. Use the same
host clock for the capture and the markers. Confirm zero capture drops.
Sender-side checksum offload can produce an unusable local trace.
Capture one IPv6 VLAN stack throughout, or use untagged Ethernet.
The router and browser must use distinct, stable source MAC addresses
and the correct destination MAC for multicast mDNS.
The reader checks IPv6 UDP checksums, link-local sources, hop limit 255
and both ports 5353. It rejects fragments, mDNS with IPv6 extension
headers, pcapng and truncated frames. Keep all captures private.

Use a fresh timeline file. On the observer, immediately before each
action, run the following command with the phase from the table.

```sh
python3 tools/discovery_trial.py mark private/trial.times off
```

For each probe, run the following on a separate browser host, replacing
the interface and unscoped link-local address. It sends one PTR query
with no cached answers. Keep the interactive Mac browse and packet
capture running. Prefer a distinct source address for the scripted probes.
The checker counts every identical query from that source, including
unscheduled queries from a system browser.

```sh
python3 tools/discovery_trial.py browse en0 fe80::2
```

| Marker | Action | Probe timing |
| --- | --- | --- |
| `off` | Verify registration with Ethernet discovery disabled | Probe and wait at least 10 seconds before enabling |
| `on` | Enable mDNS | Probe after the initial announcements |
| `update` | Clear and re-add the same service with port 12346 | Probe after the new registration settles |
| `remove` | Remove bench | Wait for the PTR goodbye and browser removal |
| `rename` | Register studio and start server sampling | Probe after registration and again over 180 seconds after the first complete answer |
| `clear` | Clear the client host locally | Wait for server expiry, goodbye and the last advertised TTL to elapse. Probe and wait at least two seconds |
| `control` | Register the control below | Probe after registration settles |
| `cleanup` | Remove the control host and key | Keep recording through the goodbye sequence |

To verify the disabled phase with `discovery_trial.py check --off-log private/off.jsonl`,
record four JSONL exchanges with `studio_samples.timed_exchange` between
`off` and `on`. Run `lab srp status` and `ot srp server service`, issue
the wired browse, wait at least ten seconds, then repeat the commands in
reverse order. Each exchange must finish in under a second, with at most
12 seconds between completions. The check requires disabled mDNS and a
live bench v1 lease covering the browse. A changed deadline must be
consistent with a fresh 180-second renewal.

For the positive control after silent loss, use the same peer.

```text
ot srp client host name lab-check
ot srp client host address auto
ot srp client service add control _demo._udp 12348 0 0 03763d34
```

After cleanup, supply the router and browser link-local addresses and
the peer's registered on-mesh address in that order.

```sh
python3 tools/discovery_trial.py check private/trial.times private/trial.pcap fe80::1 fe80::2 fd5a:33b4:1701:2::42
```

Each positive probe needs matching multicast PTR, SRV, TXT and AAAA
records strictly after and within two seconds of the same query, with
overlapping lifetimes. For the in-place update, keep recording the
unsolicited announcements before the next probe. The first SRV with
port 12346 and the first TXT with `v=2` must each set cache-flush while
the bench registration is still live. They may arrive separately.
All four records must stay live through the first complete update
browse. A refresh exactly at expiry is too late. If several copies
of a changed record share its first timestamp, each must set cache-flush.
The physical `update` marker precedes the local clear and re-add.
Until the first changed SRV or TXT or the first update probe, whichever
comes first, the server can still refresh the old data. The capture
checker counts this toward the remaining cache lifetime. It rejects a
refresh tied with that boundary, a later regression and a reply mixing
a new port with old TXT or vice versa. Native simulations that mark
the update itself keep the stricter check from the marker onward.

The old value may be withdrawn in the replacement packet or strictly
later. A separate goodbye at the same timestamp leaves ordering ambiguous
and fails the check.

The checker verifies zero priority and weight on watched SRV records,
including withdrawals. The `update_wire` report gives the first new
SRV and TXT delays from the update marker in milliseconds. Add
`--require-early-update` to `check` to require both records strictly
before the first update probe. They may appear in separate datagrams.
`paired_packets_before_probe` counts packets containing both. Equal
timestamps alone do not prove they shared a packet. Other browsers
can trigger replies too. Record the browser's actual view separately.

On 24 December, 100 simulated native OpenThread updates each supplied
four offline replays. Each replay omitted zero to three initial
announcements from the same synthetic Ethernet capture. The median
first sighting of the new SRV and TXT was 294.5, 1,294.5, 3,294.5 and
15,069 ms respectively. With all three missing, the fresh probe at
15 seconds still elicited a complete answer in every trial. Its timing
depends on that probe schedule. These results measure capture visibility
only. They establish neither application reachability nor cache behavior
on physical devices.

Run `tools/test-native-discovery.sh` in the pinned environment, then
`python3 tests/discovery_capture.py --sweep build-ot-native-mdns` to
repeat the 100 trials. Each trial also drops the unsolicited rename
traffic and shifts the first browse and replies together. Across 100
native simulations replayed in synthetic Ethernet frames, the checker
accepted all 100 first publications exactly twelve seconds after the
first server sample and rejected all 100 one nanosecond later. This
checks the evidence window. Physical network timing remains unmeasured.

Wait through the longest expiry of all prior
`bench`, `studio` and `lab-node` records, including host refreshes between
names, before the final quiet probe. A cache may have missed a goodbye.
The report gives the first complete result time, observed TTLs and first
PTR goodbye delay from each marker. A coincident announcement can fall
in a probe window. Inspect the trace and corresponding client observations
before attributing a response to a particular query. Missing evidence,
unexpected addresses, stale data and conflicting publishers fail the check.

### Record the server replies during renewal

On the isolated bench, start this read-only sampler in the existing
leader console owner as soon as `studio` registers. Keep the independent
browser, Ethernet capture and peer controller running concurrently.
The sampler only sends `ot srp server service`. The peer controller
still marks and performs the silent clear after the second positive
browse. Complete the first server sample within 12 seconds of the first
positive studio service record on the wire. Preserve the peer log to
distinguish a local clear from explicit deregistration. Leave enough time
between server samples for four peer commands, each taking less than
one second.

With `tools` on the Python module path, pass the leader owner's bounded
`exchange(command)` callback. Return the complete echo-free response
through `Done`, preserving the four spaces of indentation. Use the
actual peer OMR address and a new private path for each attempt.

```python
from ipaddress import IPv6Address
from studio_samples import collect

collect("private/studio.jsonl", IPv6Address(peer_omr), exchange)
```

The sampler creates a mode 0600 file and records wall and monotonic
times around each query. It samples every nine seconds, then every
second within twelve seconds of expiry. It stops on explicit deletion
or fails after 900 seconds by default. Bound the callback itself to
under one second. Partial files are retained. Keep the console and
tap clocks synchronized and avoid other users of the leader console.

Run the sampler and peer callback on the same host as the markers so
their monotonic timestamps share an origin. Mark `clear` just after a
completed live server sample, while the sampler is on its nine-second
cadence. Immediately use the isolated peer's exclusive console callback.
For this fixed-name trial the following
call **performs** the local clear. Do not issue it a second time manually.

```python
from studio_samples import clear_peer

clear_peer("private/peer.jsonl", peer_exchange)
```

The helper checks for the registered auto-address host `lab-node` and
only the registered `studio` service at port 12347 before clearing.
It then requires an empty service list. Keep the private log even if
a command fails. On replay all four exchanges must fit between the clear
marker and the next live server query, with no overlap on either clock.
After the remaining phases and cleanup, run the combined replay.

```sh
python3 tools/discovery_trial.py check private/trial.times private/trial.pcap \
  "$ROUTER" "$BROWSER" "$PEER" --studio-log private/studio.jsonl \
  --peer-log private/peer.jsonl
```

This profile expects a single peer address, 180/900-second grants,
an optional retired `bench` and no other services. Replay checks the
original service identity, address, TXT and matching service and key
ages. A natural deletion must preserve the projected key deadline
within 1.25 seconds. A missing service or lost console connection
cannot establish deletion. The reported `verified_server_exchanges`
counts successful raw reply checks. Require `verified_peer_exchanges`
of four for the local clear. Older server-only replays omit this field
and cannot demonstrate what the peer did.

With `--studio-log`, require a stable service TTL of 30 to 180 seconds.
Every positive multicast studio PTR, SRV and TXT must match that grant,
including unsolicited refreshes. The report records it as
`verified_service_ttl_s`. The unchanged host can retain its earlier
AAAA lifetime. Include that lifetime in the quiet deadline. The manual
lease-only format lacks TTL evidence.

### Correlate withdrawal with server expiry

In 100 native simulations, the first surviving goodbye arrived at
estimated expiry, one second later or three seconds later when replay
dropped zero, one or two copies respectively. With two copies missing,
moving the final copy one nanosecond past the three-second deadline
failed replay. Dropping all three also failed. This exercises the
evidence deadline and does not measure physical browser cache eviction.

An immediate deregistration can produce the same Ethernet goodbye as
silent expiry. For a manually extracted transcript use `--leases private/studio.times`
in place of `--studio-log`. Keep the full leader transcript and extract one
line per completed `ot srp server service` query. Match the exact name
`studio._demo._udp.default.service.arpa.` through the final `Done`.
For live samples verify `lab-node.default.service.arpa.`, port 12347
and the 180-second grant. Deleted entries omit host and port. Match
by the same service name, since a deleted `bench` can also appear.
Use the capture clock and two fields
separated by a space. The first is the command completion time in Unix
nanoseconds. The second is the remaining **service** lease in integer
milliseconds (for example, convert `153.119` to `153119`) or the word
`deleted` when the server retains the deleted entry. Never substitute
a timeout, missing entry or remaining key lease.

The first server sample may finish up to twelve seconds before or after
the first positive studio service record on Ethernet. That record must
precede the original estimated expiry. Allow 1.25 seconds of uncertainty
when checking that the grant had begun by the time of publication.
Each countdown sample before the first renewal constrains the original
grant. Replay uses the earliest projected expiry and the latest projected
start across those samples. A later observation can invalidate a match
that appeared valid at the first sample.
A later renewal cannot establish that the original grant was advertised.
A positive record after its own goodbye fails even when the PTR goodbye
comes later.
Start as soon as the replacement registers. Sample every ten seconds
through renewal, immediately after clear and every second near expiry
until deletion. Keep each command under one second. The checker allows
12 seconds between samples, one second of command latency and 250 ms
of timing uncertainty. It requires renewal before clear, a live record
after clear and deletion near the last estimated expiry. For this
dedicated host, the first matching PTR, SRV, TXT and AAAA goodbyes
must each follow the last live sample and fall between 1.25 seconds
before and three seconds after estimated expiry. Separate frames are
valid. Later repeats cannot correct an early withdrawal. Start the
quiet probe after all four first goodbyes and the original TTLs expire.
A later observed renewal moves the deadline. Compare the latest inferred
start of each renewal with the earliest projected expiry of the preceding
grant, allowing 1.25 seconds for observation uncertainty. A slow final
read of the old lease cannot extend its renewal window.

The pinned client clears
its host, services and retry state on `host clear`. Allow one in-flight
update. The checker subtracts 180 seconds from each new projected
expiry to estimate when the server granted it. It rejects two or more
grants clearly after the marker, allowing the same 1.25 seconds of
observation uncertainty. For acceptance the last inferred grant must
fall within one 12-second observation interval after the clear marker,
plus that uncertainty. With a verified peer log it must also fall no
later than 1.25 seconds after the empty service list reply. A later
grant makes silent expiry inconclusive, even if deletion and goodbye
agree. A sample taken after clear may describe an
earlier grant. Inspect the original logs for any late update since
timing alone cannot establish when the client transmitted it.
These are trial tolerances.
If the goodbye precedes completion of the last live command, the
checker rejects the run as inconclusive. Preserve both timestamps.
Retain the deletion interval and goodbye offset with the raw evidence.
Sampling cannot rule out interruptions between observations or verify
which command ran on the peer.

## LAN publisher to Thread client

### Updates while a LAN browse is pending

Run `tools/test-native-discovery.sh` with the pinned SDK. Four simulated
Thread browsers start while the printer service lacks an IPv6 address.
After 1.5 seconds, the publisher changes the port from 631 to 9631 and
TXT from `id=1` to `id=3` while adding the address. The stock control
returns the old port and TXT alongside the new address. The split
responder must return the updated tuple. Separate cases withdraw the
service, let it expire silently, stop the proxy or leave it unchanged.

The split responder retains a collector slot through the native
single-instance lookup. Before sending a delayed answer, it rebuilds
the records once from the current cache, outside the receive callback.
The original six-second deadline and four-slot limit remain. A service
that is still current can return without AAAA. Recheck the address
before connecting. An update missed by the router cannot be recovered
from the cache. The merged responder also handles a single subtype label
within the [collector size limit](srp.md#browsing-when-registrations-are-split-across-routers).
For a physical fabric browse, use the operational subtype for the test
fabric. Check each router against an independent LAN observation, then
repeat with an unused fabric ID and after the service is withdrawn.
The wrong fabric must never return the cached operational instance.

### Direct Matter resolution

The same suite starts four simultaneous `_matter._tcp` lookups without
browsing first. Three request SRV and TXT together and one requests
SRV alone. The publisher changes port 5540 to 5541 and TXT from
`T=1` to `T=2` as the address arrives. In a separate run it withdraws
the named instance and publishes another on the same host. The stock
responder returns port 5540 with the late address in both runs. The
split responder returns the updated service in the first case and
no service for the withdrawn instance in the second.

These direct queries have four slots separate from the browse slots.
A fifth concurrent request fails with a server error. A fresh lookup
after completion must work again. Cache rechecking covers records in
one response. Separate transactions can observe different versions.

On macOS, [the Matter replay](matter-controller.md#firmware-handoff-replay)
uses a simulated Thread client with the LocalOnly system resolver.
This exercises a separate platform adapter from the native mDNS test.

### macOS local-only check

With the pinned ESP-IDF environment active, run
`tools/test-mac-discovery.sh` on macOS. This builds
`build-ot-srp/lan-publisher` and exercises the pinned OpenThread
DNS-SD discovery proxy. The publisher and independent DNS-SD client
use the system daemon with `kDNSServiceInterfaceIndexLocalOnly`.
No Ethernet or radio advertisement is required. A conflicting host
registration must fail before the publisher announces readiness.

The client observes the instance through DNSServiceBrowse, uses
DNSServiceResolve for SRV and TXT and queries the host AAAA separately.
The test passes these results to OpenThread's platform callbacks. The
simulated DNS client browses and explicitly resolves the service and
host at each name. Before the rename, the publisher replaces the existing
desk TXT record. A separate TXT query must observe `v=3` while the browse
and AAAA subscriptions stay active. Both fresh Thread queries must see
the changed value at the original host and port.
During the rename the simulated infrastructure
interface goes down. The Mac must see the change while a Thread browse
gets no records and starts no platform query. Recovery starts fresh
Mac browse and AAAA requests and must resolve the replacement.
After withdrawal the Mac must report the removals,
and the active proxy must finish an empty browse. The adapter uses
120-second PTR, SRV and TXT lifetimes because those two macOS callbacks
do not return TTLs. The AAAA lifetime comes from DNSServiceQueryRecord.
This test exercises local registration and proxy translation. Ethernet
packet delivery, real cache timing and Thread radio behavior need the
following bench run.

### Isolated Ethernet trial

Use a spare mDNS-enabled router and an attached Thread client as in
[bench preparation](#prepare-the-bench). Keep the service and reverse
echo grants off. Verify the router's mesh-local EID with `ot ipaddr mleid`.
Record `lab srp status` before and after each phase. Require continuous
SRP, mDNS listening and a live socket, unchanged router identity and
no failed opens or dropped messages. Capture IPv6 UDP 5353 on the
isolated Ethernet link and keep all logs private.

Choose the wired Mac interface and an assigned, unscoped fd00::/8
address on its routed /64. Verify the address and route independently.
Run these commands in one Mac terminal with `IFACE` and `LAN_IP` set
to those values. Save the printed token. It identifies just this run.

```sh
TOKEN=$(python3 -c 'import secrets; print(secrets.token_hex(4))')
printf '%s\n' "$TOKEN"
build-ot-srp/lan-publisher --interface "$IFACE" "$TOKEN" "$LAN_IP"
```

The publisher checks the wired interface and assigned address before
registration. It advertises records only and opens no UDP service.
Replace TOKEN and SERVER in the Thread CLI commands below with the
literal token and router mesh-local EID. Wait for each command to finish.

1. After `READY desk`, confirm the LAN advertisement independently.
   Require one instance, host `obr-TOKEN.local.`, port 12345, TXT
   `v=1` and the selected AAAA. On the Thread peer run

   ```text
   ot dns browse _obrbench._udp.default.service.arpa. SERVER 53
   ot dns servicehost desk-TOKEN _obrbench._udp.default.service.arpa. SERVER 53
   ```

   To test a live update, type `update` once before renaming. The
   `UPDATED desk` acknowledgment means the Mac accepted the change.
   Confirm the new TXT value `v=3` independently on the LAN, then repeat
   both desk queries above. Require the same name, host, AAAA and port
   12345. OpenThread prints the ASCII digit 3 as `TXT:[v=33]`. Retain
   both sets of answers in the transcript. Skip this step to replay the
   original five-command procedure.

2. Type `rename` in the publisher terminal. After `READY lamp`, verify
   withdrawal of the old instance and a single replacement at the same
   host, port 12346 and TXT `v=2`. Check the wire records and allow stale
   cache entries to expire. Then run

   ```text
   ot dns browse _obrbench._udp.default.service.arpa. SERVER 53
   ot dns servicehost lamp-TOKEN _obrbench._udp.default.service.arpa. SERVER 53
   ```

3. Type `remove` and wait for `REMOVED`. Verify the LAN goodbyes and wait
   past the latest advertised expiry before a fresh Thread query.

   ```text
   ot dns browse _obrbench._udp.default.service.arpa. SERVER 53
   ```

4. Require the named browse response with no instances and `Done`.
   Verify that the proxy stayed operational throughout the query.
   Proxy shutdown can also complete a pending request with an empty
   answer. Repeat with a fresh token as a positive control. Use `quit`
   to end each publisher process. EOF also closes the registration.

Keep each five- or seven-command transcript separately, including commands and
complete answers through `Done` without prompts or unrelated log lines.
Retain the originals for timing. Validate the transcript with

```sh
# With the in-place update
python3 tools/reverse_thread.py --update private/reverse.txt "$TOKEN" "$SERVER" "$LAN_IP"
# Check the same transcript against the desk phase on Ethernet
python3 tools/reverse_thread.py --update --update-wire private/desk.pcap "$MAC_LL" \
    private/reverse.txt "$TOKEN" "$SERVER" "$LAN_IP"
# Without the update
python3 tools/reverse_thread.py private/reverse.txt "$TOKEN" "$SERVER" "$LAN_IP"
```

For `--update-wire`, use the publishing Mac's unscoped link-local IPv6
address as `MAC_LL`. On a separate receiver, save a full classic Ethernet
pcap starting before registration and ending after the updated desk
queries, **before** typing `rename`. Keep the full trial capture separately.
The check requires multicast PTR, SRV, TXT and AAAA from that sender,
then a later cache-flush TXT with `v=3` while the original records are
still live. The Mac may send just the changed TXT. A goodbye, competing
publisher, return to `v=1` or changed port, target or address fails.
The transcript and capture share the token and advertised address.
Check the event times independently because the CLI transcript has no clock.

The checker compares the translated host under `default.service.arpa.`,
port, priority, weight, TXT bytes and AAAA, and reports the resolution
TTLs. The pinned CLI can print `HostAddress:0:0:0:0:0:0:0:0 TTL:0` when
the inline browse details omit AAAA. Only the browse may use that
placeholder. The following `servicehost` must return the publisher's
address with a positive TTL. A timeout, stale name or incomplete
resolution fails. Save a separate
disabled-proxy control and check for absence of LAN queries. To measure
silent expiry, isolate the publisher's link without sending a goodbye
and wait through the last observed TTL before repeating the browse.
Keep those controls separate from the explicit removal transcript.

### Full reverse discovery replay

For the seven-command trial, use one continuous Ethernet capture through
the final response and include a later frame to establish coverage. Keep
the publisher and proxy on distinct interfaces with stable link-local
addresses and MACs. Record events on the capture clock in UTC nanoseconds
as one `name timestamp` pair per line. Avoid ties at capture precision.

| Marker | When to record |
| --- | --- |
| `desk` | Immediately before the first Thread browse |
| `update` | Before sending the publisher update |
| `updated` | Before browsing the changed desk service |
| `rename` | Before sending the rename |
| `lamp` | Before browsing lamp, after all observed desk service TTLs expire |
| `remove` | Before removing lamp |
| `empty` | Before the final browse, after every observed TTL expires |
| `done` | On receiving the final Done |

Finish each resolution before the next publisher action. Confirm fresh
multicast records on the LAN before each positive browse. Long PTR TTLs
may outlast the SRV, TXT and AAAA records. Refresh the active service
with an independent LAN browse as needed. Save the desk PTR, SRV and
TXT goodbyes and all four lamp and host goodbyes. Keep the capture
isolated so the proxy issues a single-question PTR query without known
answers during the final browse.

Run `lab srp status` on the proxy immediately before and after that
browse, within ten seconds of each boundary. Save just the two raw
`mdns_lwip` lines, each prefixed with its UTC nanosecond timestamp and
one space. Use the proxy's Ethernet link-local address for `PROXY_LL`.

```sh
python3 tools/reverse_thread.py --update --lifecycle private/full.pcap \
  "$MAC_LL" "$PROXY_LL" private/markers.txt private/socket.txt \
  private/reverse.txt "$TOKEN" "$SERVER" "$LAN_IP"
```

Replay requires an active socket at both observations, increasing TX
and unchanged open, failure, drop, stale and stop counts. The capture
must show the proxy's question between `empty` and `done`. Review the
original timed transcripts and boot history separately. Counter samples
cannot exclude a reboot that reproduces the same values or establish
that a particular Thread request caused the LAN query. This procedure
has been tested with synthetic evidence only.

### Disabled browse and silent publisher loss

Run a separate trial with a fresh token. Keep the Thread DNS server
running throughout. Use a dedicated wired publisher and a separate
receiver on the router side of the link that will be isolated. Save a
continuous capture and record markers on the same clock as above.
Use distinct, stable Ethernet MAC addresses for the proxy and publisher.
Replay learns each sender from its multicast traffic. During the disabled
browse and publisher isolation windows it checks both the IPv6 source
and Ethernet sender of captured IPv6 mDNS packets, including unicast.
An additional link-local address on the same interface does not establish
silence.

1. Start with `lab srp mdns off`. Wait for `open=0 socket=0` and
   `released=1`. Publish desk and check all four live records on the LAN.
   Mark `disabled` just before the first Thread browse and `disabled_done`
   on its completion. Expect the named browse header and
   `Error 23: NotFound`. No proxy mDNS traffic should appear. Collect
   two timestamped `mdns_lwip` rows bracketing this command within ten
   seconds in `off.txt`. Keep this command and reply at the beginning of
   the transcript.
2. Enable the proxy once with `lab srp mdns on`. Wait for `socket=1`.
   Follow the ordinary `desk`, `update`, `updated`, `rename` and `lamp`
   steps. Require a fresh proxy PTR question during the first enabled
   browse. The same live publisher must now resolve. Keep the desk
   goodbyes from the rename.
3. Save a timestamped active status row after lamp resolves and within
   ten seconds before isolation. Replace the `remove` marker with
   `isolate`. Disconnect only the dedicated publisher's Ethernet link
   without stopping the publisher. Keep the proxy, receiver and client
   connected. Any captured mDNS from the publisher through the final
   response invalidates isolation. Do not use a lamp or host goodbye.
4. Wait beyond the latest observed expiry, including refreshes. Record
   `empty` and `done` and the two surrounding status rows as above.
   Require a fresh proxy query and a successful empty Thread response.
   The three active rows in `on.txt` must show one socket activation
   since the disabled control, bidirectional discovery traffic and no
   intervening restart or drops. End the capture before restoring the
   dedicated link and cleaning up the publisher.

```sh
python3 tools/reverse_thread.py --update --silent private/off.txt \
  --lifecycle private/silent.pcap "$MAC_LL" "$PROXY_LL" private/silent.times private/on.txt \
  private/silent.txt "$TOKEN" "$SERVER" "$LAN_IP"
```

Retain independent link and boot observations. A quiet capture alone
cannot prove the cable was disconnected. The native simulation tests
the DNS packets and callbacks. The CLI and socket checks use fixtures.
