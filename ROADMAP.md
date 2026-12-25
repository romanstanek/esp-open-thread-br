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

Previous candidate `a261523` passed the full host suite, all four Backbone
TMF builds and all 12 synthetic replay programs after cleanup. The
checkout `build-clean-fleet-0127d61` retains its original directory
name. Its clean qualification report identifies commit
`a261523af50b0ef27b3f0b6f9d873b4495a63552`. The report SHA-256 is
`877f48af3e11ed36a83e5793e0060f9e998d92b7fd996c3add9db846c0c4e3dc`.

| Board | ELF SHA-256 prefix |
| --- | --- |
| Reference S3 | `0955438ec4055366` |
| Waveshare | `f214319d7dba6fd5` |
| SONOFF MP10 | `b5ded0a4a820df27` |
| P4 | `afe49ca6083fb364` |

Qualification removed 8,676 compiler intermediates (4,453.3 MiB)
and left 837 MiB. The P4 binary and ELF both carry the USB timing
command. The offline factory comparison matched the retained baseline
records and partition tables on all four boards. Generated bootloaders
differed only in timestamps and trailers. The historical backups do
not match the installed apps. No current slot readback, flash or
physical rollback was performed.

Previous candidate `043dab1` passed the host suite, all four Backbone
TMF builds, post-cleanup replays and an independent artifact recheck.
The report SHA-256 in `build-clean-fleet-043dab1` is
`a25805dcddf0eb2d5157e4681fa25a1c47e03cb3275bdd7f388dc4f732002ddc`.
The ELF SHA-256 prefixes are `4ca3d8ce67f38047` (S3), `ca476fcda0e0024b`
(Waveshare), `1fdddf5ac9a1fdd5` (MP10) and `ee3f20a6615e0455` (P4).
Cleanup removed 8,676 compiler files totaling 4,453.3 MiB and left a
943 MiB checkout. The offline factory comparison matched the saved
installation records and partition tables. Generated bootloaders
differed only in timestamps and trailers. The historical backups
predate the installed applications. Current full-slot readbacks and
on-device bootloader verification remain open. No board was flashed.

An offline recovery rehearsal used the four baseline binaries and
candidate `043dab1` with simulated devices and identity logs. All four
2 MiB slot backups passed review. Both the receipt and transition
checks rejected a Waveshare slot substituted for MP10 with a recomputed
checksum. Separate tests rejected swapped identity logs and inconsistent
application partition settings. Physical rollback remains untested.

The candidate replays included 48 handoffs, 48 cable trials, 24
leader power cuts and returns, 48 discovery queries, synthetic Matter
control across 12 ordered pairs and 577 health polls per board.
Additional working-branch checks against that same report rejected a
contradictory survivor trace and preserved unresolved cable timing.
A stale capture blocked registration removal. A lost prompt or missing
acknowledgement stopped after one removal attempt and both gateways
closed. Simulated handoffs across the wrapping timer retained new
fragment events on all four boards and queue events on MP10 and P4.
Resets between stages failed replay. These are offline checks only.

Earlier candidate `b42886d` passed the host suite, all four Backbone
TMF builds, synthetic fleet replays and a separate artifact recheck.
The report SHA-256 in `build-clean-fleet-b42886d` is
`085ccddea5a674ccb67086e94463e6c85f222aff9e5b3885db40bf03c463c880`.
The ELF SHA-256 prefixes are `50525c9682ea186d` (S3), `7f932266b17028e0`
(Waveshare), `c41c35839d440e59` (MP10) and `be6310d9e5a36a0f` (P4).
Cleanup removed 8,672 compiler intermediates totaling 4,453.1 MiB and
left a 936 MiB checkout. The updated queue analyzer passed a separate
synthetic 48-hour replay pinned to this report. The retained fleet
also passed a repeat artifact check and the simulated 48-query split
discovery rehearsal with preflight evidence for all four images.
No image was flashed.

Earlier candidate `344a4d6` passed the host suite, all four Backbone
TMF builds, synthetic replays and a separate artifact recheck. The
report SHA-256 is
`5b7711dfc9fc55c60cb6b04debf3b2dcd102881b6f9b230584f09abf3ea2fc37`.
The ELF SHA-256 prefixes are `bd82f22fb9194ef0` (S3), `4ff1b8f3c6e47671`
(Waveshare), `b3a7c46975eaeb68` (MP10) and `c9e58fe4a86cd5d9` (P4).
Cleanup removed 8,663 compiler intermediates totaling 4,451 MiB and
left a 933 MiB checkout. None of these images was flashed.

Subsequent offline checks pinned the same report for
[service updates during leader loss](docs/srp.md#service-edit-during-a-guarded-leader-cut)
in both MP10/P4 directions, 48 discovery queries and a synthetic
48-hour endurance trace. All four profiles rejected missing reply
outcomes. Simultaneous opposite-direction timeouts with the same
sequence number distinguished a local IPv6 submission failure on P4
from a queued reply on MP10. These observations came from fixtures.
The installed images cannot attribute the physical mesh timeout.

In [200 paired Nexus simulations](docs/srp.md#standby-grant-age-at-rediscovery),
discovery recovered 168.0–222.8 seconds after the cut. The standby had
150 seconds of UDP permission left. Every first request failed at ingress
with the original grant. Refreshing it before the cut delivered 200/200
round trips without changing discovery timing. This result is specific
to the simulated UDP policy and does not explain the physical mesh timeout.

[Replaying 28 physical handoffs](FAILOVER-PLAN.md#historical-timeout-replay)
confirmed that all nine immediate-withdrawal timeout warnings remained
unanswered. Staged trials delivered 532/532 replies. The host logs lack
per-packet return paths. In a separate [synthetic Ethernet replay](FAILOVER-PLAN.md#timely-replies-after-the-stop-acknowledgement),
all 48 trials finished on the survivor, but only 24 delivered every
eligible probe through it after stop. Candidate hardware verification
remains open.

In [fixed-time simulated relay cuts](FAILOVER-PLAN.md#fixed-time-relay-cuts-during-planned-handoff),
leaving both routes at medium lost 528 of 1,000 probes after waiting
22 seconds and 541 after 25 seconds. Lowering the departing route first
lost none at either delay. The test restored radio contact before the
fifth probe. Physical handoff still requires route and traffic evidence.

With [continuous simulated traffic](FAILOVER-PLAN.md#continuous-relay-traffic-through-rollback),
demotion at second 8 and isolation at second 22 or 24 delivered all
3,600 primary probes per timing. In 56 of 100 trials per timing, the
first reply after demotion passed through the old gateway on its way
to the survivor. After both preferences returned to medium, the
survivor still received the separate probe at second 71 in every
demoted trial.

In a [second simulated handoff](FAILOVER-PLAN.md#reverse-handoff-after-preference-rollback)
with the same running managers, lowering the survivor's preference
returned traffic to the original gateway. Both cut timings delivered
all 3,600 primary probes. Keeping preferences equal lost 529 at each
timing. Physical recovery on the candidate remains open.

[Paired packet sizes](FAILOVER-PLAN.md#fragmented-replies-during-reverse-handoff)
show why both sizes matter. With equal preferences, 1,232-byte payloads
lost 153 and 156 probes in the two simulated reverse cuts, versus 529
each at 8 bytes. Relay retry expiries increased in aggregate. Demotion
delivered all primary probes at both sizes and both timings.

Extending the [simulated reverse cut](FAILOVER-PLAN.md#recovery-before-radio-restoration)
to twelve seconds exposed twelve more small-probe losses with equal
preferences. The returning gateway had received those replies in the
four-second controls. Demoting it before isolation delivered all 4,800
in-cut probes per build through the survivor. Physical acceptance still
needs evidence of the reply path while the departing gateway is offline.

In [simulated leader loss](FAILOVER-PLAN.md#survivor-network-id-timeout),
a 30-second timeout reduced median first reply from 129.773 to 47.001
seconds with the update acknowledged. When the original leader returned
after 45 seconds, five of 100 runs hit a Network Data notification
limit while B repeatedly added and removed its prefix. All 100 merged
when A selected B's prefix on return. Keep the 120-second default.

In [simulated forwarding after reunion](FAILOVER-PLAN.md#forwarding-during-a-merge-and-publisher-withdrawal),
requesting router status before withdrawal reduced missed probes from
64 to 40 across 17,500 requests with board timers. A separate [role eligibility test](FAILOVER-PLAN.md#pausing-a-returning-gateway-in-the-child-role)
avoided notification bursts with automatic prefix selection, but
five of 100 runs deprecated the peer's original address.

In [simulated return under traffic](FAILOVER-PLAN.md#qualifying-the-returning-router-under-traffic),
waiting for the returning gateway to qualify reduced losses from
1,358 to 23 of 16,500 probes with board timers. Each remaining miss
coincided with a cached child locator after the peer became a router.
Using the survivor for one probe shifted each miss to the next send.
The survivor still carried most replies. Physical withdrawal remains open.

In a [matched host retry simulation](FAILOVER-PLAN.md#retrying-a-missed-probe-after-the-peer-becomes-a-router),
a fresh echo after 250 ms recovered 23/23 misses through the survivor
and 10/23 through the returning router with board timers. Waiting 750 ms
recovered all 23 through the returning router. Every successful retry
still used the survivor for the reply. Original losses remain counted.

In [simulated survivor withdrawal](FAILOVER-PLAN.md#withdrawing-the-survivor-after-a-confirmed-return),
the restored gateway carried all 9,000 probes per timer profile while
the survivor was out of radio range for 45 seconds. In separate runs
after route withdrawal, a fresh echo through the restored gateway at
900 ms recovered 49/49 board-timer and 46/46 default-timer misses.
Physical withdrawal and prolonged leader loss remain open on hardware.

The [fragmented withdrawal comparison](FAILOVER-PLAN.md#fragmented-probes-after-survivor-withdrawal)
showed that the 900 ms retry result depends on packet size. Across both
Nexus timer profiles it met the one-second deadline for 95/95 small
misses and 24/88 full-size misses. Another 45 full-size retries arrived
late. Keep both packet sizes in physical trials and track fresh probe
IDs separately from their retries.

In [earlier retry tests](FAILOVER-PLAN.md#earlier-retries-and-duplicate-delivery)
on the same 200 seeds, a 500 ms retry recovered 59/89 full-size misses
within a second without duplicate peer deliveries. At 250 ms, both
requests reached the peer 234 times. In 100 additional seeds per timer
profile, 500 ms again worked best for full-size probes and 900 ms
for small probes. These are simulated host echo timings. Physical
verification remains open.

[Alternating packet sizes](FAILOVER-PLAN.md#alternating-packet-sizes-during-withdrawal)
in 4,800 Nexus runs left 57 missed deadlines with a size-dependent
host retry, compared with 99 at a fixed 500 ms and 113 at 900 ms.
Each policy covered 177,991 post-withdrawal requests. All remaining
misses with the size-dependent timer were full-size packets. Bench
verification of mixed traffic is still open.

[First-hop tracing](FAILOVER-PLAN.md#first-hop-evidence-during-peer-promotion)
reproduced all 1,200 adaptive simulations without changing the original
logs' observations. Of 57 unanswered retries, 29 reported no route
and 28 received first-hop acknowledgments toward the peer's former
child locator. None reached the peer. In 13 of those trials the peer
had received the original request, leaving its return path unresolved.

In [matched next-hop waits](FAILOVER-PLAN.md#waiting-for-a-next-hop-during-peer-promotion),
checking for a route every 25 ms reduced missed deadlines from 57 to
40. Waiting a fixed 750 ms increased them to 109. The conditional
wait required simulator knowledge of the peer's current locator and
left all 28 former-child misses unresolved. Firmware timing is unchanged.

A [local routing snapshot before the handoff probe](FAILOVER-PLAN.md#waiting-for-a-locally-visible-route-after-withdrawal)
reduced missed deadlines from 80 to 59 across 1,800 Nexus trials.
It matched each peer-aware deadline outcome using A's reachable router
IDs and destination cache. Sampling at withdrawal lost one previously
timely reply when the peer promoted during the probe. In the final
200 trials the earlier snapshot neither gained nor lost a deadline.
The harness still supplies the host timeout and handoff timing.

In [800 four-node simulations](FAILOVER-PLAN.md#an-unrelated-fourth-thread-router-during-withdrawal),
an unrelated router released 22 witness retries while the peer lacked
a next hop. Sampling one second before each full-size original reduced
misses from 37 at the fixed 500 ms retry to 22 with no new misses.
This remains a simulated two-gateway result.

[Selective cache removal](FAILOVER-PLAN.md#selective-child-locator-refresh-at-retry)
in Nexus changed all 28 former-child failures to `NoRoute` and recovered
no deadlines at 500 ms. With a 250 ms timeout, 386 of 416 removals
discarded a valid child locator while the original reply was still
on time. This rules out using a timeout alone to trigger eviction.

During a [second simulated leader loss](FAILOVER-PLAN.md#a-second-leader-loss-after-withdrawal),
the election hold reduced misses during 150 seconds of isolation from
1,465 to 17 across 100 board-timer runs. Reunion produced another
1,853 misses. A simulated fresh attachment of the returning leader
avoided those reunion losses. It requires advance knowledge of the
return time and has no physical validation.

A [local receive-counter experiment](FAILOVER-PLAN.md#detecting-reunion-from-local-receive-activity)
also avoided all reunion misses after 150 seconds of simulated isolation.
After 119 seconds the same rule increased losses in four runs across
the two timer profiles. A longer quiet period avoided those interventions
but missed other recoveries. No automatic interface cycle is enabled.

Requiring a [fresh leader advertisement from the other gateway](FAILOVER-PLAN.md#recognizing-the-other-gateway-at-reunion)
avoided premature cycles in 800 simulated comparisons. Post-return
misses fell from 30,445 to 24,697 against passive controls.
[Accepting other routers' advertisements](FAILOVER-PLAN.md#hearing-another-router-during-reunion)
reduced misses to 23,912, with 23,497 probes denied before forwarding
was ready. This remains a simulation-only experiment.

[Sampling after prefix selection](FAILOVER-PLAN.md#sampling-favored-prefixes-after-a-second-loss)
recovered a net 169 replies across 800 simulated comparisons with B
passive. All four Backbone TMF profiles now build with a worker wake
while the first advertisement is held. In [gated restart simulations](FAILOVER-PLAN.md#rechecking-a-held-advertisement-after-installation)
the wake advanced installation in 98 of 100 seeds per validation delay.
The candidate now asks OpenThread to reevaluate after installation.
This advanced all 300 simulated first advertisements. [Fault trials](FAILOVER-PLAN.md#faults-during-installation-triggered-evaluation)
covered shutdown, prefix replacement and send failures. Physical
timing remains open.

In [paired simulated withdrawals](FAILOVER-PLAN.md#retiring-the-survivor-after-the-first-returning-advertisement),
waiting at equal preference lost 287 of 128,000 probes. Lowering the
survivor's preference before the same stops delivered all 128,000.
With [only the Thread route lowered](FAILOVER-PLAN.md#separating-the-two-preference-changes),
all 32,000 control probes returned. Lowering only the Ethernet RIO lost
138. The wired path into the returning gateway was fixed. Physical
two-peer overlap and host route selection still need verification.

In [those five simulated replacements](FAILOVER-PLAN.md#traffic-across-automatic-omr-replacement),
the old address still answered on Thread while Ethernet rejected it.
Waiting for a learned return route raised new-address replies from
143/150 to 150/150 with 500 ms sampling. Only [146 arrived within
one second](FAILOVER-PLAN.md#deadline-costs-during-automatic-prefix-replacement).
Delaying action for five seconds reduced timely delivery to 125/150
with a five-second queue deadline. The default 120-second timeout
retained the original prefix in both longer outage tests. Physical
renumbering and expiry remain open.

On 24 December, [deferring the first advertisement](FAILOVER-PLAN.md#first-advertisement-after-route-installation)
until forwarding was ready delivered 300/300 simulated first probes
against 1/300 in paired controls. The advertisement followed installation
by up to 3.873 seconds. Physical startup timing remains open.

In a separate [send failure experiment](FAILOVER-PLAN.md#failure-to-enqueue-the-first-advertisement),
the platform refused the first advertisement and the returning gateway
lost its routes for 25 seconds. Rechecking readiness before retry
raised simulated delivery from 0/100 to 100/100.

When the queue accepted the first advertisement but [Ethernet output
was suppressed](FAILOVER-PLAN.md#local-output-failure-after-successful-enqueue),
the same 25-second route outage exposed a second early advertisement.
Requiring local output confirmation improved simulated delivery from
0/100 to 100/100. The test used a modeled drop and a fixed host route.

In [800 simulated discovery trials](docs/srp.md#shortening-the-cache-lifetime)
on 24 December, reducing DNS TTL from 180 to 60 seconds with the same
180-second SRP lease shortened the time a stale port remained visible
after an immediate edit. On both transports the continuous browser spent
a median 52.1 seconds showing the old listing and about 55 seconds
in total showing no service. The updated listing still took about 108 seconds to appear.
Physical discovery needs independent service and packet observations.

In [400 matched radio-only simulations](docs/srp.md#switching-srp-servers-during-a-service-edit),
an experimental publisher that switched SRP servers after three
timeouts reduced median discovery time for an immediate port and TXT
edit from 108.05 to 12.1 seconds at a 180-second DNS TTL. The old
server could remain advertised for over five minutes. This requires
publisher support and has not been demonstrated on hardware.

Across [400 simulated restarts after an edit](docs/srp.md#returning-after-an-immediate-edit),
the survivor retained the registration and the restored router
reached the updated UDP port. With timeout switching, median router
rejoin time rose from 0.4 seconds when power returned after delivery
to 71.85 seconds after a fixed 150-second outage.

After the fixed outage, [200 paired Nexus trials](docs/srp.md#natural-expiry-after-router-return)
compared explicit withdrawal with stopping SRP renewal while both
gateways remained available. In every silent case both browsers
cleared the updated service in the same sample as server deletion
and stayed empty for another 180 simulated seconds.

In [800 Nexus expiry trials](docs/srp.md#missed-goodbyes-after-natural-expiry),
losing the first two mDNS goodbyes delayed browser clearing by three
seconds. Losing all three left at least one record cached for up to
180 seconds. Hardware captures should distinguish service records
from a remaining host address.

The [occupied survivor simulation](docs/srp.md#move-a-registration-to-an-occupied-survivor)
passed both explicit withdrawal and silent expiry across 100 seeds on
each of two Nexus profiles. The client selected the survivor within
500 ms. Registration took up to 13.5 seconds even though the warm
browser retained the service. The [follow replay](docs/follow-trial.md)
can now require uninterrupted replacement record lifetimes through
the final console response. Physical discovery remains open.

In two [physical host baselines](FAILOVER-PLAN.md#two-peer-host-baseline-before-a-handoff)
the two S3 peers returned all 96 probes. With overlapping full-size
traffic, the median increase over matched sequential probes was
150 ms in the first run and 121 ms with staggered launches. Mac route
checks selected MP10 throughout. A handoff and verification of the
P4 path still require separate evidence.

[Matched recovery tests](FAILOVER-PLAN.md#paired-full-size-probes-through-recovery)
found that both simulated peers kept replying via the survivor after
equal preferences returned, even when the original gateway never
stopped. All 64,800 simulated probes passed. Direct Ethernet controls
on MP10 and P4 returned all 48 physical probes. The Mac could not
select P4 for a scoped Thread probe, so its transit remains unverified
in this run.

The [23–25 December physical soak](docs/health.md#physical-soak-closure-on-25-december)
finished with 577 polls and all 5,760 rounds. It failed qualification.
The baseline boards delivered 23,039 of 23,040 wired replies and
11,519 of 11,520 mesh replies. The P4 recorded 172,799 seconds of
uptime, one second short of the required span. No retry or seven-day
stage started. The [interrupted second observer](docs/health.md#compare-overlapping-route-observers)
matched all 40 route notifications in its overlap with the first. It
covered only the last 20 rounds and neither loss.
[Wired round 5259](docs/health.md#first-wired-ping-loss) lost the
first full-size Waveshare reply. In the same five-minute interval
MP10 counted 40 requests and 39 replies, and Waveshare recorded one
IPv6 receive error. The second full-size reply took 466.663 ms.
[Passive route and timing replay](docs/health.md#route-and-latency-context-for-a-missing-first-wired-reply)
found no observed Mac route change around either loss. All four
neighboring Waveshare latency peaks fell below their matched 95th
percentiles. The first send time and the actual packet path remain unknown.

On 25 December the [paired endurance rehearsal](docs/health.md#isolate-the-campaign-tools)
passed against all four retained `a261523` images using a separate
source snapshot. The synthetic 48-hour and seven-day stages preserved
boot IDs and mesh sequence continuity across a 44-second gap. The new
[closing poll planner](docs/health.md#p4-duration-shortfall) allows
for the opening read's latency. Replay of the physical logs with a
stricter second-probe timing check still found both losses. No new
physical endurance stage has run.

In [1,200 timed Nexus trials](docs/health.md#fragment-loss-controls-for-wired-echoes),
delaying or discarding a request fragment after link acknowledgment
reproduced the receive error without a sender error. Exhausting radio
retries added a sender error. Every second echo succeeded. The physical
cause remains open. A [completed capture replay](docs/health.md#completed-wired-and-mesh-loss-diagnosis)
can now verify both types of loss together for diagnosis.

In [600 additional pairs through peer lwIP and the ESP queue](docs/health.md#full-size-peer-output-and-fragment-recovery),
output rejection, fragment delay and receiver discard produced identical
loss and second-reply timings in every matched seed. Only the fragment
faults added a receive error. A failed queue wake produced a late
reply despite a local output error. Delaying service after a successful
wake gave identical reply timings in all 100 matched seeds.
Capture peer receipt and both
gateway traces alongside MAC counters in the next isolated pair.
Physical round 5347 had a late Waveshare reply at 1,085.029 ms.
Both replies arrived in order and all four IP error counters stayed
flat on both transmit and receive.

Across two physical captures, [intervals after late replies](docs/health.md#time-after-slow-wired-replies)
stayed below the matched p95 for all 12 late pairs. After the loss in
round 5259, completion took 1.56 seconds longer than the matched median.
An [optional collector timing log](docs/health.md#record-collector-call-times)
distinguished two synthetic delays with the same total duration. The
next capture needs the ping return and mesh start observations to
separate these intervals on hardware.

All four incremental Backbone TMF images now include
[`lab fragtimeouts`](docs/health.md#recording-full-size-reassembly-timeouts).
The recorder matched all 600 reassembly expirations and stayed empty
in the other 600 timed Nexus trials. The same per-seed observations
and timings held with and without the recorder. Synthetic 48-hour
replays used 577 polls per board and the new ELF layouts to distinguish
a request expiry on Waveshare from a reply expiry on MP10. Both
remained disqualified. The retained `b42886d` fleet still replayed
without fragment coverage. The new ELF SHA-256 prefixes are
`93362981cf0868bb` (S3), `bad40df979a0ba9f` (Waveshare),
`33b9d3ced12593a5` (MP10) and `ad9372003948b4d3` (P4).
No board was flashed. The live run lacks this diagnostic.

A synthetic 48-hour and seven-day pair counted one new timeout
between the last and first Waveshare polls. Replacing the second
history with an empty counter failed paired replay even though each
stage was internally consistent. Legacy pairs report unknown coverage
for that interval. This test provides no physical loss attribution.

The first host suite run stopped at the upstream SRP pending-name
conflict check after a 1,057 ms jitter draw exceeded its 1,000 ms
wait. Controlled replay confirmed both conflict rejections and
removal. A full rerun passed with the original assertion unchanged.

In round 2762 the P4 CLI
reported one packet sent to MP10 and none received within one second.
The opposite probe took 36 ms. The next round passed in both directions.
[Three late P4-initiated replies](docs/health.md#alternating-mesh-delays-after-the-p4-timeout)
followed at one-minute intervals in rounds 2764, 2766 and 2768.
They took 1,008, 1,005 and 1,009 ms. The intervening P4 probes took
34–36 ms. The pattern coincides with alternating wired payload order.
[Swapping payloads in 3,600 Nexus runs](docs/health.md#payload-order-crossover-in-nexus)
delayed the first mesh probe under overlap. The second probe never
exceeded 19 ms, leaving the physical delays unexplained.
[Matched collector windows](docs/health.md#did-the-collector-slow-down-with-the-p4)
showed no corresponding increase in elapsed time. In
[paired Nexus tests](docs/health.md#replies-credited-after-the-ping-timeout),
deferring the sender alarm let replies count after one second.
The new [P4 USB timing command](docs/health.md#p4-usb-write-timing)
can reveal slow successful writes on future builds. The installed
image has no such measurements.
The observer stopped and the collector continued for diagnosis.
[Mesh timing around both physical timeouts](docs/health.md#mesh-timing-around-timeouts)
showed no consistent slowdown before a loss.

Both physical mesh timeouts used non-locator destinations. In 200 Nexus
runs with the [ESP-IDF echo handling mode](docs/health.md#local-echo-reply-outcomes),
OpenThread skipped automatic handling for a mesh-local EID even when
a simulated host replied successfully. Future captures should check
the host response path before attributing a missing reply to the radio.
Across the first 1,160 and 4,820 rounds of the two physical captures,
all [11 slow wired pairs](docs/health.md#wired-reply-overlap) retained
reply order. The other board's slower reply stayed within its matched
95th percentile in each round.

In [200 Nexus trials with the pinned lwIP responder](docs/health.md#distinguishing-a-rejected-host-reply-from-a-late-one),
an output error and a delayed submission both caused a one-second
timeout. Only the latter produced a late reply callback. The soak
analyzer measured a median 950 ms of excess return time for a 950 ms
hold. All 400 next probes succeeded on the same interface.

The [ESP transmit queue simulation](docs/health.md#esp-transmit-queue-and-missed-wakeups)
compiled the pinned SDK transmit and drain functions. In 200 trials
one injected notification failure left a reply queued until the next
ping released both replies. In 600 saturation trials a single pending
notification was sufficient to drain ten messages when service resumed.
Without any pending signal, two further sends failed to wake the full
queue and the harness supplied a wake. Hardware queue behavior and
the physical cause of the two losses remain unverified.

The BTMF candidate now includes [`lab echoqueue`](docs/health.md#reading-the-host-echo-queue-on-a-candidate)
for the next physical run. The command reads the last 32 host reply
events without clearing them. All four incremental builds linked the
instrumented SDK path. ELF SHA-256 prefixes were `d353fcda890241ff`
(S3), `c7ffe9950fb3d88a` (Waveshare), `5365b98cfc6d6493` (MP10) and
`4c60e0ff5f5be813` (P4). The 800 Nexus trials verified event order,
queue outcomes and timing. Separate synthetic 48-hour replays passed
with both the new builds and retained fleet `344a4d6`. The full host
suite passed. A new MP10 BBR build without BTMF passed verification
and excluded the queue diagnostic. The older baseline MP10 build lacks
the current Spinel diagnostics and fails current verification.
No board was flashed. Existing health captures lack these events.

The [offline queue replay](docs/health.md#correlating-queue-snapshots-with-a-mesh-timeout-offline)
distinguished a 1,200 ms delayed submission from a full queue in a
synthetic 48-hour run. An unrelated MAC expiration no longer suggested
a radio retry after a local rejection. A 45-second submission delay
initially matched a reply only 1.2 seconds late in the same poll.
Checking the adjacent successful probes now rejects that match.
Replaying the two physical captures left queue attribution unknown
for both timeouts.

The [optional queue sampler](docs/health.md#collecting-queue-records-on-future-soaks)
ran against simulated consoles for 577 polls per gateway with the
retained `b42886d` images. Omitting one MP10 reply preserved the health
text and invalidated queue replay. In the first 500 physical slots
with health polls on 23–24 December, the latest probe completion was
10.040 seconds into its 30-second slot. Adding two nominal 200 ms waits
would leave 19.56 seconds before the next slot, excluding serial and
scheduling overhead. The live collector did not issue queue commands.
On the next candidate, capture the reply board's queue history alongside
its OpenThread request history and the sender's reply history.

The earlier host run passed the echo and failover checks, then stopped at
the upstream pending-name assertion. The client drew 1,048 ms against
a 1,000 ms wait. A controlled replay confirmed the overrun. A separate
run from the SRP suite through the final multicast check passed with
fresh draws. The original run remains a failure. The subsequent full
host suites including the lwIP echo and ESP queue tests each passed
in one run.

In a [four-router Nexus trial](docs/health.md#direct-radio-link-recovery-with-four-routers),
all 4,200 probes through the follow-up period succeeded with the direct
radio restriction maintained. Restoring radio range lost one reply
while the endpoints disagreed on their direct neighbor state. Both
directions recovered by the next round. The four unflashed Backbone
TMF builds now record [router additions and removals](docs/health.md#router-neighbor-history).
Both Nexus builds captured neighbor addition 43 ms after the missed
probe began. Replay of both physical captures returned unknown for
neighbor changes because the installed images lack this history.
In a [probe spacing sweep](docs/health.md#probe-spacing-during-direct-link-restoration),
two misses occurred when the sampled return hop changed between
probe dispatch and the request callback. No physical timing or
route preference changed.

The [router promotion experiment](docs/health.md#echo-delivery-during-router-promotion)
on 24 December found 53 missing reply callbacks in 11,400 delayed
probes per Nexus build. Each coincided with a child becoming a router.
Neither immediate delivery nor delayed delivery after settling lost a
callback. A fixed 10 ms delay reproduced one missing callback per
11,400 probes when the first matching frame entered the delay hook
as a child and was due after neighbor replacement. In the same seed
at 7 and 8 ms, transmission as a router succeeded.
In all 53 matched simulations per build, scheduling one frame at
the child removal tick delivered the reply. Moving it one microsecond
later lost the callback with unchanged promotion timing.
On all four physical boards, polls 276 and 277 showed zero
change in every role-entry and partition-change counter. The simulated
promotion therefore does not explain the physical miss. Four unflashed
Backbone TMF builds now expose unknown-neighbor and receive security
errors. A synthetic 48-hour replay verified both interval deltas while
retaining the correct late-reply sequence and time.

At 28 hours 5 minutes, [heap replay](tools/soak_memory.py) covered 326
post-warmup polls per board. Each board's largest free block remained
constant. MP10's minimum free heap fell by 240 bytes after warmup,
with the last decrease at sample 165, well before the missed probe
between samples 276 and 277. Its hourly median allocated block count
ranged from 324 to 325. These samples cannot exclude brief pressure
between polls.

[Replay by mesh destination](docs/health.md#progress-and-paired-replay)
found one loss in 3,480 attempts toward MP10 and none toward P4. In
the earlier 22 December capture, P4 carried wired requests and MP10
carried replies. One of 1,160 attempts toward P4 failed in round 981
and all 1,160 toward MP10 succeeded. Both losses targeted the gateway
handling wired requests, with different boards and payload order.
Neither interval reported IP errors. These two observations cannot
establish a cause. The installed images lack the local echo counters
needed to distinguish a missed request from a missed reply.

On 24 December all four incremental Backbone TMF builds passed fleet
verification with [bounded echo histories](docs/health.md#match-echo-sequences-across-polls).
Two Nexus builds each passed 100 simulated seeds including a late reply
overlapping a new ping. Replay inferred the missing CLI sequence in
each physical capture, but neither installed image recorded callback
histories. The candidate remains unflashed and both timeouts remain
unexplained.

[Physical timeout windows](docs/health.md#compare-the-elapsed-time-around-mesh-timeouts)
were close to the median of successful rounds with matching health
poll position, payload order and wired timeout notices. Across the
first 1,160 rounds of the earlier run, round 981 took 2,832.311 ms
versus 2,832.482 ms for 115 controls. Across 4,200 rounds of the
later run, round 2762 took 2,831.263 ms versus 2,833.632 ms for
419 controls. Neither window shows a prolonged collection cycle.
The fixed console waits leave packet timing unresolved.

[Five-minute IP activity](docs/health.md#compare-ip-activity-across-complete-poll-intervals)
showed one elevated count in each timeout interval, S3 transmit in the
first and MP10 receive in the second. At least one count exceeded its
95th percentile in 15 of 115 and 31 of 419 successful intervals
respectively. Neither capture shows a common board and direction
with elevated activity. Both passed the minimum console wait check.

Only the earlier timeout followed a wired RTT above the matched 95th
percentile. In [4,200 simulated trials](docs/health.md#short-one-way-radio-interruptions-under-load),
a one-way interruption could exhaust mesh retries while wired traffic
and the reverse probe succeeded. The next instrumented run should
compare direct retry exhaustion with both endpoints' echo callbacks.
Neither physical capture recorded those counters.

The [second-probe replay](docs/health.md#second-mesh-probe-in-a-five-minute-interval)
tested 1,800 simulated five-minute intervals in the order of round
2762. All 400 dispatch-time radio drops produced an IP transmit error
alongside a direct retry expiration. All 400 delays caused the same
CLI timeout with no IP error and both callbacks eventually observed.
Physical samples 276–277 showed no IP errors. The tested retry
exhaustion pattern therefore differs from the physical observation.
The timeout remains unexplained and still fails the soak.

[Suppressing a reply after receipt](docs/health.md#suppressing-one-mesh-reply)
also produced a timeout without IP errors in 200 simulations. The
expected reply sender and receiver IP counts matched a clean trial
in 140 cases. Only nine reply callbacks fired compared with ten
when delivery was delayed. In the first 460 physical intervals,
three successful intervals matched both counts from interval 276.
The installed images cannot distinguish these outcomes.

[Tracing reply submission](docs/health.md#did-openthread-submit-the-reply)
showed that all 200 injected reply allocation failures reproduced
the disabled responder's callback sequences, times and IP counts.
The soak replay now separates missing callbacks from retry exhaustion.
The new [reply history](docs/health.md#local-echo-reply-outcomes)
distinguished injected preparation and submission errors from a
dropped request even when both callbacks were missing. The 2,800
simulated intervals covered two probe spacings and 100 seeds.
Four incremental BTMF candidates passed verification and synthetic
48-hour replay. Their ELF SHA-256 prefixes were `268d97f975ded28c`
(S3), `644e1f5ddfad8d18` (Waveshare), `e15171ddd810d3b2` (MP10)
and `b05787e19d7f55e6` (P4). None was flashed. The installed
`5c76c9d` images lack this history, so the physical timeout remains
unattributed.

In [simulated power cuts with a second radio fault](FAILOVER-PLAN.md#retrying-incomplete-peer-checks-after-power-loss),
repeating the full-size peer checks earlier in each decision window
increased two-peer recovery within 12 seconds from 1/200 to 177/200.
The remaining 23 failures and fixed host ingress limit this result.

In a [follow-up simulation](FAILOVER-PLAN.md#full-size-delivery-after-promotion),
using eight-byte wired probes while waiting for promotion after
second three restored both peers by 6,686 ms across 800 trials.
Full-size mesh checks continued until promotion. All 19,440 full-size
wired probes after promotion reached lwIP output within 500 ms. The result
depends on changing the diagnostic traffic during the outage.

In a [separate simulated LAN receipt test](FAILOVER-PLAN.md#sustained-full-size-traffic-and-lan-receipts),
the adaptive schedule delivered all 9,699 post-promotion replies on
time. With full-size traffic throughout, both peers replied within
12 seconds in 371/400 trials, or 377/400 with priority mesh checks.
The priority change gained 25 cases and lost 19. Full-load recovery
and physical failover remain open.

In the [host fallback simulation](FAILOVER-PLAN.md#host-fallback-during-full-size-traffic),
switching to the survivor at second three produced continuous
full-size replies from second six in 800 cuts. The host lost its
first 12 probes in each trial. The simulator supplies the switch
time. Physical gateway selection remains unverified for this fault.

At [one full-size probe per second](FAILOVER-PLAN.md#one-full-size-probe-per-second)
total, the same three-second fallback needed at least nine seconds
from the cut to promote. The survivor promoted by second 12 in 799/800
simulations. Only 425/800 delivered every probe from second nine
through the end of the trial within 500 ms. Retain both probe phases
when testing recovery and require fresh replies from both peers in
the same decision interval.

[Paired timing trials](FAILOVER-PLAN.md#changing-peer-check-timing-at-1-hz)
showed that deferring retries until each peer had two misses reduced
the number of check pairs from seven to two at six-second fallback.
Across 100 simulated cuts per phase, promotions rose from 78 to 91
at zero offset but fell from 74 to 58 at half-second offset. Moving
both checks 250 ms later also reduced continuous delivery. Neither
change qualifies for deployment.

The [survivor admission trace](FAILOVER-PLAN.md#trace-requests-admitted-by-the-survivor)
now records each of two peers independently after the promotion queue.
Five host transit configurations verified reinjection, cancellation
and conflict handling. Simulated 1 Hz power cuts checked the firmware
bitmaps against modeled host selection. A separate synthetic tap test
distinguished an unanswered admitted probe from one with no admission.
All four Backbone TMF candidates built and verified on 24 December.
They remain unflashed. The next physical rotation still needs an
independent tap and time-bounded survivor evidence.

The four-board collector now captures survivor admissions automatically
on supporting images. Offline replay checked both streams against
synthetic taps for 48 handoffs, matching 960 primary and 96 secondary
admissions. Tests also exercised cleanup after lost acknowledgements,
refusal, conflict and an interrupted guard. Retained candidate
`f9d7002` replayed with zero trace coverage as expected. No physical
rotation was performed during the endurance run.

[Combined path replay](FAILOVER-PLAN.md#follow-a-missing-reply-across-the-four-boards)
matched 1,536 peer outputs across 48 synthetic handoffs. With one
missing reply and identical Ethernet and host observations, six
different trace combinations separated admission, peer input, local
output and rejection at the departing router. All four unflashed
candidate images contain the trace formats. The earlier physical
losses lack those observations and remain unclassified.

### Independent discovery browser rehearsal

The [five-phase rehearsal](docs/srp.md#connect-the-separate-wired-browser)
used the retained `1ab817e` images, four simulated consoles and two
local pipes. All 48 Thread queries and nine browser commands completed.
The worker's outgoing query bytes entered synthetic Ethernet captures
through a mock socket. A stale acknowledgement on command seven stopped
host removal and both mDNS sessions closed. A second service on the
publisher or a changed browser Ethernet address also blocked removal. The initial phase now requires the
designated browser's query and fresh multicast answers from both
gateways. A physical run still needs a separate browser and tap on the
isolated link.

### Recovery rehearsal with timed histories

On 24 December the updated tools replayed synthetic observations
against the retained `1ab817e` fleet. The [48-hour fixture](docs/health.md#check-retained-histories-across-recovery-and-endurance-polls)
covered 576 intervals per board and 11,520 mesh replies. Removing the
P4 timestamps or changing one retained tick failed verification.
An injected late reply yielded 1,200 ms of excess delay and still
failed the normal zero-loss check.

The offline factory comparison matched all four saved partition tables
and application headers to the candidate. The generated bootloaders
differed only in timestamps and trailers. None of the historical full
slots matched the installed application. Before an attended change,
[collect current readbacks](README.md#compare-factory-applications-before-a-fleet-change).
These saved artifacts cannot establish current device identity.

### Four-board qualification on 24 December

Candidate `ba5f243` passed the clean host suite, four Backbone TMF
builds, eleven synthetic fleet replays and a separate artifact recheck.
Cleanup removed 8,663 compiler intermediates totaling 4,450.6 MiB.
The retained checkout occupies 921 MiB. Its report SHA-256 is
`e31a64ffb32fec9fc4d8fec579a3a9b128c22ee9bedf92c2161731313faca17e`.
ELF SHA-256 prefixes are `75284f85f180c287` (S3), `ee02bd5c1a1ab875`
(Waveshare), `b140733bc2134bd5` (MP10) and `130dfcf3beb3b1fb` (P4).

The [active gateway return trace](FAILOVER-PLAN.md#trace-replies-on-an-active-gateway)
distinguished local policy rejection from loss after Ethernet output
acceptance in 300 simulated nine-second windows. The collector at
`a184f53` replayed 48 synthetic handoffs against the same pinned images,
with 960 primary replies accepted locally by the survivor. The
[packet replay](FAILOVER-PLAN.md#trace-replies-rejected-on-the-departing-gateway)
also matched all 38 missing replies in 300 simulated stops to the
departing gateway. These images remain unflashed. The trace observes
wired transit and cannot explain the physical mesh timeout.

The [cable replay](FAILOVER-PLAN.md#correlate-cable-loss-with-both-consoles)
passed 48 synthetic trials on each of the two pinned fleets. In two
[Nexus sweeps](docs/renumbering.md#sleepy-polling-during-cable-return),
all 3,600 prefix replacements invalidated the original survivor trace.
Fresh traces confirmed forwarding in all 7,200 simulations. Physical
cable recovery still needs independent measurements.

Candidate `d9e16f9` passed the clean host suite and four Backbone TMF
builds with survivor admission, peer output and departing gateway
rejection traces. The report SHA-256 is
`f14cfe98b44d18da511a6f5a4e2b1f3b68644f92bee9587d8b02629d2097d7d7`.
ELF SHA-256 prefixes are `d4e927a1aa7f8924` (S3), `f50c32ab3b5c40ea`
(Waveshare), `cfe57ed8fbafaf4d` (MP10) and `610602b6c6a83cf4` (P4).
Automatic cleanup removed 8,663 compiler intermediates totaling
4,450.3 MiB. All eleven synthetic fleet replays and the independent
artifact recheck passed on the retained 919 MiB checkout.

The updated checkers at `a3f43cb` replayed 48 simulated handoffs with
960 primary and 96 secondary admissions, 1,536 peer outputs and four
verified restorations. Discovery replay covered 48 synthetic queries
and all four boot identities. The candidate remains unflashed.

In [400 paired simulated cuts](FAILOVER-PLAN.md#one-missing-request-after-host-fallback),
retaining the miss count across one missing request improved final
pair delivery from 176 to 384 runs. In the
[longer LAN loss control](FAILOVER-PLAN.md#can-a-forwarding-gateway-look-offline),
retention also promoted B in all 50 runs with A still forwarding.
Matching the same host receipts to a temporary forwarding outage
required gateway observations to tell the failures apart. These
experiments leave the firmware policy and physical score unchanged.

Candidate `f9d7002` passed the clean host suite, all four Backbone
TMF builds and the independent artifact recheck. Both MAC counters
and timed echo histories were present in every application binary and
ELF. Cleanup removed 8,663 compiler intermediates totaling 4,450.1 MiB.
The retained checkout occupies 915 MiB. Its report SHA-256 is
`f1406d808fa27534645747a8489c50f8b48cd066e55c8fa1399b16f9393b3889`.
ELF SHA-256 prefixes are `c53dd97a897692b0` (S3), `c2dbfb8a0b1041de`
(Waveshare), `950f5afde1d3077b` (MP10) and `890209f61d04d304` (P4).

All eleven [offline replays](README.md#four-board-backbone-tmf-preflight)
passed, including the synthetic 48-hour soak. The updated discovery
checker at `40ea57d` separately passed 48 synthetic queries against
this report. The candidate remains unflashed.

In the [matched leader-return comparison](FAILOVER-PLAN.md#identical-send-times-across-installation-intervals),
waiting for a route recovered all 74 missing replies per 1,500 simulated
probes, with 34 arriving late. Matching the send times eliminated the
observed difference between 100 and 500 ms installation intervals.
No firmware timing setting changed.

On 24 December candidate `a4313ea` passed the clean host suite,
all four Backbone TMF builds and the independent artifact recheck.
The first run stopped on an [upstream SRP startup delay](docs/srp.md#diagnose-a-failed-advertising-proxy-simulation).
The unchanged rerun passed. The report SHA-256 is
`8e7b3584ef66395d75dd2d3806d7f852407165bb491824c6c5807cbc5e492ddf`.
ELF SHA-256 prefixes are `2e71d864a6600b4b` (S3),
`a4329293f32ff412` (Waveshare), `0aa2f3f7bc3b4aef` (MP10) and
`1684fa6db0fd2298` (P4). Automatic cleanup removed 8,663 compiler
intermediates totaling 4,450.9 MiB. The checkout occupies 927 MiB.

All eleven offline fixtures passed against this report, including
24 simulated leader cuts and returns, 48 handoffs, 48 cable outages,
48 discovery queries, simulated Matter control across 12 gateway
pairs and a synthetic 48-hour soak. The images remain unflashed.
Physical acceptance is unchanged.

Candidate `1ab817e` passed the clean host suite, four Backbone TMF builds
and the artifact recheck after automatic cleanup. Each ELF and app
binary contained both sequence and timing fields. The retained checkout
uses 912 MiB after removing 8,663 intermediates totaling 4,450 MiB.
The report SHA-256 is
`5707a971a8128d219e4e0e3b98a0ada33876988fb3a62e173c738ed9fe877b27`.
ELF SHA-256 prefixes are `2b5a3309bee1e3af` (S3), `0bb7e84534c2f372`
(Waveshare), `a7af58b7594dfb40` (MP10) and `1cdaded0042400c2` (P4).

All ten [offline replays](README.md#four-board-backbone-tmf-preflight)
passed on these artifacts, including synthetic Matter and sleepy UDP
tests across 12 ordered pairs each. The candidate remains unflashed.
The installed firmware completed 3,640 physical rounds with all 14,560
wired replies and 7,279 of 7,280 mesh replies. The timeout in round
2762 still prevents endurance acceptance.

The clean Backbone TMF build of `770e12b` passed host tests, all four
builds, the eight existing synthetic replays and the retained artifact
check. Report SHA-256 is
`99751e6a238331c0dd5236d1ec2fab00885f9425efab763037a680c2f37c0c91`.
The application ELF SHA-256 prefixes are `e991d73ac34ea319` (S3),
`af3c44502e34f970` (Waveshare), `ab0b208f800cb342` (MP10) and
`bdd09baf6762a9fb` (P4). Cleanup removed 8,663 compiler intermediates
totaling 4,450 MiB and retained a 910 MiB checkout.

The new [cold-start tap replay](docs/health.md#correlate-cold-starts-with-an-independent-ethernet-tap)
then checked eight synthetic starts against that same report, one per
board with normal carrier and one with delayed carrier. All 16 echo
replies matched. The synthetic host waited 47.47 seconds after the first
advertisement to send its first request. These timings exercise the
evidence checks only. An attended run still needs independently captured
advertisements, host route changes and probes on the candidate.

The [host route replay](docs/health.md#check-for-route-learning-after-a-cold-start)
distinguished sampled retention, apparent relearning and inconclusive
evidence in eight synthetic cold starts on the same retained fleet.
Across 25 synthetic timing comparisons, a route addition received 2 ms
after the nominal advertisement was distinguishable with a 1 ms tap
clock bound and inconclusive at 5 ms. Use measured clock bounds on
the physical bench. Route lookup success alone cannot establish learning.

The clean Backbone TMF candidate `f4fee92` passed the host suite,
four builds and the artifact recheck after cleanup. Its report SHA-256 is
`50fd98ab69c9c817198e7f9b4ed40b97472734bf6afe87f3ff3584ce0fd32533`.
The application ELF SHA-256 prefixes are `42c319b66564e862` (S3),
`a56a7179d507b3f5` (Waveshare), `b3556c85a7317982` (MP10) and
`f3fb54b1b2900ea5` (P4). Cleanup removed 8,660 intermediate files
and retained an 897 MiB checkout.

Eight offline replays used generated observations against these
artifacts. They covered 24 leader cuts and returns, 48 handoffs,
48 cable trials, 48 DNS queries, four cold starts with normal and
four with delayed carrier, and Matter and sleepy UDP trials across
12 ordered pairs each. The subsequent [handoff health checks](FAILOVER-PLAN.md#radio-health-across-a-handoff-campaign)
matched eight synthetic echo history samples per board on this
candidate and zero on the older `c1bf9e2` fleet. Both campaigns
verified all 48 simulated handoffs. No candidate was flashed.

### Discovery recovery after the clean build

On 24 December the [lwIP host test](docs/srp.md) reproduced a queued
mDNS reply switching to a newly preferred link-local source. The fix
preserved the original valid source across multicast loopback and
unicast neighbor resolution. Incremental Backbone TMF verification
passed with ELF SHA-256 prefixes `b23bbea66032e762` (S3),
`1a87e62c9d25101b` (Waveshare), `648c5d8050475d49` (MP10) and
`3770496d7b5c5e1b` (P4). These builds remain unflashed.

Discovery replay now checks all observations of the original service
lease and applies simultaneous withdrawals before declaring recovery.
In 100 simulated lifecycle trials the median time to first observe the
updated SRV and TXT rose from 236 ms with no missed announcements to
15,073 ms with three missed announcements. These trials used a synthetic
Ethernet capture. [Physical discovery](docs/discovery-trial.md) remains open.

The [lwIP host test](docs/srp.md) reproduced two queued mDNS packets
reaching OpenThread across a transient Ethernet address change.
Both were discarded once the routing worker checked the socket
during the change. Another test confirmed a fresh neighbor lookup
and delivery to a replacement MAC after administrative link recovery.
The worker tests also preserved a new discovery request placed
between route installation and the worker regaining the OpenThread
lock. The next OMR change withdrew discovery and restarted it after
three seconds of stable samples.

These changes passed incremental Backbone TMF build verification.
ELF SHA-256 prefixes are `c8eef13fa007effc` (S3), `f93a0936925a997f`
(Waveshare), `147eea9a69e71091` (MP10) and `d8bc2f17edc4c97d` (P4).
The earlier `f4fee92` qualification report excludes these changes.
Physical cable recovery and discovery remain open.

### Multicast recovery on 24 December

An authoritative snapshot with no Thread listener now invalidates
queued packets for the granted group. A host test reproduced a stale
packet passing through after rapid re-registration. The fix dropped
the 150 ms old packet and admitted one fresh packet without changing
primary or extending standby. The [receiver trial](docs/multicast.md#six-packet-receiver-trial)
can now verify four additional sleepy polls after both receipts.

Both Nexus builds repeated seeds 1–100 after the change. Each passed
the six-packet trial and controlled withdrawal. Across those 200 runs
the sleepy child received traffic 1.2–10.1 simulated seconds after
withdrawal. Incremental Backbone TMF builds passed verification with
ELF SHA-256 prefixes `cfb0d3ab888a5701` (S3), `f0b67e8732275ce8`
(Waveshare), `daa74b10733db539` (MP10) and `8f3faa4b800e2e31` (P4).
The builds remain unflashed.

After abrupt primary power loss, the original five-minute reservation
covered takeover in 63 of 100 default Nexus runs and 60 of 100 radio-only
runs. The remaining 77 runs required a fresh grant. All 200 verified
delivery through the survivor after the original primary returned as
secondary. These simulations reuse the same seeds across builds.

Of the 77 expired reservations, 61 missed promotion and 16 missed
listener registration. In [2,400 matched periodic probe trials](docs/multicast.md#probe-timing-and-the-five-minute-deadline),
automatic joins fell from 800/800 at grant age 30 seconds to 776/800
at 60 seconds and 193/800 at 90 seconds. Staggering the senders
did not consistently improve recovery. The five-minute deadline and
physical firmware are unchanged.

At a fixed 0.5-second offset and grant age 90 seconds,
[retrying missing echoes after one second](docs/multicast.md#faster-retries-after-a-missing-echo)
increased automatic joins from 51/200 to 133/200 in Nexus while
keeping healthy probes five seconds apart. The powered primary
retained its role in all 800 controls. Physical validation remains open.
In [56 of 59 late promotions](docs/multicast.md#why-promotion-still-misses-the-deadline)
with adaptive retries, the leader lost the last indirect route with
90 seconds or less remaining on the grant. Router ID removal then
took another 90–91 simulated seconds.

On 24 December the multicast queue began checking the listener
snapshot deadline independently of the TCP/IP service interval.
The integrated host test dropped a 51 ms old packet after monitoring
expired and delivered a fresh packet once after explicit rearming.
Both Nexus builds repeated 600 cuts and 800 powered controls in total
with unchanged timing summaries. The four Backbone TMF builds passed
verification with ELF SHA-256 prefixes `cb86501d48c66edd` (S3),
`3dcf5dbee234b357` (Waveshare), `0e1d95a1624ac8fa` (MP10) and
`95cfd4ad071bf009` (P4). They remain unflashed.

The [integrated multicast test](docs/multicast.md#single-group-forwarding-on-the-isolated-bench)
reproduced queued traffic crossing a loss of either the backbone
or application multicast membership. After the worker fix, neither
stale datagram reached the simulated OpenThread transmit queue.
The primary remained available after application group loss and a
fresh grant forwarded one new packet. Automatic Backbone TMF startup
also rejected a changed Ethernet link-local address during setup.

Incremental builds passed for all four targets. ELF SHA-256 prefixes
are `11749169968c094d` (S3), `769ab49d84609d5b` (Waveshare),
`877246bf6bf41870` (MP10) and `82a8d7c094735a03` (P4). These builds
remain unflashed. Physical multicast delivery requires independent
observations on Ethernet and Thread.

### Manual multicast recovery on 25 December

The [integrated host test](docs/multicast.md#single-group-forwarding-on-the-isolated-bench)
reproduced a manual grant accepted while the gateway owned the wired
sender address. The firmware now refuses this grant. Brief acquisition
on Ethernet or Thread also revoked an existing grant before the queued
datagram reached MPL. The primary stayed up and an explicitly rearmed
packet passed once. Paired receiver replay now rejects a falling data
poll counter between trials and receiver faults during poll collection.

Across 100 seeds per Nexus build, controlled withdrawal delivered to
the sleepy subscriber in 1.6–10.1 seconds by default and 1.2–9.9 seconds
with radio only. The separate synthetic group payload trial covered
100 power cuts per build. One radio-only takeover required a fresh grant.
After reboot, 62 default and 63 radio-only trials needed another grant.
These trials used simulated receivers and synthetic UDP payloads.

A separate rerun of the seven Nexus recovery scenarios per build
confirmed the five-minute limit. Without added probes, 63 default
and 60 radio-only cuts out of 100 each joined automatically. The
other 77 needed a fresh grant, with 61 waiting for promotion and
16 for registration at expiry. The manual fix leaves this limit intact.

The four incremental Backbone TMF builds passed verification and a
synthetic 577-poll replay per board. ELF SHA-256 prefixes were
`e84a00626d70cf0d` (S3), `b8e8785081e99dd7` (Waveshare),
`343841eb5d10b4b7` (MP10) and `a9c5ae9a14f8b3b8` (P4).
No hardware was flashed. Physical receiver and Matter evidence remain open.

### Multicast retry comparison on 25 December

In [2,400 paired Nexus comparisons](docs/multicast.md#retry-timing-across-different-grant-ages),
one-second retries after missing echoes improved automatic joins at
grant age 90 seconds from 193 to 546 of 800. The sleepy subscriber
received the packet before expiry in 528 of those adaptive runs.
At age 60 seconds, 797 of 800 adaptive runs joined and delivered before
expiry. Faster retries still lost three previously automatic joins at
60 seconds and 59 at 90 seconds. All 800 separate powered controls
retained the primary. These are simulator results. No retry policy
was installed on the boards.

### Physical soak diagnostics

The first 101,473 table samples in the 23 December run showed one
unchanged gateway. Of the first 6,502 routing socket lookups, 4,030
were prefix lookups and 2,472 were host lookups. All matched the
surrounding samples. There were no observed prefix additions, changes
or deletions in this event window. The table lacked an interface index
and the observer was still running. This interval supplies no cold-start
learning result.

The [passive replay](docs/health.md#inspect-route-observations-around-a-failed-mesh-probe)
of the first 2,930 rounds of the 23 December run covered 2,717 mesh
windows. All had one unchanged sampled gateway and no conflicting
route event. The first 213 rounds lacked coverage. Before the P4 to
MP10 timeout in round 2762 the S3 lookup identified the prefix and
the Waveshare lookup identified the host. The interface index was
unverified. These logs cannot confirm packet egress.

For 1,232-byte payloads, the first and second replies exceeded 500 ms
in 3 and 5 of 786 host lookup pairs respectively. For 1,931 prefix
lookup pairs the counts were 13 and 14. Three more slow replies fell
outside observer coverage. Delays occurred in both positions and with
both lookup classes.

Across the five-minute intervals containing rounds 981 and 2762,
no board recorded a new minimum free heap or a change in its largest
free block. Free heap changed by at most 12 bytes between the bounding
polls in the first run and 4 bytes in the second. These measurements
cannot resolve transient allocations at the instant of either loss.

The [24 December simulation](docs/health.md#distinguishing-a-timeout-from-a-missing-packet)
reproduced nine successes out of ten with either radio direction
interrupted or delayed. Across 100 seeds per build, the candidate
callbacks separated missing requests from missing replies. Delays
on either leg produced the same interval counts. Preserve the next
health sample after a timeout to check for late delivery.

[Callback timing replay](docs/health.md#estimate-extra-delay-after-request-reception)
separated these simulated delays across 100 seeds per build. The
estimated extra time after request reception was within 3.1 ms of
the injected return delay, including clock offset, rate changes
between replays and counter wrap. All four candidate images built
and remain unflashed. Through 3,550 complete physical rounds there
were 7,099 of 7,100 mesh replies and 14,200 of 14,200 wired replies.
The installed images lack callback histories. Round 2762 remains
unexplained and the run cannot meet zero-loss acceptance.

The [four-node load experiment](docs/health.md#four-node-forwarding-load-and-mesh-latency)
on 24 December returned all 44,000 simulated mesh probes and 74,400
wired echoes. Simultaneous command starts raised the maximum mesh RTT
to 185 ms. Across 1,600 simulated route changes the two peers kept
the original return path until demotion. Confirm both peer paths on
hardware before stopping the old gateway.

On 24 December the [firmware rollback policy](FAILOVER-PLAN.md#firmware-retry-after-clearing-route-preference)
reduced the longest simulated route preference recovery from 299 to
15.6 seconds. Across 100 paired seeds per build it requested an update
only in the 46 delayed trials. Physical handoff and recovery on this
candidate remain open.

In a separate [offline replay](FAILOVER-PLAN.md#replay-synchronized-captures-for-all-48-handoffs)
using the retained `c1bf9e2` builds, 48 simulated handoffs delivered
1,440 small replies. Four additional synthetic Ethernet captures matched
all 24 full-size restoration replies against both gateway counters.
The reference peer returned through P4 and Waveshare through MP10
after requests entered through MP10. A separate split-return test
passed only when the counters agreed. Physical capture remains open.

The [cancellation experiment](FAILOVER-PLAN.md#losing-the-alternate-after-cancellation)
also exposed a return-path risk in simulation. After 12 seconds of
radio contact, 98 of 100 peers had learned the restored preference,
yet all 100 still selected the alternate. Cutting that gateway lost
four replies in every run. Keeping both paths live delivered all
1,200 replies. Repeat the route and reply observations on hardware
before treating preference restoration as evidence of a path change.

In a [paired follow-up](FAILOVER-PLAN.md#steering-the-alternate-after-cancellation),
lowering the alternate's preference reduced losses after 12 seconds
from 400 to 5 out of 1,200 simulated replies per configuration. All
five misses came from peers still selecting the alternate. The
four-board recovery runner also checks the Mac route to the retiring
spare itself. In host tests, a stale destination-specific route kept
that spare active even when probes to the other peer succeeded.

In the [four-node Nexus follow-up](FAILOVER-PLAN.md#when-a-second-peer-reconnects-late),
the second peer regained radio contact eight seconds later. In 47 of
58 trials with a current first peer and four timely survivor replies,
the second peer still selected the departing gateway. Forcing power
loss then cost the second peer 315 of 564 replies. This supports
retaining the all-board route check during physical handoffs.

In a [matched retry](FAILOVER-PLAN.md#retrying-after-the-delayed-peer-returns),
restoring equal preferences and repeating preflight and steering for
both peers delivered all 2,400 post-cut replies per Nexus configuration.
Omitting the last probe to the second peer prevented all 100 cuts in
each configuration. The physical campaign still needs to verify this
recovery path with independent wired observations.

The [staged runner](FAILOVER-PLAN.md#probe-both-independent-peers-before-staged-withdrawal)
now probes both independent peers before each planned stop. On 24
December, a synthetic campaign against the retained `c1bf9e2` builds
matched 96 secondary replies through the survivor in addition to
1,440 primary replies and 24 restoration replies. Seven injected
secondary failures each prevented withdrawal and restored MP10/P4.

The [steering replay](FAILOVER-PLAN.md#verify-steering-and-simultaneous-peer-paths-on-the-tap)
now separates live preference checks, low RIO transmission and
two-way traffic during overlap. Against the retained `a4313ea` builds,
all 24 synthetic staged trials showed a low RIO and both peer paths.
Replay flagged one successful old-path probe after acknowledgement
in each synthetic immediate trial. An ignored RIO override cancelled
the simulated stop and restored MP10/P4. Physical timing of the four
additional console reads remains open.

In the 12 earlier physical staged logs the first survivor poll was
11 in six trials and 12 in six. Between polls 13 and 18 each recorded
five more requests and five more replies on the survivor. This supports
the primary timing assumption only. Those trials had no simultaneous
secondary stream. Measure the combined nine-request and nine-reply
window and confirm the second path on an independent tap on hardware.

On 25 December the retained `a261523` replay found all 96 simulated
secondary exchanges in flight with a timely primary exchange through
the survivor. The [tap analysis](FAILOVER-PLAN.md#verify-steering-and-simultaneous-peer-paths-on-the-tap)
now distinguishes this from alternating requests. The earlier physical
logs cannot establish simultaneous exchanges.

The [post-stop check](FAILOVER-PLAN.md#verify-both-peers-after-staged-withdrawal)
now requires two timely final primary replies and three full-size
replies from the other peer through the survivor. All 72 additional
replies matched the synthetic Ethernet captures and survivor counters
in the retained `c1bf9e2` replay. Ten injected failures ended the
rotation after the first stop and restored MP10/P4. Across the 12
earlier physical trials the slowest of the last two primary replies
took 44.712 ms. Those trials lack the new second-peer evidence.

On 23 December the [native mDNS replay](docs/srp.md#replay-native-mdns-through-the-split-capture-checker)
passed 100 radio-only and 100 TREL-enabled Nexus seeds. Both services
returned after restart and only the survivor answered after expiry.
The four-board runner also passed with simulated consoles and packets
against retained builds `0931535` and `ee9880a` (48 DNS queries each).
The [renewal experiments](docs/srp.md#shorter-renewal-intervals-during-silent-loss)
showed that faster renewal can help at some cut times and cost more
traffic throughout healthy operation. The shorter lease lost its median
advantage when renewal deadlines aligned. Physical discovery remains open.

The 23 December clean four-board build of `c1bf9e2` passed the host suite,
its seven offline replays and the artifact recheck after cleanup.
The fleet report SHA-256 is
`df3e580b0cd942f139d1e6c3cb68673f52f112fe59249767bc1e245d6d21a7ad`.
The [additional UDP trace replay](docs/renumbering.md#check-for-early-reports-during-udp-timeouts)
accepted 12 matching synthetic traces and rejected 12 with an early
denied report while holding the client and Ethernet evidence fixed.
The endurance boards still run the earlier firmware. Physical UDP
recovery remains open.

The 23 December clean four-board build of `3a9048f` passed the host suite
on its second run. The first run stopped when the upstream SRP test drew
1,306 ms of jitter for a 1,000 ms wait. The timeout stayed unchanged.
All seven offline replays passed, including 24 simulated leader power
cuts and returns, 48 cable trials and four delayed-carrier cold starts.
Six simulated UART recoveries kept the same boot ID. The retained images
passed recheck after compiler cleanup. The fleet report SHA-256 is
`ca226f5bde0df1bc702df9029455d5df990795e052cfce45ee2a289eb9444b12`.
The endurance bench still runs the earlier firmware. These simulations
do not count toward physical acceptance.

### Discovery preparation on 25 December

On retained `043dab1`, all 48 simulated split queries passed with
preflight and both registration snapshots checked. Replay previously
accepted a coherent partition change across all four pre-withdrawal
logs. It now rejects that change, a changed boot and a coordinated
SRP port change. A console timeout on either gateway stopped removal
and closed the responsive gateway. The unreachable gateway still
needed separate cleanup in simulation.

In [100 simulated expiry replays](docs/discovery-trial.md#correlate-withdrawal-with-server-expiry),
the last goodbye after two losses met the evidence deadline exactly.
One nanosecond of added delay or loss of all copies failed the check.

The retained `b42886d` fleet passed all 48 simulated split queries
with the extra Waveshare check before lamp removal. A simulated reboot
after the final client read stopped removal and both gateways closed
their sockets. Two slow console reads of 2.1 seconds each failed the
four-second deadline for opening, release and cleanup. Separate
[Nexus split trials](docs/srp.md) across 100 seeds completed browsing
in 36–120 ms after restart and 20–120 ms after withdrawal and expiry.

In 100 native [lifecycle replays](docs/discovery-trial.md#check-the-ethernet-capture)
a synthetic old announcement one nanosecond before replacement left
the measured update time unchanged. Tied and later copies failed.
Median first update visibility rose from 263.5 ms to 15,070.5 ms when
all three unsolicited announcements were omitted. These are simulated
capture times. Physical publication, renewal and expiry remain open.

### Cable recovery timing on 25 December

A synthetic final reply measured 999 ms at the tap and 1,001 ms at
the host. Replay previously credited all six final replies as timely.
The [cable check](FAILOVER-PLAN.md#correlate-cable-loss-with-both-consoles)
now requires both RTTs below one second. Tests at 999.999 and 1,000 ms
also cover the last qualifying survivor reply. The same rule applies
to timed planned handoffs and restored paths. Retained candidate
`043dab1` passed the updated replay for 48 synthetic cable trials
and 48 synthetic handoffs across all twelve ordered gateway pairs.
The full host suite also passed.

The 22 December physical rotation logs contained 281 immediate and
432 staged small replies, plus 72 full-size preflight replies. None
of these host RTTs was within 20 ms of the deadline. No corresponding
tap captures were available for a two-clock replay.

On retained `b42886d`, 48 synthetic cable trials covered every ordered
gateway pair, both payload sizes and symmetric and asymmetric returns.
Replaying each with the first returning advertisement at 25.1, 26.5
and 26.9 seconds gave 144 comparisons. Moving only the advertisement
from 25.1 to 26.9 seconds moved both observed readiness intervals
from after to before the advertisement without changing the number
of restored round trips. In the untraced MP10/P4 fixture at 26.5
seconds the route interval ended exactly at the advertisement and
the manager interval extended 100 ms beyond it. Both orders were
unresolved. See the [console replay procedure](FAILOVER-PLAN.md#correlate-cable-loss-with-both-consoles).

The same retained builds passed 48 simulated planned handoffs with
four restorations and 24 simulated leader cuts with automatic return.
Counterexamples now rejected include a timeout during final route
readback, restored roles contradicting the closing health samples and
an ambiguous lifetime refresh at the last reply. Physical cable pulls
and power cuts on this candidate remain open.

### Power return timing on 25 December

Rechecked retained candidate `043dab1` and ran all twelve offline
fixtures with the updated tools against the same pinned report. The
24 simulated leader cuts and returns passed their expected outcomes.
The first captured transmission from the returning gateway was at
30.5 seconds in each return. A control changed the gateway on two echo
replies while preserving host timing and both gateways' packet totals.
It also shortened the final uptime by ten seconds. The first reply
from the returning gateway now appeared 525 ms after power restoration,
but its uptime placed boot later than 9.8 seconds. The previous replay
accepted this contradiction. The updated [return check](FAILOVER-PLAN.md#verify-the-original-leaders-automatic-return)
rejected all 24 controls across both payload sizes and all ordered pairs.

In four separate simulated cold starts an extra reboot during the
Ethernet wait stopped the trial before the first probe, even with
consistent final health and status records. Physical power loss and
return remain open.

### USB console interruption on 25 December

After the failed soak had closed, a new console client opened the
four matching USB Serial/JTAG ports with DTR and RTS explicitly low.
Startup output appeared in place of a status response. All four hosts
reported USB resets and idle routing, with 20–22 seconds of uptime
at the first health check. The console setup interrupted the lab.
The precise control-line transition was not measured. No planned
withdrawal was attempted.

The stored dataset on every board matched the pre-existing lab copy.
All four retained idle boot preferences. Waveshare resumed as leader,
and reference S3, MP10 and P4 rejoined as routers on channel 20.
The four locators were distinct on one partition. MP10 resumed
automatic routing and P4 used the original shared low-preference
OMR. Both published medium route and RIO preferences. The two S3
boards remained independent peers. No firmware or dataset was written.

Two concurrent three-ping streams on `en0` delivered all six
1,232-byte payloads. The maximum RTTs were 559.706 ms for reference
S3 and 792.324 ms for Waveshare. MP10 recorded six requests, six
replies and zero denials. P4's counters stayed flat. The host selected
MP10 for both peers. After console closure both peers again returned
three of three full-size probes. This verifies restored MP10 transit.
It does not establish P4 transit, automatic recovery or failover.

An [offline replay of 28 earlier physical handoffs](FAILOVER-PLAN.md#survivor-counter-replay)
found eight with P4 as survivor. After both withdrawal and the observed
gateway change, P4 counted 115 requests and 115 replies with no denials.
These records predate the interruption. The Mac still selected MP10
for both peers at the subsequent read-only route check.

A [fresh observer rehearsal](docs/health.md#compare-passive-route-observations)
matched the Darwin interface index and all six prefix lookups to
MP10. The original soak's 213 uncovered windows all preceded the first
round bracketed by the event observer. No traffic was redirected to
P4 and its current transit remains unverified.

The development runner now compares saved radio preflight boot IDs
with live opening polls when supplied with `status_dir`. Simulated
restarts on each of the four boards failed that comparison. The
discovery runner also rechecks all four hosts after capture starts,
before enabling mDNS. The retained `a261523` fleet passed 48 simulated
handoffs with four restorations and 48 synthetic discovery queries.

The [offline receipt check](docs/four-board-failover-checklist.md#before-reserving-the-bench)
now rejects the installed baseline before invoking the console owner.
Candidate `a261523` passed that check and 48 simulated handoffs with
four verified restorations. A separate regression changed the primary
host route back during secondary probing or just before withdrawal.
Both simulations aborted before stopping a gateway and cleared both
temporary preferences.

### Next physical evidence

1. The failed physical soak has closed. Preserve the original records.
   A fresh loss-free 48-hour run with full board uptime coverage is
   required before the seven-day stage. Use a separate, fixed checkout
   for the campaign's analysis tools. Prefer a candidate with [local echo observations](docs/health.md#local-mesh-echo-observations)
   after attended installation.
2. After bench release and attended candidate installation, run the
   [four-board discovery procedure](docs/discovery-trial.md#first-four-board-run-after-endurance).
   It needs no Matter lights. The split trial checks both gateways.
   Use the separate lifecycle trial to demonstrate updates and expiry.
3. Capture [single-gateway cold starts](docs/health.md#cold-start-replay-on-one-gateway)
   and follow the [four-board failover checklist](docs/four-board-failover-checklist.md).
   Planned withdrawal, loss of Ethernet and loss of power need separate evidence.
4. Use the [two-light readiness checklist](docs/matter-device-readiness.md)
   before procurement. On arrival, preserve the original commissioning
   capture and verify both physical lights again after recovery.

## Four-board installation on 22 December 2026

The factory applications built from the firmware at `5c76c9d` passed
artifact checks. Each device matched its USB identity, chip and factory
partition table. The previous 2 MiB application slots were backed up
and verified. Only the application at `0x20000` was written. Flash
verification and the running ELF digest matched on all four hosts.
The bootloaders, partition tables and radio firmware were left in place.

| Host | Ethernet and radio | ELF SHA-256 prefix |
| --- | --- | --- |
| Reference S3 | W5500 and H2 | `09a12d7e3e4d8655` |
| Waveshare S3 | W5500 and H2 | `2426ab7f882313cc` |
| SONOFF MP10 | CH390 and CC2674P10 | `aec18325764b6e0c` |
| Waveshare P4 | IP101 and USB EFR32 | `ae867832d1e2baa7` |

All four reported idle boot settings. The P4 reported a ready USB radio
without faults. At installation its saved channel-25 dataset differed from the matching
channel-20 dataset on the other three hosts. The experimental five-second neighbor
timer is disabled on all four images.

On the first channel-20 attachment attempt the MP10 was still a child
when the short observation window closed. A longer second trial observed
Waveshare as leader, MP10 and reference S3 as routers, three distinct
router locators and one partition. Ethernet forwarding stayed off. The
three hosts returned to disabled Thread state after each trial. P4
remained idle throughout.

The [failover queue](FAILOVER-PLAN.md#unattended-development-queue)
tracks the simulated leader-loss regression and the offline handoff
checker. All twelve directed board pairs now have both synthetic and physical
coverage for planned withdrawal. Endurance testing remains open.

## Shared network and live handoffs on 22 December 2026

After verifying private backups of all four active datasets, the P4
received the same channel-20 OpenBR-Lab dataset as the other hosts.
All four attached in one partition with four distinct router locators.
Waveshare led the partition. The reference S3 was the independent
Thread echo peer with Ethernet forwarding disabled. MP10 and P4
published one shared OMR prefix and two medium-preference external
routes. The Mac used automatic routing on en0.

Each immediate withdrawal followed five successful 1,232-byte payload
probes. The Mac sent 38 small probes at 1 Hz, and the active gateway
received `lab stop` about 12 seconds into the run. Thread stayed up.
In both directions sequence 12 was missing and the first sample showing
the new gateway was at about 13.3 seconds. The survivor counted 24
additional requests, 24 replies and no new denials during each observed
window. Both images were rearmed with `lab auto` after their trials.

| Immediate withdrawal | Received | Longest reply gap |
| --- | ---: | ---: |
| MP10 to P4 | 37/38 | 2.060 s |
| P4 to MP10 | 37/38 | 2.016 s |

In a second run in each direction, lower the departing router's Thread
external route preference and Ethernet RIO preference at 12 seconds.
The peer reported the original router at low and its replacement at
medium. The Mac selected the replacement by the 15-second poll in both
runs. Each survivor counted three additional replies before it counted
a new request. Check that both traffic directions have moved before
stopping the old router. After stable probes, paired counter increments,
unchanged roles, partition and locators, the old router received
`lab stop` at about 28 seconds. Clear both overrides and restart the
routing manager after the run.

| Staged withdrawal | Received | Longest reply gap |
| --- | ---: | ---: |
| MP10 to P4 | 50/50 | 1.025 s |
| P4 to MP10 | 50/50 | 1.026 s |

All staged replies arrived in under one second. Each survivor counted
34 additional requests, 37 additional replies and no new denials across
the sampled window. These are single runs. The traces show gateway
selection and traffic deltas without a direct peer route lookup or
independent send timestamps, so they are not a full maintenance replay.
After the trials, all four devices remained on the same partition. Both
gateways advertised medium preference again, reported zero route update
failures and passed the final end-to-end check of five 1,232-byte probes
over the selected gateway. All next-boot settings remained idle.

These are planned withdrawals. A power cut can leave stale routes behind.
The Nexus idle control still lost the first four replies after a ten-second
quiet period at both 1 Hz and 4 Hz.

### Four-board rotation

The [four-board procedure](FAILOVER-PLAN.md#check-all-four-boards-in-both-directions)
ran once per direction with the same four installed applications.
Each trial used two active gateways and a third board as an independent
Thread echo peer. All 36 preflight probes with 1,232-byte payloads returned.
After eight seconds of small probes at 1 Hz the selected router stopped
forwarding while keeping Thread up. The Mac switched to the intended
survivor in all twelve directions. Five trials delivered all 24 replies.
The other seven missed one each (281/288 overall). No received reply
took a second or longer. The longest gap between replies was 2.072 s.

The second rotation lowered both preferences on the departing router
after eight seconds. The first poll showing the new Mac gateway occurred
11.280–12.306 seconds into each trial. Before withdrawal each survivor
showed nine or ten consecutive intervals with one new request, one reply
and no denials. The stop command followed at 24.165–24.254 seconds.
All twelve directions returned 36/36 small probes each (432/432).
The longest gap was 1.016 s and the highest RTT was 54.569 ms.
The steering and immediate trials differed in duration. Each direction
has only one observation per method in this rotation. Neither method
cut power, removed Ethernet or forced a Thread election.

Replaying the two rotations with `handoff_matrix.py --preflight`
matched all 24 full-size captures to the subsequent small probes.
The 36 immediate preflight replies took 422.366–578.033 ms and
the 36 staged preflight replies took 423.024–512.492 ms. As a
negative control, all 552 incorrect file pairings failed, including
200 with matching endpoints. The peer selection rule used S3 in 12
trials, Waveshare in eight and MP10 in four. P4 participated as a
gateway but never as the independent echo peer in these rotations.

The [rotation replay](FAILOVER-PLAN.md#repeat-each-direction-with-the-other-echo-peer)
matched all 24 runner labels, outcomes and restoration records to the
retained logs. The labels give the following coverage. No complete
four-board preferred address snapshot survives from this session.

| Independent peer | Immediate replies | Staged replies | Directions measured per mode |
| --- | ---: | ---: | ---: |
| S3 | 141/144 | 216/216 | 6 |
| Waveshare S3 | 94/96 | 144/144 | 4 |
| MP10 | 46/48 | 72/72 | 2 |
| P4 | No trials | No trials | 0 |

Each mode covered 12 of 24 possible gateway and peer combinations.
The two MP10 observations alone cannot establish a peer-specific
effect. Repeat each direction with both peers on the next candidate.
A host fixture exercised all 24 combinations with synthetic evidence.
The [address snapshot check](docs/handoff-peers.md) also accepted
synthetic console records tied to the eight local baseline and
Backbone TMF ELFs. Both rotation orders replayed with each map.
This verifies build compatibility with the checker. It cannot
supply the missing historical address records.

On December 23 the [rotation collector](tools/handoff_trial.py)
completed 48 simulated handoffs against the factory build identities
and 48 more against the Backbone TMF build identities. Each set covered
both peer choices for each direction in both modes. The consoles,
route lookups, clocks and echo replies were synthetic. A separate
recovery test left S3 forwarding when MP10 could not return and P4
restarted. Failed preference cleanup prevented a successful restoration
marker.

The December 23 follow-up rehearsed the four passes with the
`20cb602` Backbone TMF firmware builds. The collector and replay
checked 24 additional simulated full-size replies after the 48
handoffs, three from each of S3 and Waveshare after every pass.
The tests accepted asymmetric return paths and rejected stale or
missing captures, a changed wired source, a request counted on the
wrong gateway, counter discontinuities and new denials. The
[restoration procedure](FAILOVER-PLAN.md) still needs an isolated
physical run and packet captures.

Emergency recovery now tests the returning pair before retiring each
spare. In an interrupted Waveshare-to-S3 rotation, the simulated
collector restored MP10 and P4 and observed six full-size replies
across two separate checks. With a missing second return path or
gateway change it left Waveshare active. An inconsistent route view,
failed steering, stuck host route, denial, spare transit, late reply
or unresolved preference left both spares active. These are injected
host scenarios. Repeat the interruption on hardware and confirm the
paths independently before crediting recovery.

The [handoff collector](FAILOVER-PLAN.md#repeat-each-direction-with-the-other-echo-peer)
previously stopped the simulated MP10 before rejecting a changed wired
source, stale or overlapping preflight, reset counter or delayed poll.
These now abort before the first event. A rejected Mac route via the
same gateway or an overdue last lookup also kept the final spare active
in recovery tests. The four simulated passes against `d3412e7` build
identities completed 48 handoffs and four restorations. The tap checker
rejected peer-covering routes more specific than /64 that remained live
or reappeared after withdrawal. Ten simulated tap cases passed.

For a historical cross-check, the updated poll and ping checks matched all
24 retained ping streams truncated at eight seconds from the first
inferred send, including the large-probe endpoint and timing checks.
The staged guard accepted the first 22 polls and ping
events before the corresponding 22-second cutoff in all 12 staged
trials. This reconstruction cannot establish what the live process
had read at the decision instant. No new physical rotation ran.

In every immediate trial the survivor counters were still unchanged
at the first poll showing the new gateway. For all seven losses the
first observed traffic followed withdrawal by 2.950–3.005 s and the
survivor counted 13 requests and 13 replies. In the five lossless
trials the corresponding figures were 1.990–2.003 s and 14 of each.
No survivor recorded a denial. In the staged trials the polling
interval across withdrawal lasted 3.467–3.567 s and covered four
requests and four replies each.

In the seven immediate trials where poll 10 first showed the survivor,
sequence 9 was the only missing reply each time. The three trials
switching by poll 8 and two by poll 9 lost none. Both indices start
at zero. The next wired capture should retain packet timestamps and
Ethernet destinations around the withdrawal to distinguish a stale
host gateway from a return-path failure. Poll order alone cannot
distinguish those causes.

Offline replay of those 24 physical trials passed the initial counter
and reply timing checks in both modes. In the five lossless immediate
trials the first survivor poll completed 0.589–0.999 s after the
withdrawal marker. In the seven with loss, conservative lower bounds
were 0.580–0.594 s and upper bounds were 1.953–2.005 s. All seven
windows span one second, so a gateway change after one second remains
unproven. In the 12 lossless staged trials even the lower bounds were
1.090–2.039 s after steering, while the old gateway remained available.
These planned transitions cannot establish a power-loss fallback timer.

The [wired path replay](FAILOVER-PLAN.md#identify-the-gateway-for-each-probe)
tested two synthetic captures with the same Mac log and sequence 9
missing. One sent request 9 to the departing gateway and the other
sent it to the survivor. Both matched the host observations. No tap
capture was available for the original rotations.

Replaying the 24 physical logs showed the survivor counting replies
first in all twelve staged trials. By poll completion the first request
increase followed the first reply increase by 2.828–3.908 seconds.
Seven survivors counted two replies and five counted three before
the first request increase. The adjacent-poll bounds across trials
span 1.829–4.183 seconds, excluding console latency. In all twelve
immediate controls the first increases shared a poll, so their order
is unknown. No survivor counter advanced between the initial poll and
the last pre-event poll. These observations support checking both
directions before shutdown. They do not match requests to replies.

After restoration, the four hosts retained their dataset, distinct
locators and one partition. MP10 and P4 published medium preferences
and five more full-size probes returned. Three health samples on each
host spanned 13 seconds. Only MP10 showed bidirectional IP progress in
both intervals. This was a health check, not an endurance run.

## Offline qualification on 22 December 2026

Two consecutive runs used the same working tree based on `0451f5a` with
local changes. Each host log recorded 154 passing checks. The twelve
W5500 build records matched across runs, covering factory, dual-slot,
SRP and mDNS on S3, C3 and Waveshare S3/H2. Rechecking each report
verified all fourteen command logs and all twelve sets of artifacts.
These were incremental builds. Repeat on a clean candidate before paired
hardware tests or OTA preflight.

An earlier OTA layout fixture omitted the FreeRTOS core count. After the
fixture was corrected, all 14 layout tests and 25 board-verifier tests
passed. Host fault injection covered loss of the OpenThread lock during
startup and a trial deadline crossing during timer shutdown. Physical
watchdog resets, rollback and sustained operation remain open.

Outside the matrix, the P4 factory build passed and the existing MP10
image passed a separate artifact check. A [simulated P4 USB test](tests/p4_recovery.sh)
confirmed that an explicit CDC reopen discarded stale receive bytes and
that exhausting retries halted the transport. Automatic Spinel recovery,
physical hotplug and resumed peer traffic still need verification.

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
image checks only. The runner now reopens every image set and checks
the logged ELF identities before writing a report. A mismatch leaves
the command logs for diagnosis. The report checks tracked edits and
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

### December 21 evening integration

The local host suite passed after adding the asymmetric return-path
[replay option](FAILOVER-PLAN.md#separate-gateway-selection-from-survivor-traffic),
gateway election weight checks and MP10 compilation database checks.
An earlier check used cached W5500 and MP10 artifacts. The subsequent
offline qualification rebuilt the twelve W5500 profiles from a working
tree based on `0451f5a` with local changes. The host log recorded 144
passing checks, including simulated reverse discovery and bidirectional
multicast. All fourteen log hashes and twelve image records matched
on recheck. Each image linked without the vendor border-router archive
and preserved the `br_lab` partition. MP10 and P4 were outside this run.

A second run after moving the checkout and log checks after final image
inspection passed 145 host checks. All twelve build records matched the
earlier run. Both reports describe local changes and cannot serve as
clean baselines for paired-router or OTA preflight. Neither run used
hardware.

## Follow-up after the December 22 checks

- Keep the upstream SRP assertions enabled. Offline replay of two
  `DelayedCallback` failures found initial client delays exceeding the
  1,000 ms wait by 97 and 157 ms. An older failure lacked the draw.
  Both December 22 runs passed the simulation and analyzer tests.
  The intermittent failure remains unresolved. On the next failure,
  preserve the trace and distinguish the initial timer from a retry
  after a response timeout.
- The offline tests cover stale gateway permissions, queued advertisements
  across detach and multicast listener recovery. Check these on the
  isolated bench before claiming physical recovery. Live multicast
  forwarding and Matter commissioning remain open.

The [MP10 reset trials](docs/mp10.md#election-preference-retest) left
the initial handoff delay unresolved. For the next isolated bench run,
record route lifetimes, both forwarding directions and the gateway's
neighbor state before attributing the delay to Thread. Retain strict
replay as the default and report asymmetric trials separately.

On a Thread partition change, the gateway now restores its managed
leader weight from 66 to 65 in the OpenThread callback. Previously,
another election could sample 66 before the next worker poll. This
change affects future elections only. OpenThread has already chosen
the new partition's weight by the time it calls the gateway.

All five [host worker profiles](tests/infra.c) passed under ASan and
UBSan. A router that changed partitions regained 66 after three seconds
of stable neighbor observations and successful route installation.
An operator override of 68 survived the change. Direct promotion to
leader preserved the existing five-second grace period. The
[policy tests](tests/policy.c) also passed. The timing and effect on
subsequent elections still need verification on hardware.

Candidate `087fa79` also releases the preference if promotion retains
the partition ID. A repeated role notification left the live hold
token and deadline unchanged in all five host profiles. The lwIP
ingress hook now requires the full IPv6 header in the first buffer
before recording a UDP return path or queuing echo during election.
Host tests rejected a split at byte 39 and retained a full-size echo
split at byte 40. Incremental Backbone TMF builds passed the fleet
checks for S3, Waveshare, MP10 and P4. None was installed during
the endurance run.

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

An [automatic leader-loss replay](FAILOVER-PLAN.md#automatic-routing-during-simulated-leader-loss)
measured a 42.649 s gap between leader promotion and route publication
with the stock OpenThread notifier. With simulated wired traffic and
the firmware lwIP queue, the first reply reached Ethernet at 173.002 s
after the cut. An isolated notifier experiment reduced that to 131.230 s.
The change is confined to Nexus. The [100-seed comparison](FAILOVER-PLAN.md#varying-the-cut-time)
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

## Further checks on 22 December 2026

The four endurance boards completed the first five hours of the 48-hour
run with 2,400 wired and 1,200 mesh replies. P4 forwarded all observed
wired requests and MP10 all replies. Seven wired replies took at least
one second. The replay reported no health issues at that checkpoint.
The soak remains provisional and the installed images predate Spinel
counter coverage. Neither endurance duration has qualified yet.

[Cancellation replay](FAILOVER-PLAN.md#replay-a-cancelled-demotion)
now checks all twelve directed board pairs using synthetic evidence.
It requires the stale peer to catch up after both preference overrides
clear and verifies two fresh survivor probes. Physical cancellation
and silent loss remain separate bench trials.

With both services on Ethernet and no local match, the stock DNS-SD
responder returned one name across 100 simulated seeds. The revised
responder found both names in all 100. A subsequent application query
of the same type no longer takes over a pending native browse. The
500 ms collection window can still miss late announcements.
The physical discovery and router advertisement checkers now reject
observations that combine traffic across VLANs.

The virtual sleepy light missed a Check-In at the simulated five-minute
grant expiry on both gateways. It stayed off after renewal until a new
Check-In and then switched on once. Only firmware clocks advanced to
the expiry boundary. Physical wake timing remains unmeasured.

A [command replay](docs/matter-controller.md#match-commands-to-the-wired-path)
matched ten virtual Matter operations on two lights to synthetic Ethernet
frames. Six covered pairing and On/Off transitions. Four more exercised
the retained fabric. The simulated capture passed only in IPC test mode.
The physical checker requires the UDP adapter and a separate wired trace.
Physical commissioning and actuation remain open.

### Recovery checks

The four Backbone TMF images passed the build-only fleet check. A live
preflight now requires a fresh transmit-power read on every radio and
clean USB counters on the P4. Both P4 recovery layouts built successfully.
Nine synthetic [USB recovery tests](tests/usb_trial.py) exercised boot
continuity, retry timing and post-recovery transit. The [physical replay
procedure](experiments/p4-router/README.md#verify-a-single-live-usb-recovery)
still needs a real disconnect and fresh peer traffic after the soak.

### Independent OTA builds

The clean 12-build matrices at `e547315` and `2b678fb` passed host tests
and retained artifact and log checks. Comparing their OTA builds exposed
a bootloader timestamp difference on S3, C3 and Waveshare. The exact
hash check rejected those comparisons. Neither previous matrix proves
compatibility with the new timestamp-free baseline.

On December 23 the [paired preflight](FAILOVER-PLAN.md#check-both-router-identities)
replayed all twelve board-pair and profile combinations with retained
`e547315` application binaries and synthetic status. The checker now
requires the router identity line when the verified application includes
it. Omitting both lines could previously bypass the partition and
locator checks. This UART matrix excludes MP10 and P4.

At `42a04a8`, two separate clean builds of each OTA profile produced
identical bootloaders, partition tables and initial OTA data within
each pair. The table gives SHA-256 prefixes. The retained reports have
the full hashes. These are OTA-only builds, separate from the two
earlier matrices.

| Profile | Bootloader | Application ELF A | Application ELF B |
| --- | --- | --- | --- |
| S3 | `78629e3a9ebab3dd` | `d60f7a471b7f8b30` | `c6edd4f6e5b839d9` |
| C3 | `74c0012be019ec65` | `7dc9f7429b11f6ee` | `1dab0a51783d86c5` |
| Waveshare S3 | `f56ef2ff06eb3a88` | `53ca620ffa563c36` | `96d1b2a1a1bf4db3` |
| MP10 | `f56ef2ff06eb3a88` | `2c68f4c06723a532` | `50e7449847af1524` |
| P4 | `d9d3850a58374ff4` | `3b1af3464fea4c71` | `43964451232193b0` |
| P4 with USB recovery | `d9d3850a58374ff4` | `2b0f29cce89a8d46` | `31de10c9b32770a5` |

The [preflight](tools/ota_preflight.py) selected the opposite slot in
24 offline checks covering A to B and B to A from each possible running
slot. The images were real builds and the running-slot records were
synthetic. No board was updated. Hardware rollback, dataset retention
and recovery of commissioned devices remain open.

### Four-board candidate on 22 December 2026

The [clean fleet qualification](README.md#four-board-backbone-tmf-preflight)
at `dab72c1` passed the host suite, all four builds and the independent
retained-file check. This is a factory-layout Backbone TMF candidate.
Use the matching checkout for further evidence. These SHA-256 prefixes
identify the builds separately from the installed endurance firmware.

| Board | Application ELF | Flash application |
| --- | --- | --- |
| S3 | `f1599c0753e59f54` | `6549b29e686a4c40` |
| Waveshare S3 | `085d48d10391d69f` | `8f742b714a451ee5` |
| MP10 | `974f880d1a0b9b31` | `cc7943ad1231b934` |
| P4 | `a1397ebb591d8d3d` | `70eca01b73b0c68d` |

Synthetic registration and attachment excerpts using these four ELFs
passed. A P4 USB error and a publisher selecting the wrong SRP port
were rejected independently. The [physical publisher checks](docs/srp.md#four-board-split-registration-trial)
still need real captures. The virtual Matter controller also reached
a nested light on endpoint 2 and rejected the parent and an absent
endpoint. Physical commissioning remains open.

At the six-hour checkpoint the original four-board soak returned
2,880 wired and 1,440 mesh replies. P4 forwarded the wired requests and
MP10 the replies. Eight wired replies took at least one second, six on
the Waveshare 1,232-byte workload and two on S3 with 8-byte payloads.
One mesh reply took 1,010 ms. No health issue was reported. These
interim results do not establish either endurance duration.

The [passive observer](tools/watch_soak.py) read 75 physical samples
through 6 hours 10 minutes with no health flags. It will check continuity
across the transition once the seven-day run records its first complete
five-minute interval. Only a successful replay of both completed runs
qualifies the paired result. The installed firmware predates the
four-board Backbone TMF candidate.

### Recovery changes at `75ac890`

The cancellation regression reproduced a restart before Ethernet STOP
delivery with the new wait removed. The firmware now waits for the
matching driver event after the SDK netif handler. The simulated final
permitted callback released the driver. A later callback left routing
blocked until reboot. Physical cancellation with an immediate retry
still needs a new interface index and fresh traffic verified on the bench.

The UART failure handler uses zero-wait USB Serial JTAG writes so a
blocked console cannot postpone the restart decision. The host tests
exercised busy and absent consoles, a drain timeout and a pending OTA
image without restart permission. For P4, a simulated USB fault after
missed lock samples previously started a second 900-second interval.
Both recovery profiles now keep the first deadline until a healthy
sample, including a recovery one millisecond before expiry.

Clean recovery builds passed offline verification. The ELF prefixes
below identify the new artifacts. The live endurance bench still runs
the earlier factory images.

| Profile | ELF SHA-256 prefix | Application bytes |
| --- | --- | ---: |
| S3 OTA | `9b3c8f0c65f50928` | 992,160 |
| Waveshare S3 OTA | `7e4a98c0fae69600` | 992,176 |
| C3 OTA | `94bd44b7c4ec6247` | 1,074,736 |
| MP10 OTA | `e951286defd5b1e9` | 997,440 |
| P4 OTA | `a9c5514b5ac6f013` | 1,165,904 |
| P4 USB recovery | `372c6211d9d45109` | 1,155,536 |
| P4 OTA with USB recovery | `46c642713ced28a3` | 1,169,824 |

The first fleet qualification stopped in the upstream simulated
`TestSrpAdvProxyReplacedEntries` advertisement count check. The
retained INFO trace recorded a 1,030 ms initial delay, a timeout at
24.830 s and a 485 ms retry delay. The scheduled retry at 25.315 s
fell 115 ms after the 25.200 s check. The assertion remains enabled.
The unchanged host suite passed on the next run. All four clean
Backbone TMF builds passed the artifact and log recheck on December 23.

| Backbone TMF | ELF SHA-256 prefix | Application bytes |
| --- | --- | ---: |
| S3 | `873ae77e23ca7baa` | 1,106,896 |
| Waveshare S3 | `a1d0bc76da0c9e6d` | 1,106,928 |
| MP10 | `d0178cd6f54de276` | 1,112,304 |
| P4 | `97f33d656fd061d6` | 1,304,112 |

Synthetic attachment, split registration and sleepy child migration
passed against these ELFs. The replay rejected a USB error and a wrong
SRP port. For the MP10 and two P4 OTA profiles, the app-only preflight
matched both retained `42a04a8` baselines. All 12 synthetic valid-slot
cases selected the other slot and all 12 pending cases were rejected.
No physical rollback or recovery was attempted.

Through 7 hours 5 minutes the original physical soak recorded 3,400
wired and 1,700 mesh replies with no health flags. Eight wired replies
took at least one second. All three interim timeout notices were
followed by replies. These observations do not cover the new firmware
or complete the required durations.

The first progress read during sample 85 saw the board logs advance
before the timeline marker. A second read after the marker passed.
The [progress checker](docs/health.md) now supports `--wait-sample` to
repeat validation once after a new complete sample. Final acceptance
still requires all records from both completed runs.

## Recovery and evidence checks on December 23

The host run covering the changes through `40ff6a9` passed. The
boot worker can retry a transient Ethernet start twice after confirmed
teardown and fresh Thread checks. A gateway earns the higher election
weight only after installing usable routes. Host tests injected failed
address validation, startup cancellation and unsuccessful teardown.
The P4 replay used a simulated CDC device and the pinned Spinel driver.
With a second USB disconnect during restoration the unguarded driver
exited. The guarded transport handed the fault to its supervisor and
retained hardware fallback for a failed software reset.

All four clean Backbone TMF factory builds at `40ff6a9` passed the
retained artifact and log checks. Both the original replay and the
one at `cb5085c` passed with synthetic registration, 48 DNS queries
and two simulated LAN captures.

| Factory profile | ELF SHA-256 prefix | Application bytes |
| --- | --- | ---: |
| S3 | `c1ad48f0653f5d2e` | 1,107,200 |
| Waveshare S3 | `cd97f06a9561c503` | 1,107,216 |
| MP10 | `667f513a2a27d212` | 1,112,624 |
| P4 | `bb783bc58b1a09ce` | 1,304,432 |

At `3185c3c`, 30 host trial scenarios and 240 simulated boot selections
passed. The SDK alone accepted an unconfirmed alternate. In 36 cases
with an injected NEW or pending alternate, the application left both
metadata sectors unchanged on failure and requested no reset. The timer
callback still relies on the fallback verified at startup. The OTA build
check also rejects direct console logging from the SDK rollback object.

The clean OTA builds from `3185c3c` matched the bootloader and
partition table in both retained baselines for each profile. Synthetic
running-slot records selected the inactive slot in all 12 confirmed
cases and failed preflight in all 12 pending cases. No device was flashed.

| OTA profile | ELF SHA-256 prefix | Application bytes |
| --- | --- | ---: |
| MP10 | `45e2da5d0ead4a98` | 996,992 |
| P4 | `dab5cfec644ce64e` | 1,165,360 |
| P4 with USB recovery | `6acc16e0f95701fb` | 1,168,528 |

The offline Matter.js test passed six initial operations and four
follow-up operations. Eleven additional negative cases covered missing,
short or misordered encrypted traffic. Public packet headers alone
cannot establish an authenticated command or a physical state change.

At `1d9fb66` the stricter routed endpoint checks accepted the original
24 four-board handoff captures. The staged trials returned 432/432
probes and the immediate trials returned 281/288. The same check
accepted the installed fleet's first 7 hours 30 minutes of soak data,
with 3,600 wired and 1,800 mesh replies and no health flags. These
captures predate the recovery changes. Physical trials on the new
firmware, discovery across links, real Matter devices and completion
of both endurance periods remain open.

## Locating handoff loss on December 23

In the original immediate rotation the seven trials with a missing
reply each recorded 13 additional requests and 13 additional replies
on the survivor. The other five recorded 14 of each. No trial added a
denial there. These are poll-window totals. They cannot identify the
path taken by the lost probe. The [radio-only sweep](FAILOVER-PLAN.md#reproduce-loss-on-either-leg-in-nexus)
reproduced both a request dropped before peer receipt and a reply sent
through the disabled gateway. Staged demotion delivered all 2,400
simulated echoes.

The [peer trace and withdrawal checks](FAILOVER-PLAN.md#correlate-the-independent-thread-peer)
are available for the next rotation. Four lwIP host profiles distinguished
input, checksum failure, output success and output failure. Five host
worker profiles exercised withdrawal handling, including queue failure
and stale callbacks. Incremental Backbone TMF builds with firmware from
`0f1c4fe` passed verification. ELF SHA-256 prefixes are
`283db2b9acc9a352` (S3), `a5ea39c7a80ad9de` (Waveshare),
`fa26e3c8a0413f97` (MP10) and `45c318923642490c` (P4).

The installed images stayed unchanged. Through 7 hours 40 minutes the
ongoing physical soak recorded 3,680 wired and 1,840 mesh replies with
no health flags. The new trace has no physical capture yet.

## Cold discovery and Matter continuity on December 23

A sleepy virtual light retained its client registration but lost its
controller address. The next wake failed to deliver a Check-In. In a
separate [LocalOnly replay](docs/matter-controller.md#publish-a-controller-for-a-cold-check-in),
the light's registration supplied the operational name. A test resolver
read the port, target and IPv6 address from macOS DNS-SD and populated
the simulated light's cache. A fresh wake delivered one accepted Check-In
and exactly one requested state change. The independent observer saw
the service and subtype PTRs, SRV, TXT and AAAA added and removed.
The publisher defaults to off. Physical wired publication, Thread DNS
resolution by the device and real wake behavior are unverified.

The earlier watch accepted a gap between CASE sessions while both
subscription flags stayed active. The regression now rejects that gap.
The controller and tap replay passed with virtual lights over simulated
split, survivor and restored paths, including one matching retry from
each light. Six Nexus group trials across radio-only and TREL-enabled
builds delivered On before primary loss and Off after takeover.

Four pending [Thread browse requests](docs/discovery-trial.md#updates-while-a-lan-browse-is-pending)
reproduced a stale port and TXT paired with a new IPv6 address on the
stock responder. The split responder returned the new tuple, suppressed
withdrawn and expired entries and kept the unchanged partial service.
A pending lookup occupies one of four slots until completion or timeout.
Incremental Backbone TMF images with the `484fcb9` discovery changes
passed local verification. None is installed on the endurance fleet.

| Board | ELF SHA-256 prefix | Application bytes |
| --- | --- | ---: |
| S3 | `a2c81aacb2610511` | 1,109,888 |
| Waveshare S3 | `23fe62b4a8946af8` | 1,109,920 |
| MP10 | `4503bb040d4bb5a3` | 1,115,328 |
| P4 | `f1fcda6d74e5dc2d` | 1,307,456 |

## Direct Matter discovery and recovery on December 23

The [direct lookup test](docs/discovery-trial.md#direct-matter-resolution)
reproduced stale answers without a preceding browse. Four concurrent
lookups returned the old port with a late address after an update or
withdrawal. The adapter at `579b058` rechecked the cache and returned
the new service or no service respectively. Direct and browse requests
each have four slots. Both stock and adapted proxies also resolved a
cold operational service with the controller's empty TXT format and
fabric subtype and detected its withdrawal in native simulation.

The [combined replay](docs/matter-controller.md#firmware-handoff-replay)
cleared the simulated light's controller address twice. On each path
the first wake produced no Check-In. A simulated Thread query resolved
the macOS LocalOnly advertisement and a new wake enabled On through
the survivor, then Off through the restored router. The fixture supplied
the DNS result to the light and selected the paths explicitly.
No board or physical light took part in this replay.

The December 23 [controller](docs/matter-controller.md) follow-up
rechecks the wired path after pairing input, at commissioning and
actuation, and before each enrollment write. All 69 controller unit
tests passed, including interruptions at nine group writes. File
and pipe input with simulated address loss stopped before controller
storage initialization. A stalled pipe left the watchdog responsive.
The preparation and transit suites passed with virtual lights,
including retained group control across renumbering, interrupted
promotion recovery, symmetric and split return paths, expired grants
and cold controller rediscovery. Real commissioning, physical
actuation and independent path capture remain open.

The following incremental Backbone TMF builds include the direct lookup
fix and passed local verification. The endurance boards still run
`5c76c9d`. Through sample 95 (7 h 55 min) the physical run recorded
3,800 wired and 1,900 mesh replies, three interim wired timeouts, eight
wired replies taking at least a second and no reported health issues.
This is a progress sample. The endurance acceptance period remains open.

| Board | ELF SHA-256 prefix | Application bytes |
| --- | --- | ---: |
| S3 | `41f6e39ed7aa2a26` | 1,110,016 |
| Waveshare S3 | `727d6ec01b6495e1` | 1,110,048 |
| MP10 | `6d70b6a203689029` | 1,115,424 |
| P4 | `79a52d5ef5d4eaf9` | 1,307,664 |

## Withdrawal timing and endurance on December 23

The [radio-only comparison](FAILOVER-PLAN.md#full-size-probes-and-shutdown-during-a-reply)
covered 22 conditions across 100 seeds each. The host chose a gateway
explicitly. Under immediate withdrawal, sending sequence 9 to the stopped
gateway lost that reply at both sizes on all 100 seeds. Sending it to the
survivor lost eight short replies and no full-size replies. With staged
demotion, both sizes delivered every reply. The same tap reader used for
bench captures rejected tied timestamps and identified an unanswered
survivor request 1 ms after a simulated withdrawal. The original seven
physical losses remain unattributed.

In [1,200 matched stop simulations](FAILOVER-PLAN.md#matched-stop-and-rollback-controls),
switching wired ingress three probes early without demotion increased
short-reply losses from 8 to 62 per 100 stops. Keeping both gateways
active or confirming demotion before stopping delivered every reply.
Separate Thread-only power cuts still lost replies in every trial when
the peer had yet to confirm demotion. Firmware policy remains unchanged.

At `a032c67` the local withdrawal check requires an all-nodes RA
that invalidates the favored OMR when one exists. The
[tap check](FAILOVER-PLAN.md#locate-the-withdrawal-in-the-echo-capture)
independently requires prior publication and withdrawal of the peer's
exact /64. Five sanitizer profiles and four incremental Backbone TMF
builds passed. The retained build check used synthetic registration,
48 synthetic DNS queries and two synthetic captures. The earlier clean
qualification at `2ac5dbc` predates the current withdrawal and direct
lookup fixes.

| Board | ELF SHA-256 prefix | Application bytes |
| --- | --- | ---: |
| S3 | `3e41a0746289e321` | 1,110,336 |
| Waveshare S3 | `2dcebba7c6cc256d` | 1,110,368 |
| MP10 | `971e90f5e6fa4dea` | 1,115,584 |
| P4 | `d03e281bd050d099` | 1,307,936 |

The unchanged physical fleet reached 8 h 05 min with 3,880 wired
and 1,940 mesh replies. The progress reader initially rejected round
965. Both full-size wired replies and the reported minimum, average
and maximum were 426.116 ms. macOS printed `nan` for the spread.
The [soak verifier](docs/health.md#mixed-traffic-replay) now reports this
condition explicitly and still requires both replies. Replay found
three interim wired timeouts, eight wired replies of at least one second
and no health flags. This is an interim result only.

### Physical soak loss and diagnostic replay

At 01:30 PST on December 23 the MP10 CLI reported one echo sent to P4
and zero received in round 981. The opposite direction and both wired
pairs succeeded. Samples 98–99 bracketed the event. P4 counted 40 wired
requests and MP10 counted 40 wired replies in that interval. Neither
gateway recorded a denial. The installed images lack the MAC and radio
counter detail needed to locate this timeout.

Through sample 100 (8 h 20 min), 4,000 of 4,000 wired and 1,999 of 2,000
mesh probes returned with no fleet health flags. **This attempt failed
the zero-loss requirement.** Preserve the failed run. Only the standalone
[diagnostic replay](docs/health.md#mixed-traffic-replay) accepts matching
CLI and timeline timeout records for analysis. A fresh 48-hour run must
pass before the seven-day stage.

### Retry monitoring and transient topology checks

Through sample 110 (9 h 10 min), all 4,400 wired probes and 2,199 of
2,200 mesh probes returned. The only loss remained round 981. No fleet
health issue appeared under the stricter steady-state replay. The lowest
observed board uptime offset from elapsed UTC was −1.095207 s on P4.
The first sample closed 4.224070 s into its slot. The range across
all 111 samples was 4.183147–4.469452 s. Whole-second board timestamps
and serial latency limit any projection of the final span.

The [file observer](docs/health.md#mixed-traffic-replay) recorded a
diagnostic checkpoint for the failed attempt. A fresh 48-hour run
is queued only if the remaining probes and health checks are clean
and the duration and launch guards pass. A seven-day workload depends
on successful validation of that fresh run. None of the failed
attempt's elapsed time counts toward the new pair.

A separate synthetic replay exercised the failed 48 hours, a clean
retry and the full week. The observer kept the failure separate and
matched the paired validator's final result. Injecting a detach and
rejoin between steady stages failed the combined health check even
when the next sampled role, router locator and partition were unchanged.

### Simulated drops and recovery checks

The [departing gateway trace](FAILOVER-PLAN.md#trace-replies-rejected-on-the-departing-gateway)
in `8e758bd` identified sequence 9 on all 83 return losses across 3,300
full-size timing trials. In 40 cases the request entered the departing
gateway and in 43 it entered the survivor. The other 3,217 masks were
empty, including all 1,100 staged trials. The simulated lwIP observation
differed from the Nexus rejection time by less than 1 ms in every loss.
This cannot explain a gateway-to-gateway timeout during steady operation.

Clean OTA builds passed for P4 standard and USB recovery at `e591593`
and for MP10 at `0f8a5ca` with the UART compatibility callback.
They predate the new drop trace. Simulated USB startup disconnects now
park the owner during a property write or read. The USB recovery build at that revision still exited on a silent
property read with CDC open. Incompatible
UART radio and missing-reset records are distinguished before accepting
recovery evidence. Physical fault injection and rollback remain open.

The incremental Backbone TMF images below include the stop and trace
hooks from `499348d`. All four passed local verification. Replay used
synthetic registration records, 48 DNS queries and two simulated LAN
captures. The physical boards continue to run `5c76c9d`.

| Board | ELF SHA-256 prefix | Application bytes |
| --- | --- | ---: |
| S3 | `3ba51e8b9ace47e4` | 1,111,776 |
| Waveshare S3 | `da1cf6325d457a98` | 1,111,792 |
| MP10 | `e5af8cb52ef07b09` | 1,117,088 |
| P4 | `0e22d93643d99b46` | 1,309,552 |

### Startup supervision and replay on December 23

The firmware change in `8373b0b` handles two earlier Spinel failures.
After a valid reset, a simulated radio either withheld its protocol reply
or reported an incompatible version. The pinned driver exited with codes
1 and 3 in the controls. The P4 recovery builds parked under supervision.
The UART fixture waited 30 simulated seconds before restart and parked
during pending OTA validation. These tests do not establish physical
radio recovery. The following incremental builds passed verification.

| Profile | ELF SHA-256 prefix | Application bytes |
| --- | --- | ---: |
| S3 Backbone TMF | `36f049c7aebdf54a` | 1,111,936 |
| Waveshare Backbone TMF | `8c5195fb03b7bbce` | 1,111,952 |
| MP10 Backbone TMF | `8331f7a6bd010bc4` | 1,117,248 |
| P4 Backbone TMF | `973531cdd58d62a2` | 1,309,552 |
| C3 OTA | `082ea722cf8f6b72` | 1,078,992 |
| MP10 OTA | `e61b4c7d0eb4451c` | 1,001,136 |
| P4 USB recovery | `a1716141b49f9486` | 1,159,952 |
| P4 OTA recovery | `1ae775dce730d147` | 1,173,360 |

Physical sample 102 at 8 h 30 min on the original fleet showed 4,080
wired replies and 2,039 of 2,040 mesh replies. In round 981 the P4
to MP10 echo returned in 36 ms after the MP10 timeout. All four IP
error deltas were zero between samples 98 and 99. Unknown MAC and radio
deltas remain unavailable. This attempt still fails the zero-loss gate.

The discovery replay now checks each live browse independently.
[Paired Matter replay](docs/matter-controller.md#match-commands-to-the-wired-path)
can compare individual encrypted payloads across the initial and recovery
captures. Virtual devices and synthetic Ethernet framing exercised the
checks. Physical commissioning and state changes remain unverified.

### Neighbor Discovery during session changes

Host tests reproduced a queued positive advertisement surviving a dataset
change and return while Ethernet stayed connected. They also exposed a
send before partition requalification and a queued receive after a
disconnect during the OpenThread interface callback. Changes `fa68df2`
and `0ec30fa` check both the session and link generation. Intentional
withdrawals still work. All five worker sanitizer profiles passed.

These incremental Backbone TMF builds include both changes. All four
passed local image verification and the synthetic split discovery replay.
The physical soak continues on `5c76c9d`. Through 8 h 35 min it recorded
4,120 of 4,120 wired replies and 2,059 of 2,060 mesh replies. The one
loss in round 981 remains unexplained.

| Board | ELF SHA-256 prefix | Application bytes |
| --- | --- | ---: |
| S3 | `0feca2a5730ef174` | 1,112,032 |
| Waveshare S3 | `6fe95b1ab653b77b` | 1,112,048 |
| MP10 | `75b10d3464ab846f` | 1,117,344 |
| P4 | `aa600003cdb682b9` | 1,309,648 |

### Discovery under cable loss and recovery checks

In [400 simulated cable cuts](docs/srp.md#cable-loss-with-shared-and-changing-prefixes)
the shared-prefix trials kept discovery available. In the 200 prefix
changes both servers withdrew within 200 ms. The warm browser retained
stale records for about 172 seconds. Explicitly starting discovery on
the survivor restored the service with the new address in 1.2–14.0 s.
The `require` mode needs manual restart. The physical test
must distinguish a cached result from a fresh publication.

The pinned lwIP host test reproduced an old AAAA reaching a replacement
mDNS socket after a full mailbox deferred multicast loopback. The fix
in `36eafd5` passed the sanitizer test. Incremental Backbone TMF images
passed verification and synthetic discovery and cold-start replay.
The recovery checker now rejects two apparent echo pairs accompanied
by flat Thread traffic counters. These images have not been flashed.

| Board | ELF SHA-256 prefix | Application bytes |
| --- | --- | ---: |
| S3 | `0e0057ec0e24838c` | 1,112,032 |
| Waveshare S3 | `7cbd48b469402023` | 1,112,048 |
| MP10 | `473ea73a6a142964` | 1,117,360 |
| P4 | `b04c96ef22303c82` | 1,309,648 |

### Opt-in discovery recovery on the survivor

The [follow experiment](docs/srp.md#follow-a-replacement-thread-prefix)
at `33db5dc` makes one fresh start attempt after a direct OMR change
and three seconds of stable observations. It requires a healthy previous
socket and the same Ethernet link, /64 and routing session. Worker tests
covered explicit cancellation, a second change, takeover by another
controller, loss of the neighbor, local disconnect and a failed restart.
The existing `on` and `require` modes still stay off after renumbering.

In 200 Nexus runs modeling this restart at 3.1 s after the cut, the
warm browser kept OLD for another 1.968–13.908 s before switching to
NEW. Fresh resolution after convergence, Thread UDP and withdrawal
passed. These timings model the restart decision separately from the
firmware worker. Hardware timing and application recovery remain open.

All four incremental Backbone TMF builds include the follow command and
status line. Image checks, synthetic cold starts and split discovery
replay passed. The physical fleet still runs `5c76c9d`. At 8 h 45 min
all 4,200 wired probes and 2,099 of 2,100 mesh probes had returned.
The round 981 timeout still disqualifies the run.

| Board | ELF SHA-256 prefix | Application bytes |
| --- | --- | ---: |
| S3 | `f8385bf6c694ec54` | 1,113,056 |
| Waveshare S3 | `1d1c00444c272e07` | 1,113,072 |
| MP10 | `35ea06fb3458ebe2` | 1,118,400 |
| P4 | `cee65615c1e9d645` | 1,310,944 |

### Discovery recovery integration

The firmware and Nexus now use the [same recovery decision](main/discovery_follow.h).
All ten SRP scenarios passed 100 seeds in each of two builds. In the
200 rapid restart runs the decision requested restart after six 500 ms
checks. The stale address interval remained 1.968–13.908 s after
restart. Nexus supplies the transport and assumes a healthy survivor
socket. The separate native adapter test injected the change with a
live registration, stopped both services and verified an empty server
on restart before registering a fresh service.

The following incremental Backbone TMF images include `8a84368` and
passed `tools/verify.py --require-follow` and synthetic status, cold
start and split discovery replay. The [follow trial](docs/follow-trial.md)
correlates console and multicast captures. It still needs physical
evidence from the survivor and an independent Ethernet tap.

| Board | ELF SHA-256 prefix | Application bytes |
| --- | --- | ---: |
| S3 | `c17c7d5a1394cde4` | 1,113,280 |
| Waveshare S3 | `5f6cdd624df33d3b` | 1,113,296 |
| MP10 | `efe24c73b8bc0a6f` | 1,118,544 |
| P4 | `16a659501a453a04` | 1,311,136 |

### Retained Matter control across a prefix change

The [controller migration](docs/matter-controller.md#move-both-commissioned-lights-to-a-new-thread-prefix)
checks both commissioned identities on a private copy before replacing
the active store. In separate Matter.js trials on December 23, both
virtual lights responded to fresh controller processes on a new /64,
a long-idle light completed two Check-Ins with its existing registration,
and both group members accepted multicast On/Off without re-enrollment.
Replay matched the original six commands and four subsequent controls
using the actual IPC datagrams with synthetic Ethernet paths. Interrupting
each of the eleven promotion renames left the workspace blocked and the
original files recoverable in the test fixture.

The [offline repair](docs/matter-controller.md#finish-an-interrupted-promotion)
then completed all eleven grouped and seven ungrouped interruption
points in separate processes. It also completed both journaled cases
before the first move and a second interruption during repair. An isolated Matter.js trial interrupted promotion after
installing the new SDK store. The controller rejected a group command
while the files were mixed. After repair both virtual lights subscribed
on the original fabric and accepted multicast On and Off without new
enrollment. These controlled exits released the workspace lock. After
SIGKILL of a separate test child the repair command refused to bypass
the surviving lock and left the mixed workspace unchanged. Recovery
from a hard power cut and physical light recovery remain unverified.

The [host forwarding test](docs/matter-controller.md#firmware-handoff-replay)
then routed the virtual exchanges through two lwIP processes. With A
disconnected, B rejected the old addresses and blocked the new ones
until an explicit grant. Both lights then accepted fresh commands through
B. A separate 264-datagram policy test included a return to the original
prefix in the same session. The old grant request stayed invalid even
though both addresses matched again.

The hardware trial still needs
two physical lights, observed state changes, an independent capture
and verified routes through the surviving border router.

### Four-board latency through sample 106

In 8 h 50 min the collector received 4,240 of 4,240 wired replies and
2,119 of 2,120 mesh replies. The [payload order breakdown](docs/health.md#mixed-traffic-replay)
shows eight slow wired rounds among the 530 with the small payload on S3
and the large payload on Waveshare. None of the 530 rounds in the reverse
order had a wired RTT of one second or more. Neither the single slow mesh
reply nor the round 981 timeout occurred in a slow wired round. The
alternating schedule confounds device, timing and packet size. This
observation does not explain the loss or qualify the run.

### Prefix replacement and recovery on December 23

In a host replay, four queued echo requests for a previous OMR filled
the election queue. All four requests for its replacement were refused.
With firmware through `1e6be62`, all four transit profiles cancelled the
old batch and delivered all four new requests with one hop decrement.
Changing either /64 and then changing it back did not revive a batch.
All five worker profiles preserved the election window during tentative
Ethernet address replacement and cancelled it on a duplicate. The
reproduction on the previous implementation ended the hold too early.

Missing OpenThread access forced fresh automatic partition qualification.
The manual worker retained a pending duplicate result across missed
samples and discarded it on a session change. Ordinary echo can continue
until manual withdrawal completes. The OTA boot check rejected conflicting
commissioning reads. A persistent read failure can still look like absence.

The [native discovery simulation](docs/srp.md#native-mdns-simulation)
passed 500 repeated pending-update runs. The client retried without a
manual restart. Fresh answers contained the new port and TXT for the
original instance. The injected transition did not change the real
prefix. The virtual Matter transit suite also passed group control,
renumbering, subscriptions, sleepy-device recovery and controller lookup.

The following local incremental builds passed verification. ELF hashes,
application sizes and binary hashes matched the files. The P4 rows use
refreshed project copies checked against the checkout. An initial direct
CMake rebuild had reused stale P4 sources. The OTA qualification runner now
checks both the copied inputs and the build's project path. The four-board
rotation replay used local ELF identities with synthetic peer records.

| Build directory | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| `build-btmf-mp10` | 1119040 | `821221a1088d72cb00b28225e0379e060b0b605e00408a440fbf7e1db186ff6e` |
| `build-btmf-s3` | 1113776 | `31df5d9613f67d2ff1f61f6e80024cd27a8ab25585b3e60ba09b2eee7d2173b3` |
| `build-btmf-waveshare` | 1113792 | `5ef6b80cc33b55b87a36c149a3b517a50be13c1f2b90c064e742ef8b114dea96` |
| `build-ota-mp10` | 1001712 | `fffacb3e17f2f7635408aea83808a9b6eea076c805ae391898659646cc229793` |
| `build-ota-s3` | 996304 | `dc1fe1542041e9e95190d129e876179fc2451eec710856af73486d88073bad7d` |
| `build-ota-waveshare` | 996320 | `83c687540681bc1026615fe59aa0b29c1d45f3c3941cd9d012d53778a6568c30` |
| `build-p4-btmf` | 1311680 | `5882cf168ed9346cefadd9dd64c5a7ac518294e4aeab2a0b8ab28e2709f35372` |
| `build-p4-ota-recovery` | 1173952 | `ab0bb3e00a893b822b21c4cf2f6ffefddce593644827ddad0900a853cc4a27c8` |
| `build-p4-ota` | 1170384 | `1bac53d7f8abdc3d5a62d7cf4ee8f8813398a87a097934ac3daac8b2f77bf753` |

No candidate was flashed. At 9 h 20 min the physical run on `5c76c9d`
had 4,480 of 4,480 wired replies and 2,239 of 2,240 mesh replies.
The MP10-to-P4 timeout in round 981 rules out a zero-loss pass.

### Missed link observations and mesh probes on December 23

Two host regressions reproduced unsafe behavior in the previous worker.
A failed Ethernet inspection followed by missed OpenThread access let
the old manager send a withdrawal using an unverified link. A manual
address conflict left ordinary echo forwarding active until the worker
could withdraw the publication. Firmware through `1d21022` now fences
the link before waiting for OpenThread and blocks both manual echo
directions at duplicate detection. The five worker profiles passed
under sanitizers. The four lwIP variants rejected traffic in both
directions while the conflict was active.

In 100 Nexus runs per configuration, with and without TREL support,
the [echo observer](docs/health.md#local-mesh-echo-observations) counted
ten requests and ten replies on each simulated node. Suppressing replies
on one node raised its request count to eleven while the other node
still had ten replies. Payloads of 8, 31, 33 and 1,232 bytes left these
counts unchanged. The health formatter and offline parser also agreed
on a synthetic interval with one missing reply.

In the physical run on `5c76c9d`, the CLI received nine of ten replies
from P4 in the five-minute interval containing round 981. The opposite
direction returned all ten. The installed images have no echo observer,
so both endpoint counts remain unknown. Through 9 h 25 min, 4,520 of
4,520 wired probes and 2,259 of 2,260 mesh probes returned.

The [native discovery test](docs/srp.md#native-mdns-simulation) changed
the OMR during a pending service update in 100 simulations. Only the new
address appeared in the retried registration and fresh browse while the
old address was still assigned. A synthetic Ethernet replay exposed
a separate false pass on TXT rollback. The checker now rejects it.
Both virtual Matter lights also accepted fresh reads and toggles on
the replacement /64 through the surviving lwIP process. Physical service
publication, commissioning and control remain open.

These incremental candidates passed image verification and ELF and binary
hash comparisons against the build logs. Every ELF contained the new
echo observer and both link and manual conflict checks. All three P4
project copies matched the checkout. The synthetic rotation replay
used the four local Backbone TMF identities. No board was reflashed.

| Build directory | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| `build-btmf-mp10` | 1119440 | `83146a6f792a78a2d6cf75ebc511f5d638569017d1c1ed7824eba529e5ed576d` |
| `build-btmf-s3` | 1114176 | `e9fb0f785420da1bdb53c8ae6a02b0ef5b235cab2762f5fe89187bd58a0b7816` |
| `build-btmf-waveshare` | 1114208 | `f0c1f6019b70ff371264bbb11392aeed899a889ad98952078c972d2c55b392b7` |
| `build-ota-mp10` | 1002128 | `fcbc9c250c8a73d60ff5e2ec37fcc639f545ff05cd8ce05af67fdc4ae41f569f` |
| `build-ota-s3` | 996736 | `bb26ab4131fb54f139445a29806171daead66e84ad938eef49ede6af3e4f1d3e` |
| `build-ota-waveshare` | 996752 | `629ba860c4e88b58eb85b6099bd016d421eb797b06b24c418e359b81f92a6ea9` |
| `build-p4-btmf` | 1312144 | `8f2e00f11a09cd2ad317e07ce4882557477d9c14a549eb5c733d590194105127` |
| `build-p4-ota-recovery` | 1174416 | `7b7c1056054a8077b8bec39320009517781ea22805a5b6c8732be58f42013f23` |
| `build-p4-ota` | 1170832 | `d9735b332eca614b87cc2d44a8a404b8a2ec3e414ddd1c35a9439902a16fe8b5` |

### Clean four-board candidate and route observations on December 23

The clean Backbone TMF checkout at `c297d03` passed the host suite, all
four builds and a second check of the artifacts and logs against
`build-fleet-qualification/report.json`. It used ESP-IDF `9675f1c`,
OpenThread `66adc00` and lwIP `1fca0d2`. Each ELF passed
`verify.py --require-follow` and contained the echo observer, health
counters, link fence and manual conflict handler. The full host suite
also passed at `7e78dae` with the updated evidence checks and paired
route observer. Firmware sources were unchanged between those commits.

| Board | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| s3 | 1114176 | `36f4d66ce587f4c84af484d75d497a6521da3fceb0df5bde105fa38a6210386c` |
| waveshare | 1114208 | `4f000f7dd976b860da42b67f274e644150488242c2e9fe95bc4175360a9f7fe3` |
| mp10 | 1119440 | `c443d5c615670af16b4475d7f8bba8f42af015ee8c6a3e5a418e168c8ce0f627` |
| p4 | 1312208 | `f0e7cef1142bd83095434e454dcf2c45057a4ddb8eb3f4fdd427f82e6da8774f` |

[Factory comparison](tools/factory_transition.py) matched all four saved
installation identities and partition tables. The generated bootloaders
differed only in timestamps and trailers. On-device bootloaders remain
unverified. The four saved 2 MiB backups passed their hash checks but
predate the installed `5c76c9d` applications. Obtain a fresh full-slot
readback for each board before replacing those applications. Synthetic
backups passed with the expected images and failed when the MP10 and
Waveshare images were exchanged.

Both peer rotations passed immediate and staged handoff replay using
these ELFs and synthetic attachments. The Matter bench passed 40 tests.
In six Nexus trials both simulated lights received encrypted On before
primary loss and Off after takeover. Physical commissioning and control
still require a controller and real Thread devices.

On the live bench, 121 paired route observations over 120.014 seconds
returned 242 cached host routes through one gateway. No samples were
skipped. The observer added no pings. This measured steady routing to
two Thread peers during the soak. The observer saw no gateway change.

The last complete five-minute interval ended at 9 h 40 min with 4,640
of 4,640 wired and 2,319 of 2,320 mesh replies. After round 1164, the
collector stopped at the next gateway check before sending the first
wired probe of round 1165. The original lookup was not saved. Both
routes subsequently resolved through MP10. The cause remains unknown.
The incomplete capture cannot qualify for endurance.

A fresh one-minute diagnostic returned all eight wired and four mesh
replies with no health flags. At 03:04 PST on December 23 a separate
48-hour attempt began on the same four `5c76c9d` boards. The collector
now saves failed gateway lookups privately. The seven-day workload
requires a successful replay of the new 48-hour attempt.

### Gateway change and missed advertisements on December 23

During the first five minutes of the new physical attempt on `5c76c9d`,
the wired host received 40 of 40 replies and the mesh returned 20 of 20.
MP10 forwarded all 40 requests and 40 replies. P4 forwarded neither.
In the previous attempt P4 forwarded all 4,640 requests through sample
116 and MP10 forwarded the replies. A separate Mac table sampler began
53 seconds into the new run. Its first 256 snapshots all showed MP10
as the sole gateway for the Thread /64. The change between runs is
real, but its timing and the cause of the earlier failure are unknown.
The sampler began after the failure and cannot reconstruct it.

At 30 minutes, the new attempt had 240 of 240 wired replies, 120 of
120 mesh replies and no health flags. MP10 forwarded both directions
with no denials. The first 1,709 route snapshots showed one gateway
with no observed change. These samples measure steady operation only.

At 115 minutes, the physical attempt had 920 of 920 wired replies and
460 of 460 mesh replies. MP10 forwarded all wired requests and replies
with no denials. P4 recorded no transit. The first 6,698 route samples
showed one gateway throughout. The passive event observer started later
and its first 36 route lookups matched both adjacent samples. This
does not exercise gateway takeover.

Through two hours the December 23 attempt on `5c76c9d` returned
960 of 960 wired and 480 of 480 mesh replies with no health flags.
MP10 handled both directions of every wired probe. P4 handled none.
[Neighbor Discovery](docs/health.md#neighbor-discovery-during-endurance)
advanced in both directions on both gateways in all 24 five-minute
intervals. MP10 sent 40 and received 160 messages. P4 sent and received
40. Neither drop counter increased. Both gateways also showed activity
in all 116 complete intervals of the interrupted attempt, where all
4,640 wired pairs were split under the isolated workload assumption.
These observations cannot establish the cause of the earlier failure
or P4's ability to take over during the new attempt.

At three hours the December 23 run on `5c76c9d` had 1,440 of 1,440
wired and 720 of 720 mesh replies, with no health flags. MP10 handled
all wired requests and replies. Both gateways sent and received Neighbor
Discovery messages in all 36 intervals with no reported drops. A
[read-only replay](docs/health.md) across the three-hour sample found
all seven capture files had grown with their earlier bytes intact.
This check covered one sample boundary. It cannot establish earlier
file history or qualify the full endurance run.

Synthetic 48-hour and seven-day replays passed with the observer checking
capture history across stages. Separate fault cases rejected same-length
rewrites, replaced timelines, malformed probe results, impossible mesh
timeouts before interrupted lookups and fatal UART messages after a
closing poll. These cases did not interrupt the physical workload.

At 155 minutes, all 1,240 wired and 620 mesh probes had replies and
the four boards reported no health flags. MP10 forwarded all wired
traffic in both directions with no denials. The first 9,039 passive
route samples showed one gateway. The event observer covered a shorter
2,925-second interval. All 196 lookups matched both adjacent gateway
samples. The table collector started before interface indices were
recorded, so this comparison cannot verify the interface index.

The synthetic 48-hour and seven-day replay passed with checks for boot
banners before follow-up polling, control counter resets across the gap
and invalid mesh-local targets. Mesh targets must have nonzero interface
identifiers and a shared /64 separate from Ethernet and OMR. Verify
address ownership independently on the physical routers.

[Per-interval replay](FAILOVER-PLAN.md#gateway-path-evidence) found the
same split in every one of the earlier 116 complete five-minute intervals.
Each contained 40 P4 requests and 40 MP10 replies. In the first eight
intervals of the new run, MP10 handled all 40 requests and 40 replies
per interval. All 320 wired and 160 mesh probes returned. Neither run
shows a change within the observed interval counts. Replaying simulated
lookup timeouts for rounds 79 and 80 against copies of the new probe
history verified the diagnostic on both peer slots. The live collector
observed no such timeout in those rounds.

At 105 minutes the second run had 840 of 840 wired and 420 of 420
mesh replies with no health flags. A separate 68-second passive
[routing socket observation](FAILOVER-PLAN.md#gateway-path-evidence)
on the wired Mac saw two cached host and three /64 lookup replies.
All five matched the gateway in the adjacent table samples. A longer
observer started at 04:51 PST, after the endurance run began. Its
first 90 seconds showed six matching lookups. No physical route
withdrawal was observed in either window. An injected deletion,
lookup miss and re-add between identical table observations were
distinguishable in offline replay. The earlier failure remains unexplained.

Two independent tests explored how a wired route could disappear.

- Across five sanitized host profiles, an empty neighbor table led to
  a zero-lifetime OMR advertisement at 1,500 ms. Local forwarding
  resumed after 3,000 ms of requalification with the same role, partition
  and Ethernet link epoch. The mock explicitly injected the subsequent
  positive advertisement. The worker recorded no route update failure.
- In 100 matched Nexus pairs, a modeled wired observer missed nine or
  ten refreshes from each router. The managers still emitted 1,800-second
  RIOs. Observing only the second router preserved a usable route to the
  sleepy child. Missing both let the last cached route expire. After
  another eight seconds of filtering, the median wait for a fresh RIO
  was 109.159 seconds passively and 155 ms with one Router Solicitation.
  The respective maxima were 172.564 seconds and 475 ms. These are
  simulated advertisement timings. The model excludes host default
  routes and neighbor cache behavior.

Incremental Backbone TMF builds at `f95d743` passed fleet verification
and the discovery recovery checks. Each ELF linked the four new
[local RIO counters](docs/health.md#local-route-advertisements). The
installed firmware lacks these counters, so its replay reports null
for each board. The active devices were left on the existing firmware.

| Board | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| s3 | 1114752 | `62f91dc1221855ace7cc04f6cfe3ff543aedbacebc4b5ec1eb2274432d79a9ca` |
| waveshare | 1114768 | `cc186c474acf29c1ff7587f0bb617e03b64c6066e0efe4821ec7a94657a13433` |
| mp10 | 1120032 | `a313aa1357842c67fd867e568f2bf0d56d4331ec5fc23255f186b4b9fa5f9395` |
| p4 | 1312608 | `f40769e4347e3b67ed1769dfa55c0fe94ce5225ac8a764cabce053860b6be42f` |

### Discovery, multicast and Matter handoff checks on December 23

The native mDNS test replayed a registration with two renewals and
observed the goodbye at estimated lease expiry. The macOS LocalOnly
trial carried rename and withdrawal through the simulated Thread proxy.
The capture reader now rejects multicast announcements and goodbyes
addressed to the wrong Ethernet group or from an invalid source.
Neither test establishes physical Ethernet-to-radio discovery.

The [Backbone MLR capture check](tools/bmlr_wire.py) decoded seven
Ethernet frames in each of six Nexus runs, seeds 1, 3 and 56 in both
radio configurations. The frames came from the simulated primary's
lwIP output and the test supplied tap timestamps. The two-primary
comparison used synthetic frames. The [six-packet trial](docs/multicast.md#six-packet-receiver-trial)
now checks the sender MAC, VLAN stack and transport counter continuity.
Paired replay also matches each receiver across two different primaries.
Real registration, negative controls and subscriber delivery remain open.

All 41 Matter bench unit tests passed. The stricter wired preflight
accepted both existing Thread peer routes on the Mac. Those peers were
routers. No Matter action was issued to them. Virtual lights passed
renumbering, fresh Check-In and six group handoffs. In two independent
IPC trials with one lost CloseSession each, a stale subscription expired
after 62.591 seconds and 15 outbound datagrams in the offline case.
An immediate status attempt in the other trial recovered in 63.468 seconds.
The handoff verifier now excludes encrypted copies of setup traffic
from watch retries and progress. Commissioning and control of a physical
always-on light and sleepy light remain unverified.

### Commissioning and handoff on one virtual fabric

The [paired transit rehearsal](docs/matter-controller.md#firmware-handoff-replay)
passed twice with two virtual Matter.js lights. The first synthetic
capture covered six commands through the host firmware bridges. The
second covered two uninterrupted subscriptions, one repeated inbound
datagram per light through the survivor and two Off commands after
restoration. The replay matched the original fabric and endpoints 2
and 1. Split and symmetric long-idle simulations also passed.

The controller now rejects a reversal during its final subscription
check. Capture tests reject echoes, cross-peer copies, endpoint changes
and outbound evidence arriving only after watch completion. All 70
controller unit tests and 24 handoff replay tests passed. These trials
used IPC and synthetic Ethernet frames. Physical commissioning, radio
role confirmation and independently observed actuation remain open.

### Matter group control across a prefix change on December 23

Two virtual lights accepted group On at their original addresses and
group Off after both moved to another Thread /64. They stayed on during
the move. The controller retained its fabric, group and endpoints 2 and 1
without pairing or enrolling again. The [paired capture replay](docs/matter-controller.md#keep-the-group-across-an-omr-change)
rejected stale addresses, endpoint changes and copied return traffic
even with recomputed transcript digests.

The host lwIP unicast bridges switched from A/B to B/B. On a separate
multicast bridge, replacing the OMR invalidated the live grant before
the next poll. The encrypted Off command passed after explicit renewal
and an immediate duplicate dropped.

All six combined runs passed with Nexus seeds 1, 3 and 56. Times below
come from the simulator. Off was held until takeover and its delivery
time starts at injection. It includes a new sleepy-child poll.

| Nexus transport | Primary takeover | Off delivered to both | Router return |
| --- | ---: | ---: | ---: |
| Radio only | 193.5–296.5 s | 1.7–4.8 s | 25.1–123.5 s |
| TREL enabled | 186.5–277.5 s | 0.8–3.8 s | 31.9–95.9 s |

The encrypted group payloads crossed Nexus. The Matter.js devices and
the routers used separate address spaces, and the Ethernet captures
were synthetic. Physical commissioning, independent observation of
actuation, listener registration and failover remain open.

### Group command at primary loss

The [outage trial](docs/matter-controller.md#replay-with-virtual-lights)
passed with seeds 1, 3 and 56 on radio alone and with TREL. Each run sent an encrypted Matter.js Off to the standby at the instant the primary
lost power in Nexus. Unlike the earlier run that waited for takeover,
this attempt reached neither simulated UDP receiver. The controller
reported a timeout after 30 seconds with no success record. Neither
virtual light changed state. After takeover and renumbering, a fresh
[read of both lights and their group membership](docs/matter-controller.md#inspect-an-uncertain-group-outcome)
found both still on. A separate Off on the same fabric reached both
lights. This scenario uses independent simulator and controller clocks.

The original 100-seed multicast sweep passed on each transport. With
fixed synthetic packets, radio-only seed 56 required a new grant before
takeover readiness at 299.8 simulated seconds. The fixture now verifies
permission before signaling readiness to the controller. Both builds
rejected an exact copy of the lost payload as retry evidence. The new
`both group-status` command also preserved mixed On/Off states and
refused a missing membership in virtual trials. A physical timeout
alone leaves the outcome unknown.

### Two-gateway Matter grant verification

The [grant replay](docs/matter-controller.md#record-both-gateway-grants-during-commissioning)
matched six virtual commissioning and control operations and four
retained controls against synthetic Ethernet captures. The original
Matter.js IPC payloads passed through separate host instances of the
firmware forwarding hook and pinned lwIP for requests and replies.
Both sets of service counters matched the corresponding traffic.
The bridge used synthetic route status, console timing and policy
clocks. Separate fixtures covered explicit rearming between commands,
a timed-out installation and failed cleanup. Real light commissioning,
radio roles, physical actuation and wired packet evidence remain open.

### Returning the original leader on December 23

The [paired power replay](FAILOVER-PLAN.md#verify-the-original-leaders-automatic-return)
passed all twelve ordered gateway pairs at both 8 and 1,232 bytes using
the four verified `0b12f96` builds. Run `python3 tests/power_return.py
--fleet "$BUILD_ROOT"` in the pinned SDK environment. The cut and
return clocks, power markers, boot records, host logs and Ethernet
frames were synthetic. Each return fixture had 90 round trips through
B, ten requests through A with replies through B and 52 round trips
through A. A separate survivor-only case failed the requirement to
observe a full round trip through A. These counts describe the test
inputs. Physical power-on and recovery timing remain open.

The replay also distinguishes requests and replies seen through A before
or at its first fresh positive route advertisement. A full round trip
through A only qualifies if the request was sent strictly afterward.
All 24 synthetic returns passed again with this check.

### Short discovery outages and four-hour checkpoint on December 23

The [matched Nexus comparison](docs/srp-return.md) covered 600 simulations
across radio-only and TREL transports. When A returned after five seconds,
B held the registration in all 400 return trials. Compared with leaving A
off, median registration was 181.3 seconds earlier on radio alone and
180.6 seconds earlier with TREL. A fresh browser resolved the service
6.1–18.6 seconds after the cut. Both browsers followed the TXT and port
update and cleared the service on removal. The [startup timer replay](docs/srp.md#replay-the-exact-send-boundaries)
separately reproduced the 91 ms deadline miss and followed registration
through removal. Both experiments used simulated time.

The physical four-board run on `5c76c9d` reached four hours with
1,920 of 1,920 wired and 960 of 960 mesh replies and no health flags.
MP10 forwarded every wired request and reply. The 14,029 passive route
samples showed one gateway. All 536 lookups in the shorter event trace
matched both adjacent samples, subject to the same missing interface
index. No physical takeover occurred during this interval. The 48-hour
endurance test remains in progress.

### Gateway and discovery recovery on December 23

On the pinned lwIP host build with ESP router forwarding enabled, a
normal solicitation received flags `0xe0`. A duplicate-address probe
for the same preferred link-local address received `0x20`, clearing the
Router bit. The automatic gateway now returns `0xa0` to all nodes when
its routes are ready. The host tests verified checksums, a chained
probe with a nonce and rejection of malformed probes. Tentative
addresses remain under lwIP duplicate detection. The [power-cut
replay](FAILOVER-PLAN.md#derive-the-promotion-interval-from-the-surviving-console)
checks direct gateway advertisements on the tap. There is no capture
linking this condition to the interrupted endurance attempt.

In separate host tests an mDNS retry failed immediately after silent
link loss and at the opening deadline. A changed running SRP port
prevented the lab from disabling a replacement server. A restart
reusing the same port can still escape detection.

Backbone TMF firmware at `0b12f96` passed verification for all four
boards. Offline replays using the build identities passed 48 handoffs,
four restorations, 24 power cuts and 48 discovery queries. The traffic,
power edges and consoles were simulated.

| Board | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| s3 | 1,117,008 | `f1f066f7379e8925fbccfbaa3236e8b14a53351c9e2af46817e3adb00712ecba` |
| waveshare | 1,117,024 | `ddeeba26260ecc1b2c55cfc873917028382fc8ee2309e1da64c563c9d0af833b` |
| mp10 | 1,122,320 | `53e2ab9d167dbf03e8349051ccc6eefe2518d5153d75ee8cba4cc8330094edb3` |
| p4 | 1,315,440 | `cd2d034311e2966e4d6585261f2717a9109c7a0abbfac05bddeac069d73cc7df` |

The running boards stayed on `5c76c9d`. At 225 minutes all 1,800 wired
and 900 mesh probes had returned without health flags. MP10 handled
both directions of the wired probes. In the shorter passive observation
window, 478 route lookups matched their surrounding table samples.
The table retained one gateway. The older table format lacks the
interface index, so the replay cannot independently verify that index.
No physical takeover occurred in the observed samples.

### SRP control changes between polls on December 23

The [native ownership experiment](docs/srp.md#external-srp-control-and-ownership)
reproduced three unintended shutdowns with the previous adapter. The
firmware sources in `e944566` release lab ownership on public disable
and automatic takeover. A replacement that had yet to publish, a
replacement on the same port after 20 restarts and a server taken over
by automatic control all survived lab stop in the simulation. Ordinary
Network Data suppression preserved lab ownership. An internal C++
change that bypasses the public setters still relies on polling.

Incremental Backbone TMF builds passed `--require-follow` and
`--require-srp-interpose`. Disassembly showed two manual CLI handlers
referencing the enable wrapper and one automatic handler referencing
the auto-enable wrapper in each ELF. The Thread-only S3 build also
passed the wrapper and disassembly checks.

| Board | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| s3 | 1,117,104 | `b183c58e1f6b61d71c51db2ad1f14fe16bffd4afe5efb24aef49ef852bb1852b` |
| waveshare | 1,117,120 | `c6df4e12a413627eed11024d59c7aaffff764c1488e914e536ed3a5a900c41f6` |
| mp10 | 1,122,416 | `c6fda57257370796aa08988cccbe9487b79b1d45b039d374274bb5cb6ee3387c` |
| p4 | 1,315,552 | `08e578064166e9c98d66e0d1fd7f44253c973b7a3e196ffa067ade71c194554c` |

Offline replay using those four identities passed 48 handoffs, four
restorations, 24 guarded cuts, 24 paired cuts and returns and 48 discovery
queries. The consoles, power events and traffic were synthetic. The
physical fleet continued running `5c76c9d` without any firmware writes.
At 4 h 10 min all 2,000 wired and 1,000 mesh probes had replies. No
health flags were raised. MP10 forwarded every wired request and reply,
so this interval provides no takeover measurement for the candidate.

### Ethernet discovery across socket restarts on December 23

With the pinned lwIP host stack and a hand-driven TCP/IP mailbox,
the previous backend at `736072e` delivered a frame queued before a
replacement socket request in ten of ten trials. It also delivered a
second frame when the link epoch changed during the OpenThread message
copy. The [revised backend](docs/srp.md#lwip-mdns-backend) at `0082925`
rejected both frames in every trial and delivered the fresh control
frame each time. The ten cases cover unicast and multicast across an
unchanged link, a link change, a route change, a full mailbox and a
burst of 16 restarts. Separate native OpenThread tests exercised
same-interface automatic mDNS takeover and both paths back to manual
control before a poll. The external core survived lab shutdown.

All five incremental Backbone TMF builds passed the discovery and
control-wrapper checks. Disassembly of each ELF confirmed that the CLI
references the wrappers for mDNS automatic control and all three SRP
control commands. C3 remains a build-only profile.

| Board | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| s3 | 1,117,072 | `8e6b230fedeb47dd5849d1a20ba771cf90e06158f81671e4ae43de3c26cc4910` |
| waveshare | 1,117,088 | `ff6f6b7c3518a9998c9ba90a4deee8b6b311e620591db965a47d1e18217b922b` |
| mp10 | 1,122,384 | `bd36f178c8fdade06b6db16546da6cda733323b718b9f9c5a25e31880bd5d745` |
| p4 | 1,315,584 | `7910bbe6bd2da342eecb71bf18a36fa21013849e0782908693c282cdaa9fe43b` |
| c3 | 1,220,928 | `13b0585a8cc31669d1c61d44a6455b891d4b433cbc6c119926f5db7b90733b0d` |

The four bench build identities passed synthetic replay of 48 handoffs,
four restorations, 24 guarded cuts, 24 paired cuts and returns and
48 discovery queries. No candidate was flashed. At 4 h 15 min the
separate `5c76c9d` run had 2,040 wired and 1,020 mesh replies with no
loss or health flags. MP10 handled all observed wired transit.

### Neighbor discovery across brief outages on December 23

Host tests reproduced three failures before `d2d275e`. Delayed Ethernet
input could enter the new session before inspection after a disconnect.
A queued unicast ND message could reach OpenThread after its destination
had been replaced. A Backbone TMF message could reach UDP after the link
or discovery epoch changed during copying. The [worker checks](FAILOVER-PLAN.md#1-close-forwarding-on-every-reported-ethernet-disconnect)
passed five sanitizer profiles after the fixes. The pinned lwIP
[Backbone TMF tests](docs/multicast.md#isolated-backbone-tmf-transport)
confirmed cancellation, packet release and successful transmission
after reopening.

| Incremental Backbone TMF build | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| s3 | 1,117,264 | `0416fb1f03a696e1e1584bdc26c4efe6261c6bd40435813bbba52ef6bc5d208d` |
| waveshare | 1,117,280 | `fde498d3c07843acc28ebe6b16ec6e766535f3958891bba524913b5322584842` |
| mp10 | 1,122,560 | `de3e591eae4b6ca22390a399e5d7f0ab948fd0dce1ffc12354544e8fc6a74c54` |
| p4 | 1,315,760 | `8b05227251c282c98de078a464babe97453f2103aacf1da83304fa4a4206cfab` |
| c3 | 1,221,088 | `820b827d48672ed6dac0bb592a797ee7c458eb41a8a85edb14fd6b3d41bf2771` |

All five images passed discovery recovery and interposition verification.
The four bench identities passed offline replay with 48 simulated handoffs,
four restorations, 24 guarded cuts, 24 paired cuts and returns and 48
discovery queries. C3 had build checks only. The physical `5c76c9d` soak
remained uninterrupted at 4 h 20 min with 2,080 wired and 1,040 mesh
replies, no losses and no health flags. MP10 carried both wired directions.
Timing on the new firmware still needs a physical trial.

### Correlating recovery evidence on December 23

The [Matter controller replay](docs/matter-controller.md#record-both-gateway-grants-during-commissioning)
matched six commissioning and control operations on A/B and four
retained controls on B/B after both virtual lights changed Thread
prefixes. The same fabric remained in use. Each capture's original
IPC datagrams passed through per-gateway host builds of the forwarding
code. Firmware admission counters matched both synthetic Ethernet
captures. Console timing and routing-manager status were simulated.
This exercises offline accounting across two phases and leaves real
commissioning, actuation and recovery between captures open.

All 24 simulated power cuts passed with the four `15613d3` builds.
In this fixture, unanswered probe 158 reaches B during promotion.
The checker rejected a second queue attempt before another request
reached B, and a competing advertisement placing the peer on-link.
Discovery replay now rejects simultaneous indistinguishable browse
probes and contradictory record lifetimes. Fleet replay rejected a
simulated panic after the final health sample.

### Election and discovery recovery on December 23

Host tests reproduced a premature queue release when a router briefly
appeared before the OMR returned. All five worker profiles now keep the
queue closed for a missing neighbor, a one-way router link or a retained
child inside the first 1.5 seconds. With a usable neighbor, completing
Ethernet duplicate address detection at 4,999 ms allowed release. At
5,000 and 5,001 ms the worker cancelled the hold. The host test observes
the release decision. Packet age and prefix checks still apply separately.

The lwIP test observed `socket=0` immediately after either epoch changed,
before teardown, and `socket=1` on a fresh session. The boot test recovered
from one missing settings read during restore polling and rejected repeated
misses and changed identities. Profile application still requires a match
on the first attempt.

The four Backbone TMF builds from `15613d3` passed verification. Offline
replay checked their identities against simulated consoles for 48 handoffs,
four restorations, 24 leader power cuts and 48 split discovery queries.
These images have not been flashed.

| Board | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| s3 | 1,116,240 | `2747f72c22fe515dd792b4e3b0b205544e79e1d53b8a0959198f54531c84801d` |
| waveshare | 1,116,272 | `ff83a0f315785ad5a6369a456a43a682721e2997b33018ecd8c1b74518e740ae` |
| mp10 | 1,121,568 | `ff3544420479b1da6b420f06dcf2b9e8f5e1c897b16501f58dfa6f798f957de5` |
| p4 | 1,314,576 | `f55e630afb8b2839342e4be782a4e91d05129052fc84d87cf3c265b74ec4f81a` |

### Guarded leader loss and shared route lifetimes

The [power-cut replay](FAILOVER-PLAN.md#derive-the-promotion-interval-from-the-surviving-console)
rehearsed all twelve ordered gateway pairs at both 8 and 1,232 bytes
with the four retained Backbone TMF images built from the firmware at
`ff66ebe`. Run `python3 tests/power_survivor.py --fleet "$BUILD_ROOT"`
in the pinned SDK environment to repeat the 24 cases. The firmware
identities are from local builds. All cases use the same simulated
power edge, role changes, counters and 233-probe traffic pattern.
The 26 missing replies and final uninterrupted run from sequence 172
are fixture inputs. No hardware recovery time follows from this test.

The separate Matter transit suite passed both split and symmetric
long-idle recovery, grant expiry and fresh wake, and rediscovery of the
controller through simulated Thread DNS-SD. Physical acceptance remains open.

### Four-board Ethernet replay

The [synchronized replay](FAILOVER-PLAN.md#replay-synchronized-captures-for-all-48-handoffs)
matched 48 simulated local withdrawals to 48 synthetic Ethernet captures,
144 full-size replies and 1,440 small replies. All 24 staged trials
showed both directions on the survivor before withdrawal. Separate
fixtures detected late or absent takeover, attributed a lost reply
to the survivor, and rejected conflicting hop limits, reused captures
and incorrect dates. The physical runs lack paired taps and synchronized
stop timestamps. Physical packet paths remain unverified.

### Four-board handoff health checks

The [campaign replay](FAILOVER-PLAN.md#radio-health-across-a-handoff-campaign)
reconstructed all 48 simulated withdrawals and four restorations from
the private trial files. With the earlier Backbone TMF builds the P4
simulation recorded zero USB intervals. The four new builds from the
firmware at `ff66ebe` passed image checks and a separate rehearsal.

| Board | Backbone TMF ELF SHA-256 prefix |
| --- | --- |
| S3 | `105bc00d23d4a982` |
| Waveshare | `c6042773cadd6577` |
| MP10 | `4eb23506128640b1` |
| P4 | `d0474a35c08e981e` |

The second rehearsal included seven simulated Spinel intervals on
every board and seven USB intervals on P4. Replay caught an intervening
USB reopen even when each pass looked stable by itself. The ELF
identities came from local builds. The console output, route changes,
clocks and probes were synthetic. The historical physical rotations
lacked these health brackets, so radio continuity across the physical
campaign remains open.

The separate Nexus SRP regression passed 100 seeds in each of ten
scenarios including power loss, planned withdrawal, cable loss and
renumbering. The live four-board endurance test stayed on `5c76c9d`.
At 190 minutes all 1,520 wired and 760 mesh probes had replies, with
no health flags. MP10 remained the sole observed transit gateway.

### P4 USB transport monitoring

The P4 factory and USB recovery builds include [USB transport readings
in every health sample](docs/health.md#p4-usb-transport-during-endurance).
Both passed link and partition checks. The ELF SHA-256 prefixes were
`a46fd45176996897` and `9e5c618160bda724` respectively. The compiler
reported a 1,008-byte stack frame for the USB sampling helper in each
profile. Check actual console stack headroom on repeated physical polls.

Host tests retained transport evidence during a simulated OpenThread
lock timeout. Synthetic replay rejected a disconnect and reopen with
unchanged Spinel counters, including a recovery between a clean 48-hour
stage and a clean seven-day stage. Neither image was flashed. The
running four-board trial on `5c76c9d` had 1,480 wired and 740 mesh
replies in 185 minutes with no health flags. That firmware has no USB
counter coverage in its health snapshots.

### Partial Matter group delivery

With seeds 1, 3 and 56 on radio-only Nexus and TREL, an encrypted group On
reached only the always-on light before the sleepy listener joined.
After takeover, renumbering and router restoration, a different On
reached only the sleepy light after the always-on listener left.
Both virtual lights retained Matter membership throughout.

Each partial attempt timed out with one of two expected changes observed.
The complete-loss control reported zero of two. A new controller process
verified each mixed state on the original fabric. Both group commands
were refused without another multicast. The test fixture then sent
unicast Off to the one light that changed and verified both were off.
[Replay these trials](docs/matter-controller.md#replay-with-virtual-lights)
with virtual lights. Physical commissioning and control remain open.

### Clean Backbone TMF images at `9d7f142`

The clean checkout passed the host suite and all four builds with
ESP-IDF `9675f1c`, OpenThread `66adc00` and lwIP `1fca0d2`. A separate
`qualify_fleet.py --check` validated the resulting files and logs.
All four ELFs contained the RIO counters and passed the discovery
recovery checks. The P4 binary was 80 bytes larger than the incremental
image. The differing printable strings of at least 12 bytes in its
first segment matched after normalizing the checkout path and build
timestamp. Use the exact clean artifacts for hardware qualification.

| Board | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| s3 | 1114752 | `c351ff193027fad4efae67331096619f8968b38b55a8868feded51d7e5b08f20` |
| waveshare | 1114768 | `bebeebb358f0ea6424ee859aaef2bd306c08eeed22db3ffd720dc2ec3051aca0` |
| mp10 | 1120032 | `56f266da42e799b2b8b325ee75b02a33e4b5542905a871746a77de97cb918a9f` |
| p4 | 1312688 | `433e9b5e6b0f6ac940d9ec3553cbe49e40eb1f3fa1c2a15893626c9f8edf8477` |

Saved installation logs and partition readbacks agreed with the
retained baseline. The generated bootloaders differed only in timestamp
and trailer fields. No current slot readback or on-device bootloader
verification was performed. Both peer rotations passed with synthetic
attachments. The physical boards continued running `5c76c9d`.

The full host suite passed again at `bc548de` with the new capture
checks. At the 20-minute checkpoint of the fresh physical attempt,
all 160 wired and 80 mesh probes returned. MP10 handled both wired
directions, with no health flags on any board. All 1,123 sampled Mac
route snapshots contained the same single gateway. These observations
cover steady operation only. Both endurance durations remain open.

### Restore and rollback at `bbc3d3d`

The host startup test reproduced an inconsistent live Thread name
despite a matching saved dataset. Startup now fails that checkpoint
without changing the profile. A replaced dataset still selects idle.
The final USB transport snapshot could also consume the last microsecond
of the confirmation window after the alarm stopped. Both P4 profiles
confirmed at 119,999,999 microseconds and requested restart at
120,000,000 with a verified fallback. This measures the decision point.
A fault during the flash write is still possible.

The pinned SDK boot selection replay passed 240 cases. The new
[OTA result checker](docs/ota-rollback.md#check-a-completed-two-slot-trial)
also replayed 48 transitions with synthetic app and console records.
Another 18 replays used the retained `75ac890` and `bbc3d3d` MP10 and
P4 images, both directions, and three outcomes per profile. The SDK
ran on RAM sectors. The slot readbacks and console captures were
synthetic. Physical rollback and dataset preservation remain open.

The MP10 and both P4 builds came from a clean checkout. S3, Waveshare
and C3 were incremental. All six passed image, segment and hash checks.

| Board | Profile | Application bytes | ELF SHA-256 |
| --- | --- | ---: | --- |
| s3 | ota | 997312 | `0bf5738a6d5e132304358467d5f0469e7213e87ef4c26589bb536a21a722d578` |
| waveshare | ota | 997328 | `94960d4668974aad1d6a0fd4108b298afd6c569b4b79ba5e34128c562c38a08b` |
| c3 | ota | 1080576 | `78b7262a18981cabe6208edb2ad3193ce8280acff8f2fc16e68beffd60b42453` |
| mp10 | ota | 1002704 | `786ccdcd4eb5ac8094a853dee31b9dc51fc50f8f42eb098e955d65d8ed740d36` |
| p4 | ota | 1171360 | `67dab76e191124e20a18821b68fb8be695ef2c3e3dc3556f0669399872cfcf48` |
| p4 | ota-recovery | 1174944 | `590d3a99f4673c2fb2c607f505e4ae8615dfe3f0639cf9fc73abab7b41a6cb47` |

At the 25-minute checkpoint on the separate physical `5c76c9d` soak,
all 200 wired and 100 mesh probes returned with no health flags.
MP10 forwarded requests and replies. No board changed slots.

### Replacement endurance run on December 23

The first hour of the new 48-hour run on `5c76c9d` returned all
480 wired and 240 mesh probes. Thirteen health samples spanned
3,600.092 seconds with no flags. MP10 forwarded 480 requests and
480 replies. P4 recorded no transit traffic and neither gateway
recorded denials. The passive host route observer saw one gateway
and no missing or ambiguous entries in 3,466 samples over 3,551
seconds. Its shorter observation window excludes the beginning of
the run. This checkpoint leaves endurance and recovery open.

### Timed service expiry on December 23

The [server sampler](docs/discovery-trial.md#record-the-server-replies-during-renewal)
replayed synthetic console replies and Ethernet frames through two
renewals and deletion. It rejected a reset of the retained key deadline.
The separate pinned OpenThread simulation sampled the first lease five
seconds after the rename marker, observed two renewals and bracketed
deletion within one second. The first PTR goodbye coincided with the
estimated expiry on the simulation clock. Replay rejected a missing
initial observation and an address advertised again after its goodbye.
A physical registration, update and silent expiry remain open.

At 200 minutes the separate four-board endurance run returned all
1,600 wired and 800 mesh probes with no health flags. MP10 handled all
observed transit. The route observer saw one gateway across 11,696
samples. This interval contained no observed takeover.

### Split discovery rehearsal on December 23

The [five-phase driver](docs/srp.md#run-all-five-phases-from-the-console-owner)
passed 48 DNS queries across two publishers and two gateways with the
four retained Backbone TMF build identities. Generated Ethernet frames
exercised discovery with both gateways, silence after disabling mDNS,
republishing after restart and a fresh browse after the withdrawn
record with the longest lifetime expired. Synthetic failures covered
changed partitions, lost registration ownership, capture drops, counter
drift, missing probes and missing goodbyes. No physical mDNS or Matter
trial ran. Physical updates and natural expiry still require observation.

### Clean four-board candidate on December 23

The full host suite and four Backbone TMF builds passed on `52e2be3`
with ESP-IDF `9675f1c40ed1`, OpenThread `66adc00a6b3e` and lwIP
`1fca0d20768f`. A second check verified the retained artifacts and logs.
The local report is in
`build-clean-fleet-52e2be3/build-fleet-qualification/report.json`.

| Board | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| s3 | 1,114,848 | `dec3053767a9bd2d2fe5e3b041b30854f301a161b723c01333c9f90159d14130` |
| waveshare | 1,114,864 | `fe1b0844c4b2a6648dc2a42652192bcc9559b0e589e57e276ba56dfa8ecf21bc` |
| mp10 | 1,120,160 | `eb00c482e46498f9e9e4a017bc0f0d80fc88f8d12f8286569de087d6251062d9` |
| p4 | 1,312,800 | `24d9c3a4d2a0dbcc3734ea62996d8c35afad0f80d196b210ee1f9711b5b53549` |

The offline comparison against the four original installation records
found matching partition tables and application header settings. Generated
bootloaders differed only in the timestamp and trailer. No fresh slot
readbacks or writes occurred. The later tooling at `ed0dae8` checks SPI
mode and frequency and rehearsed all 48 handoffs, four restorations
and 48 discovery queries against these exact builds using simulated
consoles, routes and packets. Firmware and board sources stayed unchanged.

At 85 minutes the separate `5c76c9d` endurance run returned 680 of 680
wired probes and 340 of 340 mesh probes with no health flags. MP10
carried all observed wired traffic. This gives no physical failover
or endurance credit to the new candidate.

### Delayed discovery startup on December 23

Before `20cb602`, a full TCP/IP mailbox could leave lab SRP active
indefinitely without the required Ethernet socket. The pinned lwIP
host test reproduced this with a simulated clock and queue. It now
accepts setup at 2,999 ms across clock wrap and rejects setup at
3,000 ms, including a delay during multicast join. A repeated start
cannot extend the deadline. Worker tests cover withdrawal on the next
poll in required and follow modes, continued optional SRP, unchanged
routing and explicit restart. The [follow replay](docs/follow-trial.md)
at `7489495` also rejects a measured closed interval of at least three
seconds after rearm.

The full host suite passed through the 100-seed split withdrawal
check and the final MPL test. The separate radio-only
`tools/test-srp-retry.sh` experiment passed five scenarios of 100
seeds each. With timeout switching enabled on the simulated client,
the updated listing appeared after 92.5–94.7 seconds. This setting
applied only to that experiment.

All four incremental Backbone TMF builds passed verification. Offline
rehearsals used these images with simulated consoles and traffic for
48 handoffs, four restorations and 48 discovery queries.

| Board | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| s3 | 1,115,024 | `ea2770fe86f545e0b39a64d7b45b5042e7fc3ed1271e5c987f60d6a6b060f6ad` |
| waveshare | 1,115,040 | `54be905f2a712c9ed1c16e794ddbe419a15c4ac89cd907c8e348bd7eef50d541` |
| mp10 | 1,120,336 | `60d2d7a23a04f86638e6db9a301565fe92faa3df5fec8f6730c5ba0e1ac5023f` |
| p4 | 1,312,928 | `e227311c641a112d7ad241376d4773e0985c9b49ceb88d1f08256b765e6c5d1c` |

The running boards stayed on `5c76c9d`. At 90 minutes all 720 wired
and 360 mesh probes returned without health flags. MP10 handled all
wired transit. Physical evaluation of the new socket behavior remains open.

### Four-board factory comparison on December 23

At `ac35a67`, [factory comparison](tools/factory_transition.py) checks
both the installed and proposed build headers against the board definitions
in the verifier's checkout. Six negative controls rejected swapped MP10 UART
pins, a Waveshare Ethernet driver mismatch and the wrong P4 USB product ID,
each on both sides of the comparison.

Eight retained clean builds (`2ac5dbc`, `40ff6a9`, `52e2be3`, `75ac890`,
`9d7f142`, `c1700a5`, `c297d03`, `dab72c1`) passed qualification report
replay. All 32 comparisons with the four saved installation records passed
the profile and partition checks. Bootloader differences were confined to
timestamps and trailers. These checks used local artifacts. Fresh full-slot
readbacks of the running `5c76c9d` boards remain outstanding.

### Physical resource use with two gateway paths

The first 55 health samples of each December 22 and 23 run on `5c76c9d`
span 16,200 seconds on each board. The December 22 run sent 2,160 wired
requests through P4 and returned 2,160 replies through MP10. On December
23 MP10 handled both directions. The wired host received 2,160 replies
and the mesh received 1,080 in the second window. Neither window captured
the change of gateway.

Each pair below gives December 22 followed by December 23. Heap changes
are final minus initial bytes. The three minima are across the 55 samples.

| Board | Free heap change (B) | Minimum free heap (B) | Minimum console stack headroom (B) | Minimum free Thread buffers |
| --- | ---: | ---: | ---: | ---: |
| S3 | +72 / +52 | 286028 / 285952 | 1232 / 1232 | 65 / 65 |
| Waveshare | +124 / 0 | 285972 / 286056 | 1232 / 1232 | 56 / 55 |
| MP10 | −164 / −192 | 285804 / 285828 | 1232 / 1232 | 64 / 65 |
| P4 | −136 / −44 | 452072 / 452044 | 1792 / 1792 | 65 / 65 |

The largest free block ended at its starting size in every comparison.
All 432 board intervals showed bidirectional IP progress with no increase
in IP error counts. The installed firmware provided no MAC or Spinel
interval counts. These measurements cannot rule out radio retries or
predict console headroom with the candidate's additional diagnostics.
Neither partial window meets the endurance duration.

### Clean four-board candidate on December 23

The clean Backbone TMF build at `ac35a67` passed host testing, the four
board builds, qualification replay and the mDNS interposition and follow
checks. The local qualification report has SHA-256
`bdbda980a8e166bf33e1a33c64447282c72e4f7042a0ef0ab29be2d7ce0d0775`. The full host suite
also passed at `cf4dc79` with stricter evidence checks and unchanged
firmware sources.

| Board | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| s3 | 1,117,264 | `6e84b162631900ee47cb9af3c17be0c038b4a4da0a357732af7d0c05c175a4b9` |
| waveshare | 1,117,280 | `275d256cd58b86f33daa2a1578fdb5d9269be19e8d10baffb4e3479728b65081` |
| mp10 | 1,122,560 | `2d0242e798e66e9193273ca9a5da27f1715fb88b5f187f0bfb8a21edd3c4b6e1` |
| p4 | 1,315,824 | `3f3ca24c5402177abf5b87990b45acec7e5e7d0496b02f3c688e491de04fd57b` |

The four saved installation records matched the board profiles and
partition layouts. Generated bootloader differences were confined to
timestamps and trailers. All historical backups predate the installed
applications. Fresh full-slot backups are still needed before replacement.

Offline replay used these four images with synthetic consoles and traffic.
It passed 48 handoffs and four restorations, 24 guarded power cuts, 24
leader cuts with automatic return, and 48 DNS queries across two observers.
No board was flashed or powered off during qualification.

### Wired controller check on December 23

At 07:50:46 PST the prepared Matter controller's
[`wiredPath` check](tests/matter/bench-ethernet.mjs) accepted the Mac's
wired address and both existing Thread peer routes. The destinations
were the reference S3 and Waveshare S3 from the physical soak. The
passive routing socket recorded one successful cached host lookup per
peer, in order, at +310 and +327 ms. Both next hops matched the same
gateway in the surrounding route table samples. The check ran the
native Ethernet helper and read the Mac's routes without sending peer
traffic or opening a Matter session.

The [two-light preflight](docs/matter-controller.md#prepare-and-verify)
stopped at the missing private network configuration. The router
addresses cannot substitute for the authorized lights. Verify the real
devices' Thread roles, addresses and OnOff endpoints before commissioning.

### Recovery and discovery on December 23

On the physical `5c76c9d` fleet, the new run completed round 1165,
where the preceding attempt stopped. The two Ethernet lookups in that
round returned the same gateway as the surrounding table samples. This
does not explain the previous lookup failure. At ten hours all 4,800
wired probes and 2,400 mesh probes had replies, with no health flags.
MP10 forwarded all wired requests and replies. No switch was observed.

The separate `24c914f` host suite passed. Startup checks covered Ethernet
failure before manual publication and after an idle request for automatic
routing. The mDNS tests covered address delivery before first receive,
link changes during refresh, pending replies and expired probes. Both
mDNS and Backbone TMF preserved replacement group joins after observing
membership loss during shutdown. Multicast tests covered concurrent
enqueue and the 500 ms age limit after copying.

Incremental Backbone TMF builds passed verification for five profiles.

| Board | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| s3 | 1,117,616 | `d7f174c1cd2e400c2925568c47e316e5da42d6baefa6aa03ca1217b41a075204` |
| waveshare | 1,117,648 | `566c8ceb673945b797c7dd9a056a9834b68dcb6dea7cd4c29ab77c4666c00e27` |
| mp10 | 1,122,944 | `d3ecb99151e923b465ddc0a9db4f0e3a9b8fa1aad33f1d4d0be018e5a5d7a6e6` |
| p4 | 1,316,240 | `ca6b5efb128d340e9cd54de2bdf4524d6faf9db75ff26f873049f6c32367d916` |
| c3 | 1,221,568 | `99b414d5bc5c75f0f30bfff8ad7083b18f7cb55b3f045c83ed97d100fc67cbac` |

Four-board offline replay passed 48 handoffs, four restorations, 24
guarded cuts, 24 leader cuts with return and 48 DNS queries. Twelve
virtual Matter group trials covered both simulated transports, prefix
changes, primary loss and single-listener delivery. The candidate was
not installed. Physical commissioning awaits the two test devices.

### Matter service moves and eleven-hour checkpoint on December 23

The physical `5c76c9d` fleet completed eleven hours of the replacement
run with all 5,280 wired replies and 2,640 mesh replies and no health
flags. MP10 handled all observed transit. No gateway switch was seen.
The 48-hour and seven-day gates remain open.

The separate `b9561e6` candidate passed the clean host suite and
four-board Backbone TMF qualification. Report SHA-256 was
`7c1324ddcd74ff844400346d4ee3855d6ca6e5aca36adc10ecbed42417613881`.

| Board | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| s3 | 1,117,840 | `f5cb00e20e4df7283032f586f75179a4c377c6f1bdd35aaa63615825fc4ee814` |
| waveshare | 1,117,856 | `05b40ea6dfe32f8c307b9dbe3f2270a3ae98b35b74480df55be2cabea2b3043a` |
| mp10 | 1,123,184 | `7316fed49ab673d1e1136690cbf06718b16470b820fab2876db1fe4317ea071a` |
| p4 | 1,316,576 | `dbffbd600b5eda38978e7f018b15cd39ef8d26f41f8255962ffcd26c432f051b` |

The [native discovery comparison](docs/srp.md#reproduce-the-comparison)
reproduced a late address completing a lookup against the former Matter
host. The adapted responder rejected incomplete direct operational
answers and the optimized client retried successfully. The TXT-only
update test covered four outstanding browses. The Ethernet capture
checker used synthetic frames. After compiler cleanup the retained builds
passed offline replay of 48 handoffs, four restorations, 24 guarded cuts,
24 leader cuts with return and 48 DNS queries. The candidate has no
physical installation, discovery or commissioning results.

### Overlapping Matter lookups on December 23

Changing both the target and TXT exposed a remaining problem in
`b9561e6`. After a combined query failed, the pinned client could receive
old TXT before its separate SRV lookup returned the new host. In
`506158e` the [native comparison](docs/srp.md#reproduce-the-comparison)
passed 100 consecutive runs with the adapted responder. A simulated UDP
observer confirmed the order of the retry and absence of an early TXT
response. The fix covers overlapping SRV-first queries from one socket.
Reordered packets and independent requests still need separate evaluation.

The clean host and four-board build report has SHA-256
`528d190961888b4b87ea143310f0f7fa8f0fd1be19d9aeb936014d38f702826b`.

| Board | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| s3 | 1,118,432 | `a601c3413f3c52d50fb2cbb38b0e5efd8c7f12113423d712a2ad9ec34c3a6a5e` |
| waveshare | 1,118,448 | `668df022ce318c9e04517a6d85d9501658913014a84137e987513cb956a9465b` |
| mp10 | 1,123,792 | `85d0aeb181e3b0734c86b714cbe3f0e1dbac6cb957c9958062f3f80cb2b0715c` |
| p4 | 1,317,216 | `11dd82684c959669ece6cc21d0df0e042aecc558499aa002fa112f91aac6f9d8` |

After compiler cleanup the retained builds passed 48 simulated handoffs,
four restorations, 24 guarded cuts, 24 leader cuts with return and 48
synthetic DNS queries. The physical fleet continued running `5c76c9d`.
None of these new images has been tested on hardware.

### UART restoration and clock margin on December 23

At 11 h 35 min the physical `5c76c9d` run had 140 health samples,
5,560 wired replies and 2,780 mesh replies with no losses or health
flags. MP10 handled both directions. P4 uptime advanced 41,699 seconds
over 41,700.185105 seconds of host time.

The [clock model](docs/health.md#mixed-traffic-replay) also used the
117 polls of the previous interrupted attempt for timing only. With
a constant rate and 250 ms of assumed poll delay variation, P4's
modeled margin over 48 hours with three extra seconds was −2.255 to
−0.334 seconds. At 500 ms the range was −3.347 to +0.694 seconds.
These are sensitivity estimates. Keep the original duration and clock
checks and inspect the actual endpoint before starting the week.

The separate `5923f78` candidate passed clean qualification. Report
SHA-256 was `b437b00acb5a590b6294d7d3553ecc09ff2845cf08a4bddc80697d1511942636`.

| Board | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| s3 | 1,118,480 | `65fa9adb6c06f9b3f56c7a403b1968cfeb6fc5ecf9f3e2a0633d785406234320` |
| waveshare | 1,118,496 | `0f64bd7d2ea475605f4ca8f09b79214154ab7082e3b611eb08d962809bb04c50` |
| mp10 | 1,123,840 | `8969d0b8b3ab49929d57b76e31f8fbfddf4c2da9bfb91d8255cd7bb2c2668566` |
| p4 | 1,317,216 | `860fa187f3707f8e30d1e9ea8957d367e0392132735555aef9ad5330fcc7358b` |

After cleanup the [UART recovery checker](docs/health.md#responsive-uart-radio-recovery-on-the-same-host-boot)
replayed one synthetic reset and one synthetic timeout against each of
the three retained UART images. The firmware now exposes a per-boot
identifier. The checker also requires fresh transmit-power reads and two
post-recovery maximum-size IPv6 echo pairs. The fleet replay passed 48
simulated handoffs, four restorations, 48 power-cut scenarios and 48 DNS
queries. Physical radio interruption and restoration remain open.

The successful `5923f78` fleet qualification automatically removed 8,658
compiler intermediates (4,428.1 MiB). The checkout occupied about 870 MiB
afterward, a roughly 84% reduction. The retained images supported the
replays above.

### Twelve-hour physical checkpoint on December 23

The four boards running `5c76c9d` returned all 5,760 wired and 2,880 mesh
probes over 43,200.165293 host seconds. None of the 145 five-minute
health polls raised a flag. MP10 handled all observed forwarding.
This interval provides no evidence of a gateway switch.

| Board | Free heap change (B) | Free heap slope (B/h) | Minimum largest block (B) | Minimum stack headroom (B) | Minimum free Thread buffers |
| --- | ---: | ---: | ---: | ---: | ---: |
| S3 | +76 | +4.27 | 241,664 | 1,232 | 63 |
| Waveshare | +68 | +4.71 | 241,664 | 1,232 | 55 |
| MP10 | −196 | −7.70 | 241,664 | 1,232 | 65 |
| P4 | −60 | −7.23 | 303,104 | 1,792 | 65 |

Slopes use least squares against scheduled poll times. The largest
free block stayed constant on each board. The console caller had the
least stack headroom on each. Longer observation is needed to assess
whether the small declines persist.

P4 uptime advanced 43,199 seconds. With the prior 117 timing samples,
a constant rate and 250 ms of assumed polling variation, the whole-second
model puts the 48-hour margin at −2 to 0 seconds with the current
three-second delay and +7 to +9 seconds with a twelve-second delay.
The projected seven-day lag is 11–19 seconds, beyond the ten-second
limit. Assuming 500 ms of variation widens it to 7–23 seconds. Delaying
the last poll cannot correct clock drift.

The lab monitor allows one fresh attempt with the longer terminal delay
only after an isolated [P4 duration shortfall](docs/health.md#p4-duration-shortfall)
and successful preflight. It preserves the original samples and requires
a new smoke test and full 48-hour pass before the week. All acceptance
thresholds remain unchanged.

### Subtype discovery and four-board builds on December 23

Before `31fc881`, Nexus seed 1 reproduced a shared subtype browse
returning only desk through the first server despite both desk and lamp
appearing on Ethernet. With the change, both servers returned both
members and the desk-only subtype returned just desk. The stock and
adapted responders each passed their respective expectations for seeds
1–100 in both Nexus configurations. The native client also resolved a
matching Matter fabric subtype, rejected a different fabric and lost the
instance after withdrawal. These were discovery simulations.

Clean qualification of `31fc881` passed the host suite and all four
Backbone TMF builds. The report SHA-256 was
`6cd3be07fe22cb25750445796d8d288da57a98518622e0af3270e232ad02947e`.
The retained artifacts passed verification after removal of 8,658
intermediates (4,428.2 MiB).

| Board | Application bytes | ELF SHA-256 |
| --- | ---: | --- |
| S3 | 1,118,816 | `a8b1ba3db1f034c54a98222b348b97a41738226136889c9197a68b52d36489ca` |
| Waveshare | 1,118,832 | `2b9369840f5276d996584dc81f01a1b11a398a409ec5147b7a0548b6cf19750d` |
| MP10 | 1,124,144 | `bf20caaa09102383be46be8df7ebdaa1262be3faf1fe92c0a9ad98fa9104fc39` |
| P4 | 1,317,568 | `cca28f034e07de37f0ca125b8fa84783fdb5b14a1e055d0f84eba191acac7772` |

Offline replay against these builds passed 48 simulated handoffs, four
restorations, 48 power-loss scenarios and the standard split discovery
campaign. The [subtype capture procedure](docs/srp.md#separate-subtype-trial-on-hardware)
has synthetic fixtures only. The physical fleet continued the `5c76c9d`
endurance run throughout qualification.

### Thirteen-hour physical memory checkpoint on December 23

The `5c76c9d` fleet completed 157 polls over 46,800.158 host seconds
with no health flags. All 6,240 wired and 3,120 mesh probes returned.
MP10 remained the forwarding gateway. The P4 clock advanced 46,799
seconds and the other clocks advanced 46,800 seconds. The modeled
48-hour and seven-day timing ranges at 250 and 500 ms of assumed
poll variation remained unchanged from the twelve-hour checkpoint.

The [memory diagnostic](tools/soak_memory.py) excluded the first 12
polls for warmup and used 145 readings per board. Slopes use actual
uptime. Median changes compare polls 12–23 with 145–156, counting
from zero. The largest free block stayed constant on all four boards.

| Board | Free heap slope (B/h) | Median free change (B) | Median allocated block change |
| --- | ---: | ---: | ---: |
| S3 | +2.67 | +76 | 0 |
| Waveshare | +6.46 | +76 | 0 |
| MP10 | −4.45 | −156 | +1 |
| P4 | −3.89 | 0 | 0 |

MP10's hourly median allocated block count rose from 324 to 325,
returned to 324 for two hours and ended at 325. P4 returned to 446
after four hours at 447. Both declines reversed during observation.
Keep checking for sustained growth through the full run. The counters
cannot identify individual allocations or establish the absence of leaks.

### Discovery and commissioning evidence on December 23

The [studio replay](docs/discovery-trial.md#record-the-server-replies-during-renewal)
now checks the peer's registered host and service, local clear and empty
list between two live server samples. Synthetic captures rejected explicit
removal, residual registrations and overlapping queries on either clock.
Physical expiry and browser removal still need a bench run.

The [Matter controller replay](docs/matter-controller.md) previously
accepted one light's public setup packets under the other light's
addresses when the encrypted traffic differed. The regression now
rejects that substitution and accepts retries within one command.
Six simulated commissioning and control commands and four retained
commands passed with simulated gateway grants and firmware counters.
Real commissioning, actuation and recovery remain open.

### Four-board boot continuity on December 23

The clean `f919aae` Backbone TMF fleet passed the host suite, all four
builds and offline verification after cleanup removed 4,428.2 MiB.
The retained checkout used 876 MiB. The qualification report SHA-256
is `b92cde1264f4e1298046b18b8098d7c9d72afcc7fa864ac2aa2fa45d7f5f1b36`.

| Image | ELF SHA-256 prefix |
| --- | --- |
| S3 | `2dda7d2a762770bd` |
| Waveshare | `12c67e538f098a95` |
| MP10 | `fa836dc52a5a4142` |
| P4 | `74976da6b3026633` |
| Separate P4 USB recovery build | `853dd4a2b3621e47` |

The [recovery replay](tests/recovery_images.py) checked synthetic
transcripts against these images. Run it with `--fleet CHECKOUT` and
`--usb-recovery RECOVERY_CHECKOUT` after verifying the respective builds.
Four cold starts changed the host ID once. Six UART recoveries and two
USB reconnects preserved it. The [paired endurance replay](tools/soak_boot.py)
rejected a simulated P4 reboot between stages with otherwise continuous
clocks and counters. Separate synthetic trials passed 48 handoffs, four
restorations, 48 power-cut scenarios and 48 discovery queries.

The physical `5c76c9d` fleet stayed on its installed firmware. At 163
polls over 48,600.174 host seconds, 6,480 wired and 3,240 mesh probes
had returned with no health flags. MP10 carried all forwarding. P4
advanced 48,599 seconds. These images lack per-poll boot IDs on all
four boards, so the additional continuity check remains unverified
on hardware.

### Host continuity during failover replay on December 23

The [handoff campaign](FAILOVER-PLAN.md#radio-health-across-a-handoff-campaign)
and power-cut checks now compare host boot IDs against the capabilities
of each retained image. Across 138 focused tests, negative cases included
a restart between otherwise consistent rotations, a survivor reboot
during the gap between captures and an unchanged boot ID on the returning
leader. All three invalidated the corresponding replay.

Both `f919aae` and `31fc881` passed 48 simulated handoffs, four
restorations, 24 guarded cuts and 24 cut-and-return cases per fleet.
The newer images supported IDs on all four hosts. The earlier P4 image
provided no boot ID evidence. These simulations used synthetic console
and packet observations. Physical power interruption and automatic return
on the candidate remain open.

### Passive route timing at 13 hours 35 minutes on December 23

The physical `5c76c9d` run returned 6,520 wired and 3,260 mesh replies
through 164 health polls with no health flags. MP10 counted all wired
forwarding. The [route timing diagnostic](tools/soak_routes.py) found
1,076 pairs with an exact host lookup, 1,758 with a prefix lookup and
426 outside the overlapping observer windows. The table identified
the interface by name only.

| Round | Board | Sequence | RTT (ms) | Lookup | Inferred send spacing (ms) |
| ---: | --- | ---: | ---: | --- | ---: |
| 762 | S3 | 1 | 1,472.874 | Host | 1,008.231 |
| 1,028 | S3 | 1 | 1,372.626 | Prefix | 1,008.241 |
| 1,223 | Waveshare | 0 | 1,077.251 | Prefix | 1,010.040 |

These were the only replies of at least one second. All carried 1,232
payload bytes. Each pair's send spacing fell inside the 999.196–1,013.266
ms range of the other 3,257 pairs. The sampled next hop remained stable
through each slow reply. Neither the lookup category nor delayed probe
scheduling explains all three observations. Packet-level attribution
requires a capture. This checkpoint does not establish failover.

### Packet paths during mixed traffic

The [independent tap replay](docs/health.md#match-mixed-traffic-to-an-independent-ethernet-tap)
matched 23,040 synthetic wired requests and replies over 576 simulated
five-minute intervals. P4 carried every request and MP10 every reply.
Both local midnight crossings preserved the match to the host logs.
Swapping ingress paths across two intervals failed even when aggregate
gateway totals agreed. The replay also rejected a reversed arrival order
inside the clock tolerances and accepted a matching delayed first reply.

Local packet capture was unavailable on the endurance Mac. The three
physical delays above remain unattributed. No packet evidence was
inferred from the synthetic run.

### Discovery and Matter qualification on December 23

Candidate `1c03f05` includes the Ethernet reply ordering fix, cancellation
of pending discovery restarts on transient external control, and remaining
LAN record lifetimes for Thread clients. Its clean Backbone TMF builds
passed the host suite and the four artifact rechecks after compiler cleanup.
The retained report SHA-256 is
`ebf90ec97a3d4f85d553f360f8fe1194bc6b704ad0f6386bd4aa878e88001e0d`.

| Host | Candidate ELF SHA-256 prefix |
| --- | --- |
| Reference S3 | `39ba716c83343993` |
| Waveshare S3 | `3bf607d8a9f0b985` |
| MP10 | `8711a8d8ecd57139` |
| P4 | `8132f7975cc7e950` |

The [five-phase discovery rehearsal](docs/srp.md#replay-all-five-discovery-phases)
at `d3b7773` checked all four boot IDs, 48 DNS queries and four synthetic
Ethernet captures against these builds. Offline replay also passed 48
simulated handoffs, four restorations, 24 guarded power cuts, 24 leader
cuts with automatic returns, four cold boots and six same-boot UART
recoveries. These checks used generated observations and retained firmware
artifacts. The physical endurance run continued on `5c76c9d`.

The [Matter controller trials](docs/matter-controller.md) at `92b40fe`
required explicit OnOff reads. Both virtual lights switched Off through
the survivor alone, then On after restoration. The replay matched each
command's datagrams to the simulated gateway paths. In a separate IPC
trial the sleepy light abandoned a stale subscription after 62,557 ms
and 15 offline datagrams. After a local switch to On, a new controller
observed On after Check-In without actuating the light. An independent
immediate status attempt after losing CloseSession recovered in 63,374 ms.
The simulator drove wakes in the immediate trial.

At `fae2551`, the controller and transit suites passed with four direct
controls matched to a single simulated handoff capture and independently
delimited command windows. Delaying the virtual controller by 1.4 seconds
had reproduced an early wake outside the recorded Off command. Both split
and symmetric trials passed with that delay after the fixture waited for
UDP and Check-In registration before waking the sleepy light. The physical
[replay procedure](docs/matter-controller.md#single-capture-handoff-check)
also requires frames bracketing the watch and final command, plus separate
review of tap drop counters.

Physical acceptance still requires the candidate on the bench, independent
path and discovery observations, and commissioning and control of the real
always-on and sleepy lights. The simulation times are not hardware limits.

### Automatic return preflight on December 23

Firmware `02ecd1d` adds a read-only `lab boot check` for a selected
leader before power loss. It compares the saved dataset, current routing
session, OMR configuration and effective RIO preference. Host tests
exercised stale settings and read failures without modifying the saved
profile or starting Thread. The host suite and four clean Backbone TMF
builds passed. Cleanup removed 4,432.7 MiB of compiler outputs.
The retained artifacts passed a second verification. The qualification report
SHA-256 is `a05776699b9ce9925549005e810f97d9452b1e60e9de84d1903a2a251b4b4d6e`.

| Host | ELF SHA-256 prefix | Application bytes |
| --- | --- | ---: |
| Reference S3 | `1ca8a22cd8b8502d` | 1,119,488 |
| Waveshare S3 | `1a361ebdb625bb24` | 1,119,520 |
| MP10 | `cb87109109fa1393` | 1,124,816 |
| P4 | `48cc0e57ff6f76a3` | 1,318,464 |

The [power matrix replay](FAILOVER-PLAN.md#replay-four-board-power-loss-and-return)
at `2015f46` checked all 24 synthetic cases against those builds.
Each case deliberately lost 26 replies during leader loss and recovered
with no missing replies in the return train. The fixture supplied
console data, power edges, host logs and Ethernet frames. Offline
checks also passed 48 simulated handoffs with four restorations and
48 discovery queries with all four boot IDs.

The offline installation comparison found matching factory layouts on
all boards. Historical backups differ from the installed applications.
Fresh readbacks remain necessary before changing firmware. The physical
fleet continued its endurance run on `5c76c9d`.

### Factory backup rehearsal on December 23

The [maintenance helper](README.md#collect-current-factory-backups-during-attended-maintenance)
found four distinct chip identities in the original installation logs.
A simulated loader supplied retained baseline images and generated slot
padding for 24 reads across the four board profiles. The receipt check
and comparison with the pinned `02ecd1d` report passed. Tests rejected
swapped devices, differing reads, incomplete backups and changed radio
versions. No console was opened. The current slot contents and physical
bootloaders remain unverified.

### Recovery checks on December 23

Candidate `8a65ef1` checks the five-second promotion deadline before
each queued packet returns to lwIP. A slow first output no longer lets
the next request through at or after the cutoff. The boot profile check
requires ready routes and an unchanged discovery epoch. Automatic mDNS
checks the sampled link-local address again before opening its socket.
Host regressions reproduced all three failures before the fixes.

The clean fleet run passed the host suite and all four Backbone TMF
builds. Automatic cleanup removed 8,660 intermediates (4,432.8 MiB),
leaving an 881 MiB checkout. The retained report SHA-256 is
`09ea87c966c78fdef3b903e35d1c549646feb8d649834f9e4cdc5612dd7f3163`.
The new `--replay` option verified the same report across 24 synthetic
power cuts and returns, 48 handoffs with four restorations and 48 DNS
queries. The backup rehearsal also passed with 24 simulated reads.
These runs did not flash the boards or read their current slots.

The weighted Nexus harness released young requests at 4,999 ms and
cancelled them at 5,000 and 5,001 ms. Both default and board timer runs
passed 400 matched leader-loss pairs each. With board timers, the
experimental notification recovery produced an earlier reply in 196
pairs, the same arrival time in 200 and a later reply in four. The
largest delay was 597 ms at seed 94 with zero settling time. No pair
lost an additional probe. These are simulation results.

At 15 hours the physical soak on `5c76c9d` had 181 samples, 7,200 wired
and 3,600 mesh replies with no reported health issues. MP10 was the
only observed gateway. The soak was still running. Candidate power loss,
return and discovery on hardware remain open.

### Cold-start and discovery checks on December 23

Candidate `ee9880a` fixes an Ethernet startup race. A loss of carrier
between two link reads could record a six-second timeout without waiting.
The host regression observed a retry after one second on the old code.
The corrected worker stayed in the same attempt during a 200 ms bounce
and exhausted all 60 polls on sustained loss.

The clean host suite, all four Backbone TMF builds and the retained
artifact recheck passed. Compiler cleanup removed 4,432.8 MiB. The
report SHA-256 is `b22dfc638f8f8a2f3c013af5f3eee38046021957ccf7c292d5bf934ac2ff6fd6`.
Pinned simulations covered 24 power cuts and returns, 48 handoffs,
48 discovery queries and four cold starts. A separate replay covered
six same-boot UART recoveries. No firmware was installed.

The [cold-start collector](docs/health.md#cold-start-replay-on-one-gateway)
checks the live boot profile before the attended power cut and again
around the probes. The stricter replay at `14d482f` passed the four
simulated starts and rejected stale checks, changed grants and inconsistent
boot histories. The [discovery replay](docs/discovery-trial.md) at
`915bf0a` requires an uninterrupted service through the first complete
update browse. It rejects ambiguous replacement ordering and missing
cache flushes. The candidate's native simulation took 797 ms to advertise
and 76 ms to answer the first browse.

The physical run on `5c76c9d` reached 15 hours 15 minutes with 7,320 wired
and 3,660 mesh replies, no health issues and only MP10 forwarding.
At the 15-hour 5-minute checkpoint, three large wired replies had taken
at least one second. None of the four largest free heap blocks had
shrunk since the first hour. MP10 free heap was down 192 bytes, with
324–326 allocated blocks observed after warmup. The installed firmware
provides no MAC or Spinel counter coverage. The run cannot establish
physical cold-start recovery or service updates on the candidate.

### Matter recovery and fleet qualification on December 23

Firmware `0931535` closes a Matter forwarding grant if a gateway acquires
the controller address or either light's address. Removing that address
does not reopen the grant. Five lwIP variants passed the regression.
The full host suite, four Backbone TMF builds and retained artifact
recheck passed. Cleanup removed 4,432.9 MiB and retained an 882 MiB
checkout. The fleet report SHA-256 is
`be3d8af59450dd9d16674c745477de768080f355b30b2bf785313403816dc614`.

Synthetic replay covered 24 power interruptions and returns, 48 handoffs,
48 discovery queries, four cold starts and six Matter commands on each
of 12 ordered gateway pairs. The later [parent observation replay](docs/sleepy-child.md#replay-parent-observations-with-command-and-grant-logs)
at `843ff28` also passed all 12 pairs using the same retained images.
It matches the sleepy light's address in both child tables and checks
the child's extended MAC across captures. When present, the always-on
light must occupy a distinct receiver-on child entry. These are simulated
command records and parent tables. The two physical lights remain required.

At 15 hours 40 minutes the installed `5c76c9d` fleet had 189 samples,
7,520 wired and 3,760 mesh replies with no reported health issues. MP10
was still the only forwarding gateway. With a three-second final delay
and 250 ms assumed polling variation, the current P4 samples alone
allowed a modeled 48-hour margin of −3 to +3 seconds. Including 117
earlier samples for clock calibration narrowed this to −2 to 0 seconds.
At 500 ms the combined range was −3 to +1 second. No previous traffic
counts toward the current run. Only the measured endpoint can qualify it.

### Synchronized handoff and cold-start replay on 23 December

Using the retained `0931535` fleet and the independent report digest
above, [tap replay](tools/handoff_taps.py) matched 48 synthetic Ethernet
captures to their console trials. All 1,440 small probes received replies.
The final two exchanges used the survivor in all 48 trials and all 24
staged guards used it before withdrawal. With the fixture switching at
sequence 10, each immediate trial sent one more request via the old
gateway after the zero-lifetime advertisement. The staged trials sent
none after it. These timings were scripted. A wrong report digest failed.
[Cold-start replay](tools/cold_fleet.py) also verified four separate
simulated trial windows on the same candidate. These checks exercised
the evidence collection format offline. Physical handoffs and power
cycles remain open while the installed fleet runs its endurance test.

At 15 hours 45 minutes the running fleet had 190 samples, 7,560 wired
and 3,780 mesh replies with no reported health issues. The new
[clock diagnostic](tools/clock_limits.py) reproduced the existing model
on all four hosts. With 250 ms assumed poll variation and three seconds
of final delay, both bounds of the narrower P4 projection depended on
earlier observations. The lower bound came from earlier sample 94 and
current sample 107, the upper from earlier 91 and current 114. The range
remained −2 to 0 seconds. Only a zero margin in that range would meet
the duration threshold. This is a projection while the run is in progress.

### Ethernet recovery experiments on 23 December

The [cable replay](FAILOVER-PLAN.md#replay-a-shared-prefix-ethernet-cable-pull)
matched synthetic tap and host logs in both directions with 8 and 1,232
payload bytes. Each scripted 40-request train had two losses, a 3 s
maximum receipt gap and the first survivor receipt 2.525 s after the
pull. Each had ten round trips through the restored gateway. These are
fixture expectations. The physical two-gateway pull remains open.

Separately, [600 radio-only Nexus runs](docs/renumbering.md#probe-timing-around-cable-return)
tested an OMR change with a sleepy child. Automatic preference delivered
300 of 300 probes. With the returning gateway set high, the survivor
rejected 133 of 300 replies after its route changed. The full 14-offset
rerun includes those three timings. Automatic preference delivered all
1,400 probes. Forced high preference delivered 396, rejected 804 replies
and rejected 200 requests at ingress. These totals weight each scripted
timing equally. They do not measure macOS gateway selection or predict
the physical outage duration.

The full host suite and the 24 simulated power-loss and return trials
against the retained `0931535` builds passed. Power replay reports
unanswered requests sent before the cut separately from later losses.

At the 16-hour physical checkpoint the installed `5c76c9d` fleet had
193 samples, 7,680 wired replies, 3,840 mesh replies and no health flags.
Only MP10 forwarded wired probes. Over the 181 post-warmup samples,
the largest free block stayed constant on each board. MP10's minimum
free heap decreased by 240 bytes. Its median allocated block count
increased by one between the first and last twelve post-warmup polls.
P4's free heap slope was +1.54 bytes per hour. Continue checking the
full run before drawing conclusions about memory or clock stability.

### Cable return through different gateways (offline)

[Console and wire replay](FAILOVER-PLAN.md#correlate-cable-loss-with-both-consoles)
passed 48 synthetic trials using the retained `0931535` image identities.
Each of 12 ordered gateway pairs ran both 8 and 1,232 byte payloads with
two scripted return paths. Both paths delivered 38 of 40 replies and
ended with 13 consecutive timely replies after the fresh advertisement.
In 24 trials A carried the final ten requests and replies. In the other
24, A carried the same ten requests but B returned all ten replies.
Only the first group established a round trip through A after reconnect.

The checker rejected mismatched console histories, early forwarding
counts even when totals matched, and changed boot or route settings.
These fixtures test evidence interpretation. Physical cable loss,
gateway selection and recovery timing remain open.

### Sleepy return and discovery timing on 23 December (simulation)

Two runs of the [3,200-case radio-only Nexus comparison](docs/renumbering.md#sleepy-polling-during-cable-return)
gave identical summaries. Automatic preference delivered 1,600 of 1,600
NEW probes. With A reclaiming OLD at high preference, 427 arrived,
773 replies were rejected and 400 requests were rejected at ingress.
At reconnect, forced-high delivery ranged from 100/100 at a 250 ms
external poll setting to 0/100 at both 2,500 and 5,000 ms. The timing
of the child's poll relative to B's route change affects the result.
Keep automatic preference as the control in physical recovery trials.

The [short-lease split discovery trial](docs/srp.md#check-short-leases-in-nexus)
passed 100 seeds each with radio only and with TREL enabled. Both
gateways retained both services past the initial lease and reported only
the surviving service after explicit removal and again more than 180
seconds later. The four-profile synthetic rehearsal also passed all 48
queries against the retained `0931535` image identities. The live
runner now checks the departing publication's TTL before removal.
Separate offline replay rejected a renewal 61 seconds after silent clear
even when the server deletion and LAN goodbye agreed with that renewal.
Physical service publication, update, expiry and recovery remain open.

### Survivor refresh timing and missed discovery withdrawals (Nexus)

The [survivor refresh comparison](docs/renumbering.md#survivor-refresh-timing-during-reconnect)
ran twice with identical results across five sampling phases. Automatic
preference delivered all 2,000 probes. Forced high preference delivered
572 of 2,000. B rejected 800 requests at ingress and 628 replies after
switching prefixes. When measuring a physical outage, record the time
each router applies a new route as well as the carrier change.

In [400 missed-goodbye trials](docs/srp.md#missing-the-removal-announcement)
a fresh Thread browse through the other gateway could still return the
removed name. A 30-second lamp TTL reduced median LAN staleness from
about 101 to 20 seconds in both configurations. Positive lamp PTR records
rose from four to eleven per run. These measurements used simulated
publishers and packet loss. The physical discovery trial remains open.

### OTA selection after failed startup on December 23

The [SDK reset replay](docs/ota-rollback.md#replaying-the-result-checker)
passed 312 selection cases and 228 synthetic result checks. Failed
startup, a missing requested restore task, an unavailable radio and
a radio timeout all returned to the confirmed slot with INVALID.
A checkpoint exactly at 120 seconds left ABORTED after reset. Repeating
a rejection or interruption from the same baseline left the entire 8 KiB
metadata area unchanged in 24 repeats. Keep independent evidence of
staging and candidate startup for each physical attempt.

MP10 OTA, P4 OTA and P4 OTA recovery qualified at `be38c02`. Their ELF
digest prefixes were `e3e85e2cff5d2c8b`, `32525dbf0b7c9c54` and
`0160316415f72400` respectively. The SDK, patch, bootloader and table
matched the corresponding `bbc3d3d` reports. Both that pair and the
earlier `75ac890` / `bbc3d3d` pair passed 336 host replays each.
The replay used retained binaries for identity and simulated flash
and status captures. The optional `--live-profile` check rejected
simulated profile matches attributed to older images lacking the command.
Physical rollback and live route restoration remain open.

Separately, the installed `5c76c9d` fleet reached 201 polls over
60,000.177 seconds without health flags. All 8,000 wired and 4,000
mesh probes returned. MP10 carried all wired forwarding. The passive
route comparison found 1,358 host lookups, 2,216 prefix lookups and
426 uncovered pairs. The three slow replies from the 13-hour-35-minute
checkpoint remained the only replies of at least one second. The run
was still in progress and did not exercise a gateway change.

### First request after Ethernet loss on December 23

In the [radio-only takeover experiment](docs/renumbering.md#address-resolution-immediately-after-cable-loss)
the wired host sent through the survivor as soon as the child preferred
NEW and the survivor advertised it. With five-second polling, 72 of
100 automatic and 98 of 100 custom OMR trials reached the survivor but
timed out during Thread address resolution. In each of those 170 trials
the parent first listed NEW after the send. With the board query timers,
retries recovered about 20 seconds after the initial request. In paired
runs a single child echo to the survivor at timeout reduced that to
about five seconds. The simulator controlled next hops and sampled
parent registration. Physical timing and device behavior remain open.

In [paired UDP trials](docs/renumbering.md#udp-service-after-a-sleepy-address-query-times-out),
all 185 timed-out cases per timer configuration recovered ping at the
same time with immediate, missing or late permission for NEW. With no
grant, zero reports or commands passed. A late grant delivered only a
fresh report and its return command. The 9,600 Nexus runs include the
controls. The offline parent and gateway timing checker has synthetic
coverage. Neither result establishes physical Matter recovery.

The [controller-only extension](docs/renumbering.md#controller-commands-without-a-child-report)
brings the full matrix to 14,400 Nexus runs including those controls.
With the ESP timers and a silent child, all 2,592 commands submitted
during backoff in the early-only schedule went undelivered. A fresh
command at eligibility reached the child in 185/185 timeout cases.
When UDP was the first request and the LAN retried every ten seconds,
415 of 600 exchanges completed on the first attempt. The remaining
185 completed on the third attempt with ESP timers and the second with
stock timers. The offline replay matched synthetic controller logs,
tap packets and console observations on all 12 ordered gateway/parent
pairs for each of two retained builds. Hardware timing remains open.

At 17 h 15 min the separate physical soak on `5c76c9d` had 208 polls,
8,280 wired replies through MP10, 4,140 mesh replies and no health
flags. The largest free block remained constant on each board across
196 post-warmup polls. MP10's minimum free heap was still 240 bytes
below its post-warmup starting value. With 250 ms assumed poll skew
and a three-second final delay, the current run alone projected −3 to
+3 seconds of P4 uptime margin at 48 hours. Only the final observations
can establish the duration. These measurements include no handoff.

The [split discovery replay](docs/srp.md#four-board-split-registration-trial)
now requires traffic on both gateways during publication, restart and
withdrawal. Two retained fleets (`0931535` and `ee9880a`) each passed
48 synthetic DNS queries and four simulated LAN captures. The physical
trial still requires independent taps and console observations.

### Matter commands during a simulated 18-second outage

In [ten timed Matter.js trials](docs/application.md#missing-matter-acknowledgements),
the controller sent its final retry within 2.4 seconds. When all
requests disappeared, the light stayed Off. When all replies disappeared,
the light switched On. The controller reported the same error in both
cases. A fresh read on the original fabric distinguished them.

The bench CLI now warns of an unknown outcome after a failed
invocation. The separate fresh-process test counted one actual On
with all replies withheld and verified recovery via status before Off.
Group status also reads each endpoint explicitly. With simulated
single-listener delivery, status found the mixed states in both
directions and the controller refused another group actuation.
The trials used virtual lights. Physical commissioning, sleepy wake
behavior and independent observations of the two lights remain open.

## Evidence for every milestone

- Run [host tests](tools/test.sh) and [firmware verification](tools/verify.py)
  for each candidate. Record the ESP-IDF, OpenThread, lwIP, Ethernet driver
  and RCP versions with the exact application digest.
- Distinguish simulated tests from physical tests. Retest the packet path
  after changing SDK, hardware or transport.
- Use spare hardware and attended USB flashing. Keep datasets, keys,
  packet captures, device backups and raw console logs out of public reports.
