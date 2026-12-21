# Roadmap

Build a Thread border router for Ethernet-connected ESP32 devices using
upstream OpenThread, ESP-IDF and lwIP. The network integration in this
repository must build from source without Espressif's `libopenthread_br.a`.
Keep forwarding and route publication independent of host silicon and radio
model. Board profiles select the host and wiring. The first transport uses
a W5500 and a UART Spinel radio co-processor (RCP). The ESP32-S3 and
ESP32-H2 are the reference pairing. Qualify each combination separately.

**Milestone 1 passed on the S3/H2 reference bench.** The Mac learned
the route automatically and reached the C6. See the [physical results](README.md#automatic-routing-over-direct-ethernet)
and [test procedure](README.md#automatic-route-test).

| Milestone | Status | Completion test |
| --- | --- | --- |
| 1. Ethernet-to-Thread ping | Passed on S3/H2 | A separate Thread peer replies through the router |
| 2. Automatic IPv6 routing | Lab echo transit demonstrated. Expiry, failover and renumbering tests open | A wired host reaches a peer without a static route |
| 3. Service discovery | Opt-in SRP and Ethernet mDNS built for three boards, proxies simulated | Services appear, update and expire on both networks |
| 4. Multicast and Matter | Passive Ethernet MLD monitor built for three boards, forwarding and Matter open | A controller commissions and controls real Thread devices |
| 5. Recovery and endurance | Startup, NVS recovery, OTA trial decisions and soak analysis host-tested | The same devices recover after faults and pass a sustained test |
| 6. Hardware portability | In progress | Each new hardware combination repeats the acceptance tests |

## Local verification on 21 December 2026

The pinned SDK checks and 130 host checks passed at `3a96f5e`. The suite
includes sanitizer runs, 168 simulated fault cycles, failover replay,
OTA trial decisions, synthetic health logs and simulated SRP advertising.
The following builds passed image and link checks with the vendor border
router archive excluded and the `br_lab` partition layout unchanged.

| Profile | S3 | C3 | Waveshare S3/H2 |
| --- | --- | --- | --- |
| Default factory | Pass | Pass | Pass |
| Opt-in dual-slot rollback | Pass | Pass | Pass |
| Opt-in Thread SRP on factory layout | Pass | Pass | Pass |
| Opt-in Ethernet mDNS on factory layout | Pass | Pass | Pass |

A clean `python3 tools/qualify.py` run at that revision recorded all
twelve images in one local report. All fourteen command logs and all
twelve build records matched on recheck. This covers compilation and
image checks only. The report checks tracked edits and
untracked file contents, modes and symlink targets at the start and end
of the run. Ignored build products and private logs stay outside that
fingerprint. OTA preflight still requires a clean checkout.
All profiles retain idle startup
by default. No hardware trials were performed in this run.

The integrated host suite passed on rerun, but the pinned upstream
`ot-test-srp_adv_proxy` simulation failed intermittently. One of twelve
standalone repeats failed in `TestSrpAdvProxyPendingNameConflicts` at
the first advertisement count. An earlier full run failed checking
key registrations in the delayed callback test. The expanded host suite
reproduced the pending-name failure at simulated time 23 s. The upstream
test checks the first advertisement 1 s after adding the service. The
client normally uses up to 500 ms of jitter, with longer windows for
server and address changes. Trace the actual delay and client state on
failure before attributing it to jitter. Keep the assertion enabled.
Another run failed the key registration count in
`TestSrpAdvProxyReplacedEntries` after a 1.2 s simulated wait and passed
on rerun. The same scenario later failed the second advertisement count.
That trace showed registration at 23.187 s and a client response timeout
at 24.987 s, just before the 25.200 s check. The simulation runner
now preserves failed traces in the build
directory under `<suite>.failed.*` so a rerun cannot overwrite them.
The [offline trace analyzer](docs/srp.md#diagnose-a-failed-advertising-proxy-simulation)
measured 13 ms of margin at the first check and 213 ms remaining after
the timeout in that run. The selected jitter was absent from the log.

## Next qualification run

The [December 21 resets](README.md#december-21-controlled-resets) used
`1fe3e39` with the six routing fixes. The images did not include the
additional startup, discovery and recovery work on the integration
branch. Use the reset results as a baseline. Qualify both S3/H2
hosts from the same candidate revision and record each image digest,
radio version, board profile and startup mode. Repeat the manual and
automatic checks after a cold boot. Published host-test results do not
establish physical behavior. Run the [paired capture check](FAILOVER-PLAN.md#check-both-router-identities)
on the pre-fault logs before comparing the two routers.

1. Check default idle boot, opt-in startup with delayed Ethernet, wrong
   dataset rejection, isolated-leader suppression and two-router return
   without re-entering the OMR or route preference.
2. Pull each Ethernet cable in turn with both routers running this project.
   Measure brief outages, gateway reselection, explicit withdrawal and
   natural expiry separately. Observe what happens after reconnect.
3. Repeat actual power removal in both directions at 1 Hz with normal and
   1,280-byte probes. Record the initial outage separately from election,
   delayed replies, query restarts and any later losses. Keep cold and
   steady-state runs separate.
4. Test splits with neighbors on both sides, independent prefix expiry,
   and A → B → A dataset changes with the manager enabled and disabled.
   See the [failover plan](FAILOVER-PLAN.md) for the evidence required.

## 1. Prove the packet path

The physical test used an isolated lab dataset and ICMPv6 echo traffic.
Automatic route discovery replaced the planned manual host route.

- [x] Build the S3 image and check the build graph, linker map and ELF
  for the expected source-built routing functions and absence of the BR archive.
- [x] Exercise requests, replies, hop limits, policy rejection and link loss
  in the host lwIP tests.
- [x] Boot the S3, communicate with the H2 over Spinel, and ping the W5500
  interface from a wired computer.
- [x] Form the lab mesh and publish the on-mesh prefix and Ethernet return
  route in Thread Network Data.
- [x] Attach an independent Thread peer. Verify its address belongs to the
  advertised prefix and is absent from the S3's address list.
- [x] Send five echo requests from the wired host. Record the selected route,
  replies, packet loss, round-trip times and both `lab stats` counter deltas.
- [x] Stop Thread on the peer, verify replies stop, then reattach and repeat.

A reply from the independent peer plus an increase in both forwarding
counters proves transit. Aim for five replies out of five. Report any loss.
The link-local Ethernet ping and the simulated round trip cover only parts
of this path.

## 2. Automate IPv6 routing

The [automatic route test](README.md#automatic-route-test) uses upstream
OpenThread's routing manager and the Ethernet infrastructure adapter.
Project CMake adds the manager sources independently of the IDF BR option.
The verifier checks the ELF for the manager and platform hooks and rejects
the vendor archive. The data path follows one favored Ethernet /64 and one
favored Thread OMR /64 and retains the ICMPv6 echo restriction.

The [C6 interface test](README.md#c6-interface-recovery) reproduced the
failure twice over Thread alone. Restoring the missing lwIP address on
the peer restored replies. The patched C6 passed three direct Thread
recovery cycles and [three wired cycles](README.md#ethernet-retest-with-the-patched-c6)
without manual repair or a routing manager restart. The S3 also passed
[Ethernet cable recovery](README.md#ethernet-cable-recovery) and connected
withdrawal with the W5500 filter change. The Mac retained its route during
the short outage. The [route expiry procedure](FAILOVER-PLAN.md#measure-route-expiry)
now pairs Ethernet advertisements with host route samples. Offline fixtures
cover refreshes, withdrawals, handoffs, stale routes and missing evidence.
[Simulated 32-minute replays](tests/expiry_replay.py) exercise VLAN-tagged
advertisements with overlapping 1,800-second lifetimes and up to three
publishers. They check for interrupted routes and unsupported handoffs.
Physical expiry remains open. Run a single-router outage longer than the
advertised lifetime, then repeat with both routers on a shared OMR. The [dual-router bench](README.md#dual-border-router-failover)
verified both directions of controlled handoff and sudden loss of the
Espressif Ethernet link with a shared OMR prefix. The [source-built pair](README.md#two-source-built-border-routers)
also passed controlled handoffs in both directions with a shared OMR.
With the [idle-boot and partition guards](README.md#failover-with-the-partition-and-idle-boot-guards),
both S3 reset directions recovered without intervention. The Mac briefly
reselected a stale next hop when Waveshare became leader. A lone leader
held back advertisements. [Physical leader power loss](README.md#physical-leader-power-loss-with-the-guards)
also recovered without intervention, with 10 missed probes at failover
and 16 at election. The [reverse trial](README.md#reverse-physical-power-loss)
lost 20 consecutive probes at failover and 17 at election, plus one
isolated miss. [Buffered election recovery](README.md#preserving-packets-during-leader-election)
delivered all election probes in six reset trials. The slowest election
reply took 1.818 s. Investigate a later isolated loss, reduce this delay,
use the [handoff replay](FAILOVER-PLAN.md#separate-gateway-selection-from-survivor-traffic)
to isolate the initial 21–29 missed probes, and repeat
both physical power tests. Test splits where both partitions have
neighbors and independent automatic prefixes over
the full deprecation period.
A host retaining an old Ethernet source address can still lose reachability.

The default filter passes Ethernet-initiated echoes and the matching
direction of replies. An [opt-in reverse test](README.md#optional-thread-initiated-echo)
also passes Thread-initiated echo to one wired host in lwIP simulation.
Automatic mode pins the grant to one wired address and one Thread peer.
Host checks cover endpoint substitution, link loss, route withdrawal and
renumbering. Verify peer-initiated echo on hardware. The manual
[application experiment](docs/application.md) admits one UDP or TCP
service port. Host tests cover transit through lwIP and locally generated
Time Exceeded and Packet Too Big replies. The manual UDP path also
checks peer Port Unreachable replies against the active client window.
Verify both directions, expired
hop limits, MTU signaling and link-local isolation on the wire. General
application routing and other peer-generated errors remain open. Keep
the restricted experiment available during development.

**Pass when** a wired host learns the Thread route automatically, traffic
works in both directions, and a cable disconnect and reconnect withdraws
and restores reachability without leaving a stale route. Test hop limits,
MTU handling and link-local traffic isolation.

## 3. Make services discoverable

The [Thread-local registration experiment](docs/srp.md) adds a manual
SRP server and Thread-only DNS-SD responder to a separate build. The
experimental `--mdns` profile connects the SRP advertising and DNS-SD
discovery proxies to native mDNS through an Ethernet-bound lwIP socket
without the vendor archive. Only `lab srp mdns on` in a ready manual
session brings up OpenThread's infrastructure interface for discovery.
The automatic routing manager stays disabled. Socket failure, address
loss or an interface index change requires a fresh opt-in.
Host tests cover the upstream proxies with simulated DNS-SD callbacks,
the real lwIP socket code in a host harness and the worker's response to
loss of gateway readiness. The [publishing lifecycle simulation](docs/srp.md#simulated-publishing-lifecycle)
checks rename, a changed port, retained keys, renewal without duplicates,
silent lease expiry and platform restart before and after expiry.
A second run caps KEY leases at 900 seconds in simulation. It checks each
withdrawal 1 ms either side of its deadline while the server stays up.
The [reverse discovery simulation](tests/reverse_discovery.cpp) checks
that a Thread browse starts no LAN work before opt-in, drops withdrawn
records and rejects old-interface replies after a link change. Both
simulations keep automatic routing disabled and use a fake LAN platform.

Verify registration, advertisement and withdrawal on an isolated Ethernet
link. For the reverse test, publish a uniquely named UDP service on the
LAN with an IPv6 address reachable from Thread. Use a Thread client to
browse the service type under `default.service.arpa.` against the router's
Thread address. Resolve the instance and compare its port, TXT data and
AAAA records with the LAN publisher. Record the returned TTLs. Rename
and then remove the service. After cache expiry, confirm that fresh
queries no longer return stale records. Repeat with `lab srp mdns off`
and verify no LAN browsing occurs. This checks discovery only. Application
transit is separately restricted. Upstream DNS resolution and MeshCoP
advertisements for commissioning remain open.

**Pass when** a LAN client can browse and resolve a Thread service, a Thread
client can find a LAN service, and renames, lease expiry and reconnection
remove stale records without duplicating advertisements.

## 4. Validate multicast and Matter

The [listener tracker](docs/multicast.md) exercises scoped decisions,
joins, expiry, leaves and duplicate suppression. Host tests verify UDP
and ICMPv6 checksums before a packet can enter the duplicate cache. The experimental mDNS
image includes an opt-in passive Ethernet MLD monitor. Host tests combine
MLDv2 reports with simulated Thread listener events in one tracker.
A separate [BBR host simulation](docs/multicast.md#openthread-backbone-router-integration-on-the-host)
connects the pinned OpenThread listener table to the tracker. It checks
silent renewals, expiry, scope filtering and recovery after capacity or
role loss. Hardware report visibility and a serialized handoff from
OpenThread to the Ethernet monitor remain open. Test actual
forwarding on both links before enabling Matter group traffic.
Exercise commissioning, discovery, commands and subscriptions with a real
Matter controller, one always-on Thread device and one sleepy device.

**Pass when** both devices can be commissioned, controlled individually
and reached after reconnecting. Verify group commands reach the intended
subscribers and link-local multicast stays on its own link.

## 5. Qualify recovery and endurance

The [opt-in startup profile](README.md#unattended-lab-startup) binds
automatic routing settings to a commissioned lab dataset. NVS recovery
commands and the profile have host coverage. Cancellation tests now
interrupt Ethernet driver startup, a dropped link and the final step
before applying the saved profile. Host tests also check that a skipped
profile cannot override an accepted cancellation and that only a failed
link wait retries activation. Test startup and cancellation on spare hardware,
including persistent opt-out and failure to restore the saved profile.
Keep idle startup as the default until physical qualification.

The host worker test advances a simulated clock through 168 hourly fault
cycles. Each cycle fills the receive queue, disconnects Ethernet, detaches
and rejoins Thread, then fails four consecutive lwIP route callbacks.
It checks forwarding on every 500 ms tick and counts stale messages and
recoveries. Hardware endurance, radio stability, scheduling and memory
headroom still require the sustained trials below.

The [offline health analyzer](docs/health.md#offline-endurance-analysis)
checks saved samples for coverage gaps, resets, resource pressure and
counter discontinuities. It recognizes both W5500 and P4 USB task lists
and rejects mixed captures. Optional checks match the firmware digest
at both ends of a capture and require successful IP traffic in both
directions in each interval. Synthetic tests cover both durations with
active and idle counters.
Physical soak and endurance evidence remains open.

The [opt-in OTA trial](docs/ota-rollback.md) now checks local startup
before confirmation. Host tests cover deadline races, timer setup
failures and loss of the fallback during an OTA metadata write.
The checkpoint distinguishes intentional idle boots from failures to
validate or start a saved profile. The verifier also checks the boot,
interrupt and idle-task watchdog settings. Physical watchdog resets
and rollback to a known-good slot remain open.

Protect the stored dataset across upgrades and restarts. Exercise cold
power-up, delayed Ethernet, cable loss, RCP reset and interrupted UART
communication. Capture [`lab health`](docs/health.md) before and after each
fault to track heap, stack headroom, message buffers, child capacity and
reset reasons. Measure end-to-end packet loss with independent probes.

**Pass when** the original mesh and Matter devices recover without manual
repair or re-pairing. Run a 48-hour mixed-traffic soak followed by a
seven-day endurance run. Publish hardware, firmware revisions, test loads,
observed failures and recovery times. Verify rollback before considering
deployment.

## 6. Expand hardware coverage

The [qualification runner](tools/qualify.py) records SDK revisions and
hashes for factory, dual-slot, SRP and mDNS images. The profile field
distinguishes the three builds that share a factory layout. Record radio versions separately on hardware.
The S3 and C3 profiles exercise Xtensa and RISC-V builds. Next, test a second UART
Spinel RCP on the reference host, then reuse a known working RCP on
the C3. Record the RCP version, link settings, boot log, network data
and physical peer ping for each pairing. Change one variable at a time.

The 16 MB Waveshare S3/H2 has a verified board profile and passed
physical transit as a second router. Repeat with other board revisions
before generalizing these results.

The [Waveshare ESP32-P4-Module-DEV-KIT and ZBT-2 profile](experiments/p4-router/README.md)
links the shared CDC transport, custom Spinel callbacks and IP101 Ethernet
without the vendor BR archive. It remains outside the UART build matrix.
The December 21 bench test confirmed RCP identity, leader election, manual
Network Data publication, wired IPv6, idle reboot and automatic forwarding
to a C6 on both USB transport revisions. The newer factory build verifies
the installed transport contents against the lock and records EMAC,
USB host and CDC task stack headroom. These checks have build and host
coverage only. Verify link recovery, USB recovery
and peer-initiated traffic before qualifying the pairing.
Evaluate the MP10 and native-radio
ESP32-S31 hardware independently. Keep NAT64, Wi-Fi backbone support and
a management UI separate from the initial Ethernet milestones.

## Evidence for every milestone

- Run [host tests](tools/test.sh) and [firmware verification](tools/verify.py)
  for each candidate. Record the ESP-IDF, OpenThread, lwIP, Ethernet driver
  and RCP versions with the exact application digest.
- Distinguish simulated tests from physical tests. Retest the packet path
  after changing SDK, hardware or transport.
- Use spare hardware and attended USB flashing. Keep datasets, keys,
  packet captures, device backups and raw console logs out of public reports.
