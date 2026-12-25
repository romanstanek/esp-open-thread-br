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
| 2. Automatic IPv6 routing | Lab echo transit and physical handoffs demonstrated. Expiry replayed offline. Repeat failover and renumbering on candidate hardware | A wired host reaches a peer without a static route |
| 3. Service discovery | Opt-in mDNS built for four bench profiles. Native discovery tested both ways in simulation | Services appear, update and expire on both networks |
| 4. Multicast and Matter | Host multicast and virtual Matter commissioning, commands and reports tested. Physical forwarding and Matter open | A controller commissions and controls real Thread devices |
| 5. Recovery and endurance | Startup, NVS recovery, OTA trial decisions and soak analysis host-tested | The same devices recover after faults and pass a sustained test |
| 6. Hardware portability | S3, Waveshare, P4 and MP10 flashed and boot-verified. C3 build verified. Candidate recovery trials remain open | Each new hardware combination repeats the acceptance tests |

## Progress estimate on 25 December 2026

For planning, give each milestone one point for implementation, one for
automated testing, one for a representative physical demonstration and
one for completing the full acceptance procedure. Count a stage only
after the preceding stages. This measures breadth of evidence. It does
not predict remaining effort or readiness for production.

| Milestone | Points | Next evidence needed |
| --- | ---: | --- |
| Packet path | 4/4 | Retain reference regression coverage |
| Automatic routing | 3/4 | Repeat power loss, expiry and renumbering on the candidate |
| Discovery | 2/4 | Publish, update and expire a real service across the two links |
| Multicast and Matter | 2/4 | Verify forwarding on hardware and commission a real device |
| Recovery and endurance | 2/4 | Verify physical recovery, rollback and sustained operation |
| Hardware coverage | 3/4 | Complete the acceptance procedure for each board |

The estimate is 16/24 points (67%). One of six milestones has completed
all acceptance steps. The score is an engineering estimate, separate from
the packet delivery rates and the count of tested hardware pairs.

Clean candidate `f4210d7` passed the full host suite, all four Backbone
TMF builds, all 12 synthetic replays and a separate artifact recheck.
The report in `build-clean-fleet-f4210d7/build-fleet-qualification`
identifies commit `f4210d7e7c1d844b921aef3e4d0ea7e7812f6ac5`.
Its SHA-256 is
`6cabcf5d8b385711c34526797d9c15e5b4eae7e345b0a450312c5f3ad8d8d18a`.

| Board | ELF SHA-256 prefix |
| --- | --- |
| Reference S3 | `0bd20bb1443c2a1c` |
| Waveshare | `380a8b0588d4d6b8` |
| SONOFF MP10 | `3c9ca6e1524e11f0` |
| P4 | `14ccf80bd61398f4` |

The [interface binding fix](FAILOVER-PLAN.md#check-the-ethernet-binding-before-automatic-startup)
checks OpenThread's actual Ethernet index before arming. The host
tests also confirmed that eight unresolved mDNS replies blocked a
conflict probe and stopped publication. A late neighbor advertisement
released no stale replies. Rearming restored all eight slots. Separate
P4 host tests kept USB quarantined when an obsolete power query failed
during a second disconnect or recovery.

The first development host run failed the [upstream SRP retry check](docs/srp.md#replay-the-exact-send-boundaries).
The independent clean qualification passed with the original deadlines.
The controlled 66 ms overrun test was added afterward in `ca01976`.
The candidate replay included 48 simulated handoffs and the paired
48-hour and seven-day endurance simulation.

Cleanup removed 8,676 compiler intermediates (4,453.4 MiB) and left
854 MiB. All four ELFs contain withdrawal receipts. Saved factory
partition tables matched and generated bootloaders differed only in
timestamps and trailers. Historical slot backups did not match the
installed apps. No current readback, flash or hardware trial took place.

Earlier clean candidates (`a261523`, `043dab1`, `b42886d`, `344a4d6`) and
chronological December 21–25 qualification, soak, and simulation journals are
archived in [docs/logs/roadmap-2026-12.md](docs/logs/roadmap-2026-12.md).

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

At `49bea10` all five sanitizer-enabled host worker profiles passed the
[silent dataset change tests](FAILOVER-PLAN.md#2-bind-automatic-routing-to-the-current-thread-network).

At `445af36` the automatic worker invalidates an installed route if
it cannot reacquire the OpenThread lock or recover the same instance.
At `96fac20` a failed dataset read can no longer be hidden by a second
read during the same leader promotion or manual Backbone TMF poll.
Both failures reproduced against the previous code. The five sanitized
worker profiles passed first-install and refresh fault injection and
three-second requalification. The Backbone TMF profile also confirmed
one dataset read per ready manual poll with the service idle or active.
Hardware latency and recovery after these faults remain unmeasured.

The [delayed advertisement tests](FAILOVER-PLAN.md#delayed-advertisements-during-recovery)
at `d3412e7` reproduced stale positive RIO output after DAD recovery
and a delayed withdrawal after forwarding resumed using forced callback
ordering. All five sanitized host worker profiles passed after the fix.
Four lwIP configurations passed transit tests. An advertisement with
any positive RIO during shutdown is rejected in full, so capture the
actual withdrawal on the wire.

Incremental Backbone TMF builds at `d3412e7` passed fleet verification.
Simulated consoles exercised 48 discovery queries, 48 handoffs and four
restorations. These images were not flashed. The four-board endurance
run on `5c76c9d` cannot qualify these changes.

| Board | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| s3 | 1115520 | `304435953ba1056f59065845e35f9e7b8b22f9b874cc9dfabf3b0444e92a800a` |
| waveshare | 1115536 | `400cc39f8a9acd97153cb2d08607083bde1dd872468a51074a7f01dba672d8ff` |
| mp10 | 1120864 | `163d5e85528b11a276332dbfae096d8f98a0d1f55bcf37ec59daa7189b022b93` |
| p4 | 1313536 | `ec7aa559cb0ef90b75ebb2edb1f4b2d17814cc9ec30c79c5387f5afb15cdd8d9` |

The [C6 interface test](README.md#c6-interface-recovery) reproduced the
failure twice over Thread alone. Restoring the missing lwIP address on
the peer restored replies. The patched C6 passed three direct Thread
recovery cycles and [three wired cycles](README.md#ethernet-retest-with-the-patched-c6)
without manual repair or a routing manager restart. The S3 also passed
[Ethernet cable recovery](README.md#ethernet-cable-recovery) and connected
withdrawal with the W5500 filter change. The Mac retained its route during
the short outage. Host simulations cover carrier loss observed before the
Ethernet event, rejected interface-down notifications and stale queued
ND traffic after carrier returns. Repeat those cases on hardware.
The [link-local setup retry](README.md#ethernet-link-local-recovery)
passed host tests for missed Ethernet callbacks and duplicate addresses.
Factory images at `4c8a266` passed local layout and linkage checks for
S3, Waveshare S3, MP10 and P4. The same four profiles also passed with
`--btmf` enabled. These builds have not been flashed.
In [200 simulated cable outages](docs/renumbering.md#simulated-cable-return-during-renumbering)
the returning router kept the survivor's automatic prefix in all 100
automatic trials. A configured higher preference reclaimed the original
prefix in all 100 controls. In a second 200 simulated returns, the
survivor forwarded 100/100 in-flight sleepy replies with automatic
preference and rejected 100/100 after switching back to the higher
priority prefix. Later probes to the winning prefix passed through both
routers. Physical return and [wired replay](docs/renumbering.md#replay-wired-echoes)
remain open.

The [route expiry procedure](FAILOVER-PLAN.md#measure-route-expiry)
now pairs Ethernet advertisements with host route samples. Offline fixtures
cover refreshes, withdrawals, handoffs, stale routes and missing evidence.
[Simulated 32-minute replays](tests/expiry_replay.py) exercise VLAN-tagged
advertisements with overlapping 1,800-second lifetimes and up to three
publishers. They check for interrupted routes and unsupported handoffs.

In [100 Nexus simulations](tests/renumber.cpp) with Thread Radio Encapsulation
Link (TREL) enabled, a connected router stopped
border routing while a second router remained active. Each used a distinct
configured OMR /64. The first withdrew its route immediately. The survivor
advertised the replacement and lowered the old route's preference after
2.004–3.714 s. Its first zero lifetime for the old route came after
302.001–305.404 s. A sleepy child preferred the replacement within
1.2–2.0 s and removed its deprecated address after 301.2–302.0 s.
The independent Thread leader reached both addresses during overlap.
After removal only the replacement answered. Repeat on Ethernet with
automatic prefixes using the [paired route and peer trial](docs/renumbering.md).

With [the same 100 seeds](tests/renumber.py) and abrupt simulated power
loss, the failed router sent no withdrawal. The leader observed link loss
after 93.9–100.8 s. It released the router ID and removed the old prefix
from Network Data in the same 100 ms sampling interval, 271.1–323.4 s
after the cut. The survivor advertised the replacement at 273.801–324.829 s.
The child preferred its new address at 271.4–326.6 s and removed its old
address at 571.4–626.6 s. Thread-local probes again reached both addresses
during overlap and only the new one after removal.

The survivor sent its first zero lifetime for the old route at
573.152–624.829 s. **The failed router's own last advertisement still
had 1,752–1,757 s left at power loss.** These are separate next hops.
The advertised lifetime alone cannot establish how long a Mac retains
or selects the failed next hop. Keep the host connected and record the
route through that later deadline.

The [extended Nexus power cuts](docs/renumbering.md#replay-the-simulated-advertisements-through-as-deadline)
continued past the failed router's independent RIO deadline. All 100
TREL and 100 radio-only runs passed. The simulator's captured Ethernet
advertisements agreed with the internal timing measurements. The final
observed NEW advertisement came 38.455–165.574 seconds past the deadline
with TREL and 34.065–197.771 seconds past it on radio alone. In each run
the independent leader received replies from the sleepy child's NEW
address and B's NEW address. No reply arrived during the ten-second
OLD probe window. A [separate replay](docs/renumbering.md#optional-strict-replay-of-a-silent-cut)
can now compare both advertisers with paired Mac route samples. That
physical test remains open.

The [Nexus power-return trials](docs/renumbering.md#simulate-power-return-after-expiry)
passed 100 seeds per row. Times start when A powers up. Convergence
requires both routers to favor the same OMR, the leader to publish the
winning route in Network Data and the sleepy child to prefer that prefix.

| Transport | Prefix policy | Convergence | A’s first winning RIO |
| --- | --- | ---: | ---: |
| Radio only | Automatic | 22.6–142.4 s | 31.935–152.109 s |
| TREL enabled | Automatic | 22.9–140.7 s | 32.502–149.816 s |
| Radio only | A high | 25.2–146.3 s | 30.885–151.259 s |
| TREL enabled | A high | 25.2–145.2 s | 34.055–151.161 s |

Automatic selection preserved the child's NEW address on every return.
Reapplying high preference to A triggered a second renumbering and
restored the child’s exact pre-cut OLD address. The leader reached both
A and the child after the retired address stopped answering. The fixture
starts Thread and routing explicitly. A separate [automatic return
replay](docs/renumbering.md#capture-automatic-power-return-on-the-physical-bench)
checks the two Mac route tables against each router's advertisements.
Synthetic trials detected a short lapse between samples and an expired
selected gateway even while the other router remained valid. Physical
recovery and host route selection remain open.

In [400 simulated early returns](docs/renumbering.md#restore-power-while-both-addresses-still-answer),
A restarted after both sleepy child addresses answered. Automatic
selection preserved NEW and the original OLD expiry. High preference
restored OLD with no observed address gap at 100 ms resolution. In 126 of 200 automatic
runs, B's last positive OLD advertisement had a deadline later than
the observed address removal, by up to 5.528 seconds. Capture the host
route and the child address independently during physical recovery.

In a [separate wired simulation](docs/renumbering.md#compare-wired-and-thread-reachability-during-power-return),
the survivor rejected the retiring address in all 400 trials while it
still answered the Thread leader. All 800 preferred-address probes
succeeded. Both simulated gateways had installed the winning prefix.
Physical trials still need the actual host route and gateway counters.

In [400 matched Nexus comparisons](docs/renumbering.md#separate-ingress-from-return-routing-after-power-restoration),
moving requests to restored A left replies on survivor B. Lowering B's
Thread external route preference moved the next preferred-address reply
to A. The largest round-trip gains came before the sleepy child received
the request. The return interval changed by at most 4 ms.

In [400 paired second cuts](docs/renumbering.md#cut-power-to-the-survivor-after-the-original-gateway-returns),
all six simulated requests through restored A reached the sleepy child
in each run. At equal preference, the first four replies were lost
after B went offline. Steering the Thread return route to A before
the cut preserved all six replies in the first minute. In the
[extended simulation](docs/renumbering.md#follow-the-sleepy-child-beyond-bs-last-route-lifetime),
158 of 400 automatic runs had up to 5.2 seconds with only a deprecated
address from the two prefixes. All 800 runs answered at the original
address through A after B's advertised route expired. In [158 matched
repeats](docs/renumbering.md#probe-the-deprecated-address-during-the-transition)
the Thread leader reached the deprecated address at the start of every
gap while A rejected every wired request to it. [Retrying the original
address](docs/renumbering.md#retry-the-original-address-after-a-rejected-wired-request)
at the first sampled registration and after ten seconds worked in
all 158 pairs. The earlier send saved about five seconds in ten pairs.
In 146 pairs the first route advertisement preceded registration.
[Retrying at the next sample](docs/renumbering.md#retry-on-the-first-advertisement-for-old)
produced 15 of 158 replies. Waiting five seconds after that advertisement
produced all 158 replies but could add five seconds versus the ten-second
retry. In an [all-seed polling sweep](docs/renumbering.md#vary-the-sleepy-polling-interval-after-the-second-cut)
without diagnostic probes, the same five-second wait missed 65 of 400
requests at eight-second polling. Matching the wait to the configured
interval delivered 1,200 of 1,200 replies across one-, five- and
eight-second settings. With [simulated ESP query timers](docs/renumbering.md#compare-a-delayed-first-send-with-retries-after-a-second-cut),
an early failed lookup left all 308 ten-second retries blocked despite
parent registration. All recovered at twenty seconds. Waiting ten seconds
before the first send worked in all 600 controls without knowing the
polling interval. In [matched Nexus replays](docs/renumbering.md#send-one-child-report-during-address-resolution),
one child report at nine seconds restored all 308 ten-second retries
with ESP timers, even when the gateway denied forwarding the report.
The [gateway report trace](docs/renumbering.md#observe-a-report-on-a-physical-gateway)
distinguished arrival from admission in 949 simulated pairs and linked
in all four Backbone TMF board builds. Verify address discovery, resolver
state and delivery on hardware. Capture incoming child traffic at the
gateway as well as on Ethernet.

The [bounded probe comparison](docs/renumbering.md#compare-bounded-probes)
used the same simulated topology with six successful eight-byte echoes
to the original router's mesh-local RLOC before failure. Senders continued
every five seconds. Each row covers 100 seeds. Times run from power loss
to the sleepy child preferring the replacement address.

Nexus enables TREL by default. The compiled router configuration on all
four candidate profiles has `OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE=0`.
Disabling TREL at runtime on all four simulated nodes gives a closer
radio comparison. Ethernet advertisements remain active in both runs.

| Senders | Requests per sender after cut | TREL median (range), s | Radio only median (range), s |
| --- | ---: | ---: | ---: |
| None | 0 | 291.35 (271.4–326.6) | 293.8 (276.0–326.6) |
| Leader | 4 | 291.3 (261.1–326.5) | 290.95 (266.0–326.1) |
| Surviving border router | 4 | 291.15 (266.0–326.5) | 291.1 (266.1–336.4) |
| Both together | 4 | 286.5 (261.0–316.0) | 216.1 (191.1–246.2) |
| Both together | 5 | 111.1 (106.2–111.6) | 111.1 (106.2–111.7) |
| Both 2.5 s apart | 5 | 111.2 (106.3–195.9) | 116.3 (115.9–116.7) |

With five requests on each sender both outbound link qualities reached
zero within 21.1 s. With TREL the leader still reported an established
link until the router ID disappeared. Direct retry counters cover all
interface traffic, including forwarding. They cannot identify which
sender caused a specific failure. Healthy controls kept the original
prefix and delivered every probe. A radio-only control dropped outbound
IEEE 802.15.4 data and acknowledgments from the live publisher for
25 seconds. Both neighbors saw zero outbound quality, yet the leader
kept the prefix and both direct links recovered. These simulations run
upstream OpenThread without the ESP partition guard.

The firmware now skips router neighbors
with failed lookups, no established link or zero quality in either direction when
qualifying a partition. Host worker tests cover alternative neighbors,
the 1.5 s loss debounce and three-second recovery. No recurring probes
were added to the firmware. The simulated senders knew the target and
used a fixed schedule. Verify radio load, asymmetric loss and real wired
recovery before enabling automatic probes.

An [automatic leader-loss replay](docs/logs/failover-simulations-2026-12.md#automatic-routing-during-simulated-leader-loss)
measured a 42.649 s gap between leader promotion and route publication
with the stock OpenThread notifier. With simulated wired traffic and
the firmware lwIP queue, the first reply reached Ethernet at 173.002 s
after the cut. An isolated notifier experiment reduced that to 131.230 s.
The change is confined to Nexus. The [100-seed comparison](docs/logs/failover-simulations-2026-12.md#varying-the-cut-time)
found identical recovery times with a 10 ms delay after route selection.
At the earliest observed switch 66 pairs improved and two slowed down.
Verify the scenario on hardware before considering a firmware change.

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
both physical power tests. The [power-cut replay](FAILOVER-PLAN.md#replay-a-selected-leader-power-cut-through-election)
tracks repeated gateway changes through promotion. In a synthetic
233-probe full-size trial, 10 initial misses and 16 later misses produced
a maximum reply gap of 17 seconds. The original physical trials lack
the independent tap evidence needed to assign these paths per probe.
Test splits where both partitions have
neighbors and independent automatic prefixes over
the full deprecation period.
A host retaining an old Ethernet source address can still lose reachability.

The default filter passes Ethernet-initiated echoes and the matching
direction of replies. An [opt-in reverse test](README.md#optional-thread-initiated-echo)
also passes Thread-initiated echo to one wired host in lwIP simulation
and on the [four-board bench](README.md#four-board-reverse-echo-on-22-december-2026).
Automatic mode pins the grant to one wired address and one Thread peer.
Host checks cover endpoint substitution, link loss, route withdrawal and
renumbering. The candidate also rejects queued reverse echo and Matter
requests across a withdrawal, including requests issued while routes
were unavailable, even if both /64s return unchanged. Repeat those
negative controls on hardware. The manual
[application experiment](docs/application.md) admits one UDP or TCP
service port. Host tests cover transit through lwIP and locally generated
Time Exceeded and Packet Too Big replies. The [wired UDP checker](docs/application.md#wired-udp-error-capture)
passed on synthetic Ethernet records from four host lwIP profiles.
Independent tap evidence remains open. The manual UDP path also
checks peer Port Unreachable replies against independent 30-second
request deadlines. A simulated lwIP peer generates the closed-port
error, and the return path drops its replay. The host harness also
checks Time Exceeded for a Thread reply just before client expiry.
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
without the vendor archive. Manual discovery keeps the routing manager
disabled. [Automatic discovery](docs/srp.md#discovery-with-automatic-routing)
borrows the running infrastructure interface only after route installation.
Both modes require explicit SRP and mDNS startup. Socket failure, address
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
records and rejects old-interface replies during active SRV, TXT and AAAA
lookups. It verifies replacement data and individual TTLs for a reused
instance name, then an empty browse after withdrawal. The December 22
tests delay a service conflict across two platform restarts and interrupt
an AAAA lookup before replacing the target host on the same interface.
The lwIP harness separately verifies that a full old receive queue cannot
crowd out the first new reply after a socket restart. Both proxy simulations
keep automatic routing disabled and use a fake LAN platform.

On 22 December, 20 runs of the [native proxy test](tests/native_mdns.cpp)
used a running OpenThread routing manager, a simulated Thread network
and the firmware mDNS binding. An independent decoder checked the
registered OMR address, browse results, rename, port update, restart
and silent expiry. The Ethernet socket was simulated. The mDNS build
passed artifact checks for S3, Waveshare S3, MP10 and P4. The four
endurance images remain unchanged.

All 20 runs of the [native reverse test](tests/native_reverse.cpp)
resolved a simulated LAN printer from a Thread DNS client. The tests
covered rename, same-name replacement of port, TXT and address, silent
expiry, restart and withdrawal. A separate lwIP regression reproduced
a stale unicast reply when a neighbor advertisement arrived after
shutdown. The mDNS adapter now retains unresolved replies until it can
recheck the session and route. Physical discovery remains open.

On December 23, all five host worker profiles passed. The discovery
profiles now check a transient prefix reversal during installation and
loss of the last eligible neighbor at the restart deadline. Each had
previously allowed a stale restart. The pinned lwIP harness also
verified that 16 out-of-scope packets leave room for 16 valid mDNS
datagrams before a poll. In separate native OpenThread simulations,
20 pending retries published only the updated service and 20 retries
after renumbering advertised it on the replacement OMR. These native
runs use the SRP and mDNS adapters with a simulated Ethernet backend.
They do not exercise the worker or prove delivery on a physical LAN.

Incremental Backbone TMF builds at `97b44a4` passed the fleet checks
for S3, Waveshare, MP10 and P4. The [split discovery rehearsal](docs/srp.md#replay-all-five-discovery-phases)
used those artifacts with synthetic registrations, 48 Thread DNS
queries and four Ethernet captures. Repeat on hardware with a separate
browser to verify silence while both proxies are off and fresh replies
from both after restart.

The 23 December rehearsal with retained `c1bf9e2` images checked 40
pairs of simulated group and host status replies across five phases.
All 48 DNS queries and four LAN captures passed replay. Separate
fault tests introduced active permissions in 12 runs and changed
historical counters with permissions off in 32 runs. All 44 stopped
before removing the disposable host and left both mDNS sockets off.
The permission parser also accepted ten samples from five compiled
host networking configurations. Physical discovery still needs a
separate browser and receiving tap after the endurance reservation.

On 24 December a simulated 100-second UTC jump shortened the original
post-removal wait from about 115 seconds to 32 seconds. Temporary P4
route loss and pending group standby also passed unnoticed. The
[withdrawal runner](docs/srp.md#run-all-five-phases-from-the-console-owner)
now rejects all three before the final probes. It checks both clocks,
samples all four boards during the wait and allows a full 180-second
cache lifetime after the first pre-removal probe. Native Nexus replay
passed 100 radio-only and 100 TREL seeds. The survivor's complete
post-expiry answer took 20–120 simulated milliseconds on both builds.
These timings exclude the cache wait.

The [Ethernet capture checker](docs/discovery-trial.md#check-the-ethernet-capture)
replayed 20 native OpenThread trials in synthetic Ethernet frames.
Each run exercised a same-name port and TXT update, explicit removal,
rename, a second browse beyond the initial lease, silent expiry and
a fresh control registration. Tests rejected stale records, incomplete
phases, a second publisher and a premature post-expiry browse.
In 20 additional simulations, each run sampled the server 220 times.
Each showed two renewals and bounded deletion to one second. The first
PTR goodbye matched the final projected expiry to the simulated
millisecond. The [lease check](docs/discovery-trial.md#correlate-withdrawal-with-server-expiry)
rejects immediate withdrawal and a frozen remaining lease. No physical
discovery traffic was captured during the endurance run.

The [startup timing experiment](docs/srp.md#follow-a-registration-beyond-the-first-second)
followed 300 simulated SRP registrations through pending name conflicts,
commit and removal. Three of 200 baseline registrations and 68 of 100
earlier registrations reached the platform after the first second.
All completed. In another 200 trials, client retries reused the pending
DNS-SD requests. Four first requests met the 1,200 ms checkpoint while
their retries missed the 3,200 ms checkpoint. All 200 committed and
then withdrew the service. The original upstream checks remain enabled
and can still fail on these timing boundaries.

Separately, 30 native mDNS trials replayed a registered
service at startup. The first complete unsolicited PTR, SRV, TXT and
OMR AAAA advertisement arrived after 771–990 simulated ms (median 909).
The later browse took 29–114 ms for a complete answer (median 62.5).
These timings cover different operations and exclude hardware latency.

A [two-server discovery trial](docs/srp.md#service-discovery-across-a-router-outage)
covered 100 Nexus seeds per scenario. Fresh LAN resolution after planned
withdrawal took 2.0–11.7 simulated seconds. A power cut took 138.3–171.4
seconds, mostly waiting for Thread Network Data to remove the old
endpoint. With [TREL compiled out](docs/srp.md#radio-only-discovery) the
corresponding ranges were 2.1–11.7 and 138.4–197.5 seconds.
A [continuously observing browser](docs/srp.md#continuous-observation-through-power-loss)
retained a complete record set in every 100 ms sample across 200 simulated
early power cuts. With TREL disabled it learned the changed UDP port and TXT
135.0–165.3 seconds after power loss. The surviving router delivered UDP
to the updated Thread endpoint.

In a separate [simulated LAN test](docs/srp.md#ethernet-udp-after-discovery),
200 trials delivered UDP requests and replies before and after discovery
failover through the production lwIP forwarding code. The first return
path differed from the request path in 100 trials. The harness selected
the ingress router. Each gateway ran independent lwIP and policy state.

With a [315-second delay before power loss](docs/srp.md#independent-grants-and-delayed-power-loss),
all 200 trials reproduced one-way failure when the return router's grant
expired or was revoked. Re-arming restored delivery. Discovery also
disappeared for 63.0–103.7 simulated seconds. Another 200 idle controls
without grant changes or pre-fault traffic lost the same four records
at the same first sample for every matched seed. Idle gaps lasted
62.2–105.7 seconds. Recovery of the listing did not restore a revoked
grant. In 200 idle runs all 800 observed record losses matched their
advertised expiry within 100 ms.

An [experimental publisher setting](docs/srp.md#cache-expiry-and-client-timeout-switching)
reduced median time to the updated listing from 192.2 to 93.6 simulated
seconds across 100 matched radio-only seeds. All three-reply loss controls
with both servers alive triggered a false switch and a duplicate-name
error before recovery. This client option remains outside board firmware.
Use the [physical procedure](docs/srp.md#physical-discovery-and-udp-evidence)
to confirm independent grants, host route choice and actual peer receipts.
UDP echo on port 5540 does not demonstrate Matter commissioning.

Stopping mDNS alone left the client registered on the original
server throughout a 30-second LAN outage. Automatic mode now offers
`lab srp mdns require` to withdraw local SRP on a detected socket failure.
Worker tests verified that a failed bind or a detected socket loss
withdraws the required service without stopping automatic routes.
The four isolated Backbone TMF builds passed artifact checks. The
endurance images are unchanged. Physical discovery takeover remains open.

[Split registration tests](docs/srp.md#browsing-when-registrations-are-split-across-routers)
ran Nexus seeds 1–100 with each responder. Two Thread publishers
registered different instances of one type on separate SRP servers.
The LAN saw both. With stock OpenThread, a Thread browse through each
router returned only its local instance, although both names resolved
individually. The experimental responder returned both names through
either router. Tests also covered concurrent requests, capacity limits,
withdrawal and interface or mDNS shutdown. The merge adds 500 ms and
accepts up to eight remote names per query. Hardware validation is open.

On December 23, 400 Nexus runs across stock and experimental responders
with TREL enabled and disabled checked both gateways' counters. Each
of 1,600 explicit service resolutions increased the selected server's
success count by one. Only local resolutions increased its SRP count.
The other gateway's counters stayed unchanged.

The [five-phase replay](docs/srp.md#replay-all-five-discovery-phases)
checked synthetic registration, 48 queries and two synthetic Ethernet
captures against the retained `75ac890` fleet. It checks socket reopening,
the responding gateway, lease metadata and a fresh post-expiry answer.
Physical registration, browser behavior and withdrawal remain open.

Ten consecutive [macOS local-only trials](docs/discovery-trial.md#macos-local-only-check)
on December 22 passed registration, conflict detection, rename and
withdrawal. A simulated OpenThread client browsed and explicitly
resolved both names through the proxy using records from the Mac's
DNS-SD daemon. The Mac renamed the service during simulated link loss.
Fresh discovery after reconnection returned only the new name, port
and TXT value. The final browse was empty after service and host
removal. This leaves actual Ethernet and radio delivery unverified.

Follow the [physical discovery trial](docs/discovery-trial.md) for
registration, advertisement and withdrawal on an isolated Ethernet link. For the reverse test, publish a uniquely named UDP service on the
LAN with an IPv6 address reachable from Thread. Use a Thread client to
browse the service type under `default.service.arpa.` against the router's
Thread address. Resolve the instance and compare its port, TXT data and
AAAA records with the LAN publisher. Record the returned TTLs. Rename
and then remove the service. After cache expiry, confirm that fresh
queries no longer return stale records. Repeat with `lab srp mdns off`
and verify no LAN browsing occurs. This checks discovery only. Application
transit is separately restricted. Upstream DNS resolution and MeshCoP
advertisements for commissioning remain open.

On December 23, the four candidate builds at `fa434e4` passed artifact
checks, 48 simulated split-discovery queries and 48 simulated handoffs
with four restorations. The [mDNS recovery tests](docs/srp.md) also
cover link-local replacement during socket setup and missed conflict
probes. The physical endurance run still uses `5c76c9d`. The new builds
have no physical discovery result yet.

The [full reverse discovery replay](docs/discovery-trial.md#full-reverse-discovery-replay)
now checks the LAN update, rename, goodbyes and post-expiry proxy query
alongside the Thread transcript and two socket observations. Synthetic
trials rejected a missing withdrawal, stale desk records, a second
publisher, refresh at expiry and a closed proxy. A physical replay and
the separate disabled-proxy and silent-expiry controls remain open.

On December 23 the stock and split responders each passed 20 runs of
the [native reverse lifecycle](tests/native_lifecycle.hpp). The simulated
Thread client browsed and resolved both versions of desk and the renamed
lamp, then received an empty answer after removal and expiry. The LAN
checker accepted the OpenThread packets in synthetic Ethernet frames.
Removing the final proxy queries or truncating the capture before the
callback failed replay on both variants. These runs used two host
processes and no physical radios.

The [disabled and silent-loss trial](docs/discovery-trial.md#disabled-browse-and-silent-publisher-loss)
passed 20 additional runs per responder in simulation. While desk was
advertised, a disabled proxy sent no LAN queries and the Thread client
received `NotFound`. After activation the client resolved desk, its TXT
update and the renamed lamp. Isolating the publisher for 245 simulated
seconds without a goodbye led to fresh proxy queries and a successful
empty browse. Physical link isolation, the original CLI transcript and
the router's socket counters still need bench verification.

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
role loss. A [snapshot simulation](docs/multicast.md#offline-snapshot-handoff-toward-the-ethernet-tracker)
checks serialized handoff, transit delay, replay and loss of updates.
The December 22 host simulation delivers OpenThread snapshots through
the single-slot mailbox to the same tracker that consumes Ethernet MLDv2
reports. It verifies demotion overtaking a queued table, replay rejection,
renewal during transit, independent lease expiry and recovery after
capacity loss. Scoped UDP decisions in both directions reject stale,
duplicate and link-local traffic.

The [passive BBR profile](docs/multicast.md#passive-thread-observation)
connects the upstream listener iterator to the Ethernet tracker in
firmware. The S3, Waveshare S3 and C3 images passed artifact checks.
Across those builds the linked `.dram0.bss` section grew by 14,864
bytes relative to the retained mDNS images. Check actual heap and
stack headroom on hardware before enabling other services.
The separate CH390 MP10 image also passed verification. P4 remains
on its own USB factory profile. No observer image was flashed during
the four-board endurance run.

A concurrent test posted 8,192 frames under ThreadSanitizer. It
checked every delivered frame and session tag and accounted for
superseded frames. Host tests covered
callback backlog, OT lock contention, a rejected post with an older
table pending, role loss, silent expiry and same-tick monitor restart.
The image leaves the BBR role disabled and forwards no multicast.

The separate [Backbone TMF profile](docs/multicast.md#isolated-backbone-tmf-transport)
prepares an Ethernet UDP socket and joins the local backbone group before
requesting the role. Host tests exercised binding, group exhaustion,
bounded queues, withdrawal and restart against lwIP. A simulated Ethernet
filter rejection left software membership intact, so the acceptance
procedure requires a second receiver and packet captures. The integrated
host simulation exercised a synthetic CoAP POST through OpenThread and
lwIP, including callback delivery after restart. The opt-in factory
images passed artifact checks for S3, Waveshare S3, C3 and MP10.
They occupied 51%, 51%, 56% and 52% of the 2 MiB application slot,
respectively. P4 remains on its separate USB profile. No experimental
image was flashed during the soak.

The [single-group forwarding experiment](docs/multicast.md#single-group-forwarding-on-the-isolated-bench)
adds one manual UDP grant to that image. Ten consecutive host runs
brought a simulated OpenThread leader to primary state, inserted a
listener in its table, forwarded a split packet into the MPL queue,
checked Ethernet output for synthetic Thread input and discarded a
queued datagram after shutdown. A separate test verified the 48-byte
MPL tunnel for 64 and 1280 byte inner packets. The updated S3,
Waveshare S3, C3 and MP10 images passed artifact checks, using 52%,
52%, 57% and 52% of their respective slots. No board was flashed.

A [multi-node Nexus test](docs/multicast.md#peer-registration-and-handoff-in-nexus)
exercised peer registration, renewal, deferred expiry and delivery to
an always-on router and a sleepy child. All 100 regression seeds and
100 additional seeds (101–200) passed. After
explicit role withdrawal, proxy registration was observed on the
alternate within 1.1–6.0 simulated seconds. Registration and a Backbone
MLR notification on return took 1.0–5.1 seconds. These are simulated
control-plane measurements. The experiment used one firmware adapter,
one Nexus alternate and explicit re-arming. The child reassembled a
1,280-byte IPv6 packet. Physical failover and Matter tests remain open.

All 200 seeds also passed the [automatic multicast extension](docs/multicast.md#multicast-with-automatic-routing).
After the original router returned, an explicit grant for one wired
source delivered a command to the sleepy child. Replacing the OMR and
restoring it before the queue drained cancelled the next command. A
fresh registration and grant allowed delivery again. Nexus directly
installed the simulated prefixes. Separate worker tests covered route
qualification, OMR withdrawal, partition promotion and restart rules.
Automatic group forwarding is currently Ethernet to Thread only.
The S3, Waveshare S3, MP10 and P4 USB candidates passed build and
artifact checks with this mode. The four live soak images are unchanged.

After recovery, the [six-packet trial](docs/multicast.md#six-packet-receiver-trial)
passed Nexus seeds 1–200. The simulated primary sent two UDP packets
and rejected three same-group controls. A link-local packet bypassed
the forwarding hook. The always-on parent and sleepy child each
received both permitted payloads once, with hop limits 7 and 6
respectively. The unsubscribed former primary received none. Offline
tests used synthetic Ethernet captures and receiver logs. Physical
delivery, link-local isolation and Matter control still need verification.

A subsequent [one-shot standby trial](docs/multicast.md#one-shot-standby)
reserved one wired sender on the secondary before the alternate withdrew.
All 200 Nexus seeds passed without another grant command at takeover.
The replacement joined Ethernet in 1.1–6.0 simulated seconds. The sleepy
child received the first authorized datagram in 1.3–10.1 seconds from
withdrawal (median 5.6 seconds). Sampling was at 100 ms intervals.
A packet queued 100 ms before reservation expiry was discarded at the
five-minute boundary while the primary and listener were still live.
The four candidate builds passed artifact checks. These were simulated
UDP payloads and a controlled withdrawal. Physical power loss and
Matter group delivery remain unverified.

[Abrupt simulated power loss](docs/multicast.md#abrupt-loss-of-the-alternate)
gave a different result. Across Nexus seeds 1–200 the replacement became
primary 263.4–334.3 seconds after the cut. Only **118/200** trials joined
before standby expired. Those children received the datagram after
269.1–301.9 seconds, including the wait for a sleepy poll. The other
82 remained closed until a new explicit grant and delivered after
303.3–340.8 seconds. These trials retained the same leader and partition.
The five-minute grant cannot guarantee automatic recovery on power loss.

The [probe comparison](docs/multicast.md#probe-traffic-during-primary-loss)
used the same 200 Nexus seeds per scenario. Times measure simulated
seconds after power loss. Automatic means the original grant was still
valid at the Ethernet join. The child can receive a packet later.

| Traffic to primary | Grant age at cut | Median promotion | Automatic deliveries | Time to automatic delivery |
| --- | ---: | ---: | ---: | ---: |
| No added traffic | 2 s | 289.45 s | 118/200 | 269.1–301.9 s |
| Leader probes after loss | 2 s | 287.35 s | 144/200 | 264.2–301.0 s |
| Both neighbors probe after loss | 2 s | 213.8 s | 200/200 | 188.4–256.6 s |
| Both probe from reservation | 30 s | 211.35 s | 200/200 | 184.3–251.3 s |
| Both probe from reservation | 90 s | 211.7 s | 51/200 | 189.2–213.9 s |

In each of 200 healthy and 200 temporary one-way controls the original
primary retained its role. In all 1,000 power cuts the returning node
rejoined the partition as a router from stored settings in 17.6–138.8
seconds. It remained secondary during the 50-second check. The survivor
delivered a fresh packet once to the sleepy child after an explicit grant
if needed. Recovery still depends on role, topology and time left on
the grant. The probing experiment runs in Nexus only.

On 22 December the [host Matter test](docs/application.md#delayed-matter-reports)
commissioned a virtual light through lwIP. The ordinary service filter
dropped a report after 60 seconds of simulated inactivity. The opt-in
five-minute UDP 5540 window passed it. Moving only the return path
to a second router process blocked the reply. The controller retried
successfully once both paths used that router.
Discovery was synthetic and both routers were manually configured.

With an explicit [automatic Matter pair](docs/application.md#automatic-matter-pair)
on each simulated router, commissioning and delayed reports worked over
different outbound and return paths. Swapping directions caused no drops.
Three subsequent runs each recovered from one injected command loss and
one injected report loss by retrying through the other router. The
harness selected the paths. These results do not measure physical failover.

The automatic pair built and passed artifact verification for the S3,
Waveshare S3 and MP10 with the Backbone TMF profile and for the P4 with
its USB profile. The four boards remained on the original endurance
images. Verify the temporary grant on hardware after the soak.

The [two-device grant](docs/application.md#automatic-matter-pair) now
lets a single controller socket reach two explicitly selected Thread
addresses on each router. In the virtual trial, both lights retained
independent control and subscriptions across a path swap. After a lost
command to one light and a lost report from the other, the controller
and device retried through the respective surviving routers. Both
subscriptions remained active at 299 seconds of simulated policy time.
Separate lwIP tests rejected an unlisted third device and blocked both
peers at 300 seconds.

In a subsequent split-path trial the outbound router received a new
grant at 300 seconds. The command reached the light but its reply
could not pass until the return router received a fresh grant. After
a path swap the earlier grant expired at 600 seconds and blocked an
unsolicited report. Both exchanges recovered through byte-identical
retries after explicit renewal. The policy clock was simulated.

In a separate virtual trial the harness discarded the first router's
queued Toggle while the other light remained controllable. Releasing
two retries together on the surviving path produced one state change.
Both subscriptions survived. A delivery gate simulated a poll. Both
virtual lights were always awake.

An [encrypted Matter group trial](docs/application.md#encrypted-matter-group-commands)
commissioned two virtual lights. Group Toggle reached only enrolled
members across an explicit gateway change. The firmware rejected duplicate
ingress and traffic during revocation. Both subscriptions survived.
The multicast test stops at the Thread transmit queue and uses simulated
listener registrations.

A [Nexus extension](docs/application.md#encrypted-group-delivery-through-nexus)
carried encrypted group commands through MPL to a simulated awake router
and its sleepy child. All six trials delivered to both after the primary
lost power and to the sleepy child alone after the original gateway
returned and the awake member left. Four needed a new multicast grant
before the last command. Separate synthetic packet trials required
renewal in 1/200 at takeover and another 125/200 after restoration.
Physical commissioning, sleepy operation and over-the-air group control
remain open.

In [controller restart trials](docs/application.md#controller-restart-and-port-changes)
a new Matter.js controller loaded the retained fabric, recovered both
subscriptions across swapped routes and received independent unsolicited
reports. Keeping the original UDP socket number required no new grant.
Changing it from 5550 to 5551 required explicit replacement on both
routers. Each router denied the new port before replacement and the old
port afterwards. These were clean restarts with in-memory storage.

The physical procedure now includes an offline check for a shared
controller port. Firmware reports the accepted grant count, remaining
time and number of active peers on each router. Synthetic Ethernet
captures tested the checker, including split and survivor Ethernet paths
identified by MAC address. Physical socket reuse remains unverified.

The [P4 USB Backbone TMF profile](experiments/p4-router/README.md)
built and passed artifact checks on December 22. The factory image
uses 1,303,264 bytes (62% of the 2 MiB slot). The S3, Waveshare S3
and MP10 Backbone TMF builds also passed verification with the dual
Matter grant. All four include the multicast cleanup fixes. Sanitized
lwIP tests confirmed that delayed mDNS shutdown skips a removed
interface and that mDNS and Backbone TMF preserve another user's
replacement join after observing membership loss. These four images
have not been flashed.

The [direct Matter controller](docs/matter-controller.md) passed an
isolated two-light replay on December 22. Each operation ran in a fresh
process. Pairing, independent commands, a state change while the controller
was offline and an unsolicited update used the same disk-backed fabric.
During a simultaneous subscription check the harness dropped the first
datagram from each light after the local changes were initiated. Both
lights retried identical payloads and both state changes arrived without
an SDK subscription interruption.
The tests rejected duplicate pairing, changed bindings and a missing or
mismatched fabric. Both virtual lights were awake. A separate UDP6
loopback check verified the selected source port. Physical commissioning,
discovery and sleepy-device control remain open.

On December 23 the [symmetric handoff test](docs/matter-controller.md#firmware-handoff-replay)
moved both directions from B to A and back in two host firmware
processes. Both virtual lights retried their withheld reports. Each
switched off on A and on again after B returned on the original fabric.
The long-idle peer sent a distinct Check-In in each phase. A separate
status test required SDK acceptance before the first controller send.
The 45 controller unit tests and 21 handoff tests passed. The combined
commissioning and watch replay used synthetic records and captures.
Verify the same sequence on a physical tap with independently identified
devices. The simulator selects the gateway and triggers wake transitions.

On December 23 the [direct controller group trial](docs/matter-controller.md#two-light-group-control)
paired two virtual lights, including one on nested endpoint 2. Fresh
controller processes enrolled the lights, switched both on and then
switched both off. Each command generated one encrypted multicast
datagram and one change per light. A removed member, a changed or
missing enrollment record and a repeated target state all prevented
transmission. The lwIP replay dropped a disabled grant and a duplicate,
then delivered only the accepted payload to the virtual listeners.
The wired adapter passed IPv6 loopback binding and exclusive port
checks. These tests used no physical group transmissions. Real
enrollment, listener registration, delivery to a sleepy child and
nonmember isolation still need independent bench evidence.

The [wired group checker](docs/matter-controller.md#two-light-group-control)
matched both encrypted commands and their unicast exchanges against
synthetic Ethernet captures. It rejected missing or altered packets,
extra multicast, a mismatched VLAN and traffic on a removed gateway.
Synthetic path assignments exercised both possible survivors. Fresh
reads before writes and final verification of both devices detected
changes to membership, key metadata and permissions during enrollment.
The device writes still require an exclusive test fabric.

The direct controller also passed Nexus seeds 1, 3 and 56 with TREL
disabled and enabled. Both simulated listeners received the encrypted
On payload before loss and Off after takeover. Each delivery to the
sleepy peer required a new poll. Simulated takeover took 186.5–296.5 s.
The harness held Off until takeover and rebuilt UDP around the accepted
lwIP payload. The subscription reports used IPC. This tests payload
delivery after recovery and cannot establish a physical interruption
time or delivery of commands issued during the outage.

Separately, 100 synthetic multicast trials per configuration passed.
One radio-only trial required a new grant at takeover. Another 63
radio-only trials and 62 TREL-enabled trials needed a new grant after
the original router reattached. These used fixed test bytes.

In a separate virtual long-idle trial, shutting down the controller
initially left a subscription on the light. It suppressed Check-In on
the next wake. The controller now waits for registration, requests
secure session closure and checks for restored registration on restart.
The virtual light retained one registration and zero active subscriptions
between runs. New controller processes read status, switched it on and
switched it off on the same fabric after simulated wakes. The transport
stayed available throughout. Physical sleep and missed wakes remain open.

The [lost close replay](docs/matter-controller.md#lost-session-close-replay)
dropped one CloseSession after a status read. With the controller
offline the virtual light sent 15 datagrams and abandoned the stale
subscription after 62.365 seconds. In a separate trial an immediate
status request recovered in 63.297 seconds with simulated wake triggers.
Both runs then switched the light on and off on the original fabric.
The controller now allows 150 seconds of subscription polling for a
restored LIT status read. These IPC timings apply to the simulated
15-second idle interval and the pinned SDK.

After adding per-peer IPv6 and UDP endpoint checks, the virtual replay
again recovered on the original fabric. The stale subscription expired
after 62.622 seconds and the immediate status trial recovered in 63.264
seconds. A separate [Thread child check](docs/sleepy-child.md) accepted
synthetic parent changes from S3 to P4 against the retained four-board
builds. Physical trials still require the actual parent tables and
controller traffic for the same light.

The [firmware handoff replay](docs/matter-controller.md#firmware-handoff-replay)
on December 22 passed two-light commissioning through split lwIP
paths. After simulated Ethernet loss on the return router, both
withheld datagrams recurred on the survivor and both state changes
arrived on the original subscriptions. The returning router refused
the stale grant. An explicit replacement restored control of both
lights on the same fabric. A synthetic capture passed all three
path checks. Path selection was scripted and both lights were awake.
An additional run used a virtual long-idle light on the same two
firmware paths. Three fresh controller processes accepted Check-In
messages from the registered light. Forwarded Check-In traffic returned
through B before loss, A during the outage and B after restoration.
Both state changes survived the cut. The light then switched off on
the survivor and back on after restoration without pairing again.
The simulator drove wake events. No physical radio slept during this test.

The timed controller replay requires an outbound packet through A and
a later inbound packet through B for each peer during subscription
setup in the same invocation. It rejects synthetic pre-cut changes,
interrupted subscriptions, mismatched peers and changes without prior
survivor traffic. A physical capture with the matching two-device
watch log is still required.

Next validate the physical Backbone TMF UDP binding, primary election, real MLR
registration, MLD report visibility and task timing on an isolated
bench. Test actual forwarding on both links before enabling Matter
group traffic.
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
profile cannot override an accepted cancellation. Link timeouts and
temporary loss of router eligibility defer activation. In a combined
host test the node became a child at Ethernet startup and detached
during route preparation. The real restore task and manager made three
profile checks, started Ethernet once and applied the profile once.
The simulated partition still had to qualify before transit.
The [boot record](docs/health.md#automatic-startup-after-a-reset)
distinguishes an armed restore from later manual activation. The current
soak started after boot and cannot establish unattended restart.
Both the Backbone TMF and dual-slot builds passed artifact checks on
S3, Waveshare S3, MP10 and P4. All eight binaries contain the new boot
record. The cold-start replay passed synthetic captures matched to the
four local Backbone TMF ELFs. No trial image was flashed.
Repeat startup and cancellation on hardware, including persistent
opt-out and failure to restore the saved profile.
Keep idle startup as the default until physical qualification.

The host worker test advances a simulated clock through 168 hourly fault
cycles. Each cycle fills the receive queue, disconnects Ethernet, detaches
and rejoins Thread, then fails four consecutive lwIP route callbacks.
It checks forwarding on every 500 ms tick and counts stale messages and
recoveries. Hardware endurance, radio stability, scheduling and memory
headroom still require the sustained trials below.

The [offline health analyzer](docs/health.md#offline-endurance-analysis)
checks saved samples for coverage gaps, resets, resource pressure and
counter discontinuities. It reports peak-to-trough declines in free heap
and the largest free block, and counts intervals with complete OpenThread
readings separately from elapsed uptime. It recognizes W5500, MP10 CH390 and P4 USB task lists
and rejects mixed captures. A rising stack low-water mark for a known
task within one boot is flagged for investigation. Optional checks match the firmware digest
at both ends of a capture and require successful IP traffic in both
directions in each interval. Synthetic tests cover both durations with
active and idle counters. For new captures, use `--require-sample-uptime`
to check that each snapshot starts and ends with the same uptime.
Use the [four-board report](docs/health.md#four-board-replay) to check
all captures against the installed images. Physical soak and endurance
evidence remains open.

The December 22 mixed-traffic preflight spanned 63 seconds on the
four installed hosts. P4 counted all eight wired requests, MP10
counted all eight replies, and the two gateways exchanged four more
echo replies over Thread. All four showed bidirectional IP progress
in both intervals. The [workload replay](docs/health.md#mixed-traffic-replay)
checks the timeline, raw echoes and counters alongside health. Synthetic
fixtures cover both the 48-hour and seven-day durations.

The physical 48-hour run started at 17:19 PST on December 22. Across
the first 285 minutes all 2,280 wired and 1,140 mesh probes returned. P4
counted all wired requests and MP10 counted all wired replies. No
new denials or health issues appeared. Seven wired replies took at least
a second. Five were final echoes without a timeout notice.

| Zero-based round | Wired peer | Payload bytes | Sequence | RTT (ms) | Timeout notice |
| ---: | --- | ---: | ---: | ---: | --- |
| 153 | Reference S3 | 8 | 0 | 1,024.124 | Yes |
| 157 | Reference S3 | 8 | 1 | 1,034.992 | No |
| 215 | Waveshare S3 | 1,232 | 0 | 1,092.228 | Yes |
| 277 | Waveshare S3 | 1,232 | 1 | 1,350.819 | No |
| 285 | Waveshare S3 | 1,232 | 1 | 1,326.239 | No |
| 291 | Waveshare S3 | 1,232 | 1 | 1,384.996 | No |
| 305 | Waveshare S3 | 1,232 | 1 | 1,321.014 | No |

Each affected five-minute interval had 40 requests on P4 and 40 replies
on MP10. The later mesh probes in those rounds took 33–46 ms. Separately,
one P4-to-MP10 mesh probe took 1,010 ms in round 338. The 99th percentile
in that direction was 45 ms across 570 rounds. The logs
show no routing change and do not locate the delay. This partial report
cannot qualify the full run. The installed images predate the new
[MAC and Spinel diagnostics](docs/health.md#spinel-faults-and-restoration).
There are zero intervals with those readings on each board.

The newer host tests detect a Spinel timeout, unexpected reset,
restoration attempt or parse error between samples. A synthetic
restoration between the 48-hour and seven-day stages also failed the
combined check. The UART failure test exercised the pinned driver
with a silent simulated RCP. After two reset waits the handler closed
forwarding. A factory image or verified OTA image restarted after
a 30-second delay. An unconfirmed trial left the decision to the
rollback deadline. On P4, a simulated halted USB host during initial
CDC setup started the supervisor grace period. A missing radio alone
continued waiting. These cases need physical fault injection.

Separately, replaying the original physical reset captures with
`tools/peer_retries.py --require-mac` passed in both directions between
Waveshare S3 and MP10. Each window had six ACK requests, two ACKs,
four direct retry expiries and four matching ICMPv6 `NoAck` events.
The host retry count stayed flat in both trials. These observations
cover the reset trials only.

The [opt-in OTA trial](docs/ota-rollback.md) now checks local startup
before confirmation. Pending images with a fallback must also
complete a live Spinel query. Host tests cover lock loss, missing radio
instance, query failure, expiry during the query and loss of the fallback.
A simulated 30-second delay in arming the absolute timer left 90 seconds.
A 125-second delay triggered rejection. A simulated deadline firing before timer startup
returns while flash checks are unavailable causes exactly one restart.
Subsequent confirmation and rejection attempts leave the image pending.
Host tests also inject a deadline callback during timer stop, timer
setup failures and loss of the fallback during an OTA metadata write. Simulated restore and routing startup also exercise loss of the
OpenThread lock or instance before and after Ethernet startup. The offline
analyzer splits watchdog resets into separate runs even if uptime increases.
The checkpoint distinguishes intentional idle boots from failures to
validate or start a saved profile. The verifier also checks the boot,
interrupt and idle-task watchdog settings. Physical watchdog resets
and rollback to a known-good slot remain open.

The [boot selection replay](docs/ota-rollback.md#boot-selection-replay)
ran 16 cases in each slot direction with both metadata sector orders,
pinned SDK functions and simulated flash. A failed erase could leave the selected candidate
marked NEW and eligible for repeated boots without a trial deadline.
The firmware now rejects that candidate with a verified fallback.
All 64 cases preserved the baseline metadata sector. Failed writes
after erase can still require an external reset.

On 25 December, [interrupted metadata writes](docs/ota-rollback.md#interrupted-metadata-writes)
ran through 1,240 simulated cases on each of three profiles. All 3,660
incomplete records returned to the baseline across two selections.
Another 60 writes produced complete records after 31 bytes because the
final byte matched erased flash. Physical power interruption and
restart remain open.

On December 22 the [offline OTA checks](docs/ota-rollback.md#offline-app-only-preflight)
verified three clean-checkout incremental builds at `7c9dea7`. ELF prefixes
were `9b9ba815203325c4` for MP10, `f18d5cf192b5453b` for P4 and
`09003b7d9900c2fa` for P4 with USB recovery. The partition tables
matched. The P4 bootloader hashes differed between profiles. Each
application passed inactive-slot selection using a synthetic baseline
and slot record. A second P4 USB recovery build at `607719f` (ELF
prefix `feeea8beff3a6283`) passed with the first recovery build's
actual qualification report as baseline. Synthetic confirmed-slot
records selected the opposite slot in both directions. The four
physical boards remained on factory layouts.

The [P4 dual-slot profile](experiments/p4-router/README.md#dual-slot-trial)
passed offline verification on December 22. The pre-v3 IP101/USB
image used 1,164,832 bytes of a 2 MiB slot. The 22,832-byte bootloader
fit between `0x2000` and `0x8000`. Inspection of the linked trial code
confirmed USB link checks before and after the live Spinel query.
Simulated trials rejected a missing or faulted CDC link and a disconnect
during a successful query. The profile excludes the separate USB
recovery supervisor. No physical migration or rollback took place.

The [combined P4 recovery trial](experiments/p4-router/README.md#dual-slot-usb-recovery)
passed offline build verification on December 22. ELF prefix
`ceba275190f5a4be` identifies the 1,168,752-byte application in a
2 MiB slot. The bootloader used 22,832 bytes. Inspection of the linked
supervisor showed the restart permission check before the first health
sample. Only a selected slot read back as VALID enables USB watchdog
restarts. A recovery during the checkpoint's radio transaction leaves
the trial ineligible for confirmation even if the link recovers.
The combined replay passed 68 slot selection cases, including four
reopens during successful queries. All four selected the prior image.
A simulated busy lock after a long startup wait received a fresh
900-second grace interval. Neither a board migration nor a physical
rollback was performed.

A subsequent host regression reproduced a P4 fault during timer stop
after a successful USB radio query. The plain OTA profile could still
confirm the candidate. Both P4 profiles now check transport health
after the slot read and timer stop. The [SDK selection replay](docs/ota-rollback.md)
passed 204 cases including eight late USB disconnects. Each disconnect
invalidated the trial image and selected the earlier valid slot.
Rebuilt P4 OTA images passed artifact checks at 1,165,344 bytes
without the supervisor and 1,169,136 bytes with it. Neither was flashed.

On December 23, [interrupted Spinel queries](docs/health.md#interruption-during-an-outstanding-query)
returned success after a simulated timeout or an unexpected reset.
Candidate firmware at `dd3fcec` checks four cached counters around the
live read. The SDK replay covered 252 slot selections. In all 12 cases
with an injected restoration during a successful read, the candidate
was invalidated and the prior slot was selected twice. The metadata
checker replayed 60 cases, including these 12. The P4 USB owner also
rechecks the disconnect latch before declaring a reset notification
timeout. In the host test another reopen retained the original watchdog
deadline and required a fresh notification and power read.

Incremental OTA builds passed for S3, Waveshare, MP10, C3 and P4,
including the second P4 profile with USB recovery. The separate P4
factory recovery build also passed. These checks used simulated faults
and local images. Physical rollback, radio interruption and recovery of
bidirectional traffic remain open.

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

The [Backbone TMF preflight](README.md#four-board-backbone-tmf-preflight)
passed offline for all four host builds on December 22. The S3, Waveshare
S3 and MP10 used 52% of the factory application slot and P4 used 61%.
The attachment check used synthetic status records with the four real
ELF hashes. These images have not been installed on the endurance bench.

The [qualification runner](tools/qualify.py) records SDK revisions and
hashes for factory, dual-slot, SRP and mDNS images. The profile field
distinguishes the three builds that share a factory layout. Recheck the
retained UART matrix with `python3 tools/qualify.py --check-artifacts <directory>`
before selecting images. Record radio versions separately on hardware.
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
coverage only. The P4-only `lab usb` command distinguishes CDC reopen
counts from Spinel restoration requests. An [offline fixture](tests/p4_recovery.sh)
exercises explicit recovery and retry exhaustion with simulated USB.
The [P4 dispatch test](experiments/p4-router/README.md#offline-radio-recovery)
on 22 December linked the SDK adapter and OpenThread driver to fake CDC.
With explicit recovery registration, a fresh reset notification allowed
startup. Without it a reopened endpoint failed startup even with a valid
reset frame queued before disconnect. Supervision tests covered blocked
and missing samples and the 15-minute deadline. The [opt-in recovery candidate](experiments/p4-router/README.md#opt-in-usb-recovery-candidate)
now registers the hooks, sends an explicit reset after reconnect, blocks
transit while the transport is unavailable and supervises a parked owner.
Host tests cover a failed reset write, stale data, missed lock samples and
the restart deadline. The P4 recovery image passed link and layout
checks with ELF prefix `519b19e3385b9a7d` and 54% slot usage.

The next candidate (`dfa1f8082dabd03d`, 54% slot usage) handles a USB
fault that never produces a Spinel timeout. The OpenThread loop now
initiates reconnect in this case. The firmware requires a fresh HDLC
reset notice and a live transmit-power read on the same recovery attempt
before admitting transit again. Host tests rejected stale notices,
failed queries and a second loss during the read. A separate
[Spinel simulation](tests/spinel_live.cpp) restored channel 20, raw
receive and clock synchronization with one native restoration and zero
timeouts. The disabled-radio case stayed disabled. The stock, mDNS and
Backbone TMF images passed the check for absence of recovery hooks.
The four-board soak still uses the original P4 firmware. Physical USB
recovery and automatic reattachment remain open.
The P4 passed directed peer-initiated echo. Verify link and USB
recovery before qualifying the pairing.
The [MP10 bench](docs/mp10.md) now covers the TI CC2674P10 and CH390
with a separate S3/H2 destination. Repeat with both gateways on one
candidate revision, then test cold startup and physical link loss.
Evaluate the native-radio ESP32-S31 independently. Keep NAT64, Wi-Fi backbone support and
a management UI separate from the initial Ethernet milestones.


## Evidence for every milestone

- Run [host tests](tools/test.sh) and [firmware verification](tools/verify.py)
  for each candidate. Record the ESP-IDF, OpenThread, lwIP, Ethernet driver
  and RCP versions with the exact application digest.
- Distinguish simulated tests from physical tests. Retest the packet path
  after changing SDK, hardware or transport.
- Use spare hardware and attended USB flashing. Keep datasets, keys,
  packet captures, device backups and raw console logs out of public reports.
