# Portable OpenThread Border Router for ESP32

This project aims to connect Ethernet and Thread networks over IPv6 across
multiple ESP32 host boards and compatible radios. It uses upstream
OpenThread, ESP-IDF and lwIP without Espressif's precompiled
`libopenthread_br.a` library. The first bench setup pairs an ESP32-S3
with a W5500 Ethernet controller and an ESP32-H2 running UART Spinel.

The experimental [SONOFF Dongle-MP10 profile](boards/mp10.defaults) uses
an ESP32-S3, CH390 Ethernet and a TI CC2674P10. It replaces the C6 on the
current bench. [Build instructions and radio results](docs/mp10.md) cover
the first host conversion and bidirectional Thread test.

The separate [P4 and ZBT-2 experiment](experiments/p4-router/README.md)
uses the [shared USB radio transport](https://github.com/romanstanek/esp-thread-usb-rcp)
and IP101 Ethernet. A revision 1.0 host reached Thread leader and passed
wired IPv6 checks. The Mac received 30/30 replies from a separate C6
through automatic P4 routing on each of two USB transport revisions.

**Automatic IPv6 routing is experimental.** Run [the automatic route test](#automatic-route-test)
on an isolated link. The manual baseline is still available after a reboot.

**Physical forwarding verified.** A Mac mini learned a Thread route over
Ethernet and reached an independent ESP32-C6 through the S3/H2. Recovery
after cycling the C6 interface passed [direct Thread and wired retests](#c6-interface-recovery)
with patched peer firmware.
See the [roadmap](ROADMAP.md) for remaining tests and the
[route expiry procedure](FAILOVER-PLAN.md#measure-route-expiry) for
comparing captured advertisements with macOS routes.

## Bench results on December 20, 2026

### Two source-built border routers

Both S3 hosts ran this project with their existing UART H2 radios on
one isolated VLAN and one channel 20 Thread partition. The patched C6
was the destination. For the controlled withdrawals, host application
SHA-256 digests were
`2ca75c9d9e548a9b2b7d31fe4f1edb3329de9dc3ce129d392ed238b9156e58ef`
(Espressif) and
`57547f606120ac39f29b9131238d1667dce82e587206eec60b7964dd3d275277`
(Waveshare). Full flash backups and application readbacks were verified.

Start Espressif as leader with `lab auto`, join Waveshare to the same
dataset and wait for router promotion (or request `ot state router`).
Run `lab auto` on Waveshare and set `ot br omrconfig custom <leader-OMR/64> low`
there for a stable shared prefix. Check both publisher IDs in Network
Data before testing. Use `ot br rioprf low` or `high` on Waveshare to
select the initial gateway, then confirm the actual host route.
These trials reapplied runtime settings after each reboot. Newer firmware
has an [opt-in startup profile](#unattended-lab-startup).

| Controlled withdrawal with 1 Hz probes | First gateway change | Replies | 1,280-byte probes on survivor |
| --- | ---: | ---: | ---: |
| Espressif to Waveshare | 1.54 s | 14/15 | 3/3 |
| Waveshare to Espressif | 1.82 s | 13/15 | 3/3 |

An earlier run on the first dual-router build delivered just 3/15.
The Mac still had a preferred Ethernet address from the previous network.
Waveshare rejected probes from that old prefix (0/2) and accepted the
current prefix (3/3). Reconnecting the Mac cleared the stale address.
The table uses normal source selection after that reset. Forwarding still
accepts only the currently favored pair of /64s.


#### Failover with the partition and idle-boot guards

The latest bench run used the same isolated Ethernet link, C6 and shared
OMR. Both S3 applications passed readback verification. Their SHA-256
digests were
`8ef905c14be3f6298e283c246c3a3be90fa6c54e382eeca07f822db88d691014`
(Espressif) and
`8681c29bb52ee96fcfd7104d074515049532140a73ca15412fe9f2d1e2331364`
(Waveshare).

A lone Espressif leader with `lab auto` armed had no OMR or external
route in Network Data, zero ND sends and a disabled routing manager.
The Mac had no lab route. Once the C6 and Waveshare joined, all three
reported the same partition. Both routers published the shared prefix.

| Event | First observed gateway change | Missing 1 Hz probes at switchover |
| --- | ---: | ---: |
| Waveshare `ot thread stop` | 1.6 s | 1 of 15 |
| Waveshare S3 reset | 27.7 s | 27 (9–35) |
| Espressif S3 reset | 29.2 s | 33 (9–41) |

For resets, the first nine probes succeeded before loss. Timing starts
at the reset command with roughly one-second route sampling. Each rebooted
board stayed idle. Both switches occurred without intervention and the
survivor answered 3/3 separate 1,280-byte probes. These short trials
measure host reset behavior. They do not qualify physical power loss,
route expiry or the longer trials in [the test plan](FAILOVER-PLAN.md).
About 123 seconds after the Espressif reset, Waveshare became leader.
The partition changed and the C6 reattached as a child. During requalification
the Mac briefly selected the cached Espressif next hop again. Probes
130–146 were lost. The Mac returned to Waveshare and replies resumed at
147 without intervention. A separate 1,280-byte test passed 3/3 after
election. Keeping an idle board silent does not purge cached host routes.

The Thread stop trial measured host routes and counters. It did not
capture the withdrawal packet on the wire.

Repeating the same-name dataset swap reproduced the split. The restored
Espressif formed a lone partition, but its routing manager stayed disabled
with no OMR or external route in Network Data. The Mac kept using Waveshare,
which shared the C6 partition. All three 1,280-byte probes succeeded during
the swap and all three succeeded after restoration. The guard prevented
the dead route. It did not merge the partitions.

#### Physical leader power loss with the guards

On commit `0a480a5`, the Mac sent one probe per second to the same C6
address over the isolated Ethernet interface. Both routers published the
same OMR. The Espressif was the leader and selected gateway. Removing
its USB power also powered down its H2. Ethernet stayed connected.
Times below are relative to USB disappearance, sampled about once a second.

| Event | Observed time | Missing probe sequences |
| --- | ---: | --- |
| Mac switched to Waveshare | 6 s | 102–111 (10) |
| Waveshare became leader | 126 s | 226–241 (16) |

The C6 joined the new partition as a child. While Waveshare requalified
the partition, the Mac selected the powered-off next hop for about 12 s.
The gateway returned to Waveshare and replies resumed without manual
intervention. Separate 1,280-byte probes passed 5/5 before the pull,
3/3 after the first switch and 3/3 after the election. This run showed
automatic recovery with two distinct interruptions. The route samples
do not establish the lifetimes advertised on the wire.

Power returned after about 272 seconds. The Espressif booted idle and
Waveshare answered 3/3 full-size probes. After an explicit Thread start
and router promotion, all three nodes reported the same partition.
Starting `lab auto` on Espressif restored both OMR publishers. The Mac
switched back, missed probe 419 and received 5/5 full-size replies.
Both routers listed each other as peers. The return required operator
commands even though the initial failover recovered unattended.

#### Reverse physical power loss

Waveshare started as leader and preferred gateway with the same shared
OMR. Disconnecting the console USB alone left the board powered. It still
replied to link-local pings and forwarded C6 traffic. Removing its second
power cable extinguished the LEDs with Ethernet still connected. Timing
below uses the loss of direct Waveshare replies, not USB disappearance.

The Mac switched to Espressif about 17 seconds later. Probe 87 was lost,
88 succeeded and 89–108 were lost. Espressif became leader about 126
seconds after power loss. The C6 reattached as a child. The Mac briefly
selected the powered-off gateway again for about 14 seconds. Probes
214–230 were lost, and replies resumed at 231 without intervention.
Separate 1,280-byte probes passed 5/5 before power loss, 3/3 after the
first switch and 3/3 after election. Both physical trials reproduced
the second interruption, whichever board took over.

Restoring both cables left Waveshare idle. Espressif answered 3/3
full-size probes. After starting Thread and promoting Waveshare to router,
all three nodes shared the new partition. Enabling automatic routing and
restoring the shared OMR and high route preference moved the Mac back to
Waveshare. Probes 420–421 were lost, then 5/5 full-size probes succeeded.
Both routers saw each other as peers and published the same OMR.

#### Preserving packets during leader election

The current trial keeps the existing promotion guard and avoids clearing
the address cache. For up to five seconds after direct promotion, the
worker can restart pending queries for the current OMR once a neighbor
returns. All pending queries must qualify. Two attempts are allowed at
least 750 ms apart. The small C++ adapter in [election.cpp](main/election.cpp)
uses an internal OpenThread API compiled with the pinned core. Verify it
when changing SDK revisions.

Restarting queries alone left one missing sequence in a Waveshare
takeover. The Ethernet input path now holds up to four approved requests
while the promoted router waits for a neighbor. It copies at most 1,280
bytes per packet and releases the original Ethernet receive buffers.
Requests held for three seconds or more are discarded. Before each
reinjection, the router also checks the original five-second promotion
deadline. If an earlier packet stalls until that deadline, the remaining
packets count as cancelled even if they are under three seconds old.
Delivery goes
through normal lwIP input again to check the route, destination, link and
hop limit. A session change invalidates the batch. No replies are
synthesized. The queue can introduce latency and overflow under load.

The latest changes wake the worker on promotion. A router
neighbor or a new child ID allows immediate recovery. If only previously
attached children remain, the worker waits 1.5 seconds before accepting
them. While the favored OMR is missing, transit closes and the existing
batch can wait within the original election and packet deadlines. The
December 21 reset tests used these changes.

#### December 21 controlled resets

Both S3 hosts had verified full backups and application readbacks. Each
trial started with a shared OMR, the C6 as a router and the selected
gateway as leader. The Mac sent 205 probes at 1 Hz using normal source
selection on en0. Only the selected S3 was reset about 31 s into each run.
The H2s stayed powered.

| Reset host → survivor | Lost at handoff | Longest reply gap | Lost at election | Late election reply | 1,280-byte follow-up |
| --- | --- | ---: | ---: | --- | ---: |
| Espressif → Waveshare | 31–57 (27) | 28.118 s | 0 | 157 at 1,818 ms | 5/5 |
| Waveshare → Espressif | 32–57 (26) | 27.122 s | 0 | 159 at 1,341 ms | 5/5 |

All other sequences arrived. In both runs, the survivor counted four
requests before its first reply and the C6 reattached as a child at
election. Neither election met a one-second deadline. A single trial
in each direction cannot establish an improvement or isolate the effect
of individual fixes. Duplicate addresses, transient OMR loss, Ethernet
flaps and retained children were covered in host tests only on this build.

After Espressif withdrew at cleanup, macOS again selected the idle
Waveshare for the shared /64. Rejoining Waveshare and issuing a connected
`lab stop` removed the route. This was assisted cleanup. The natural
expiry time was not measured.

Application SHA-256 digests were
`b220ad97a6ee2bdca15d2f3b9df59579e72ab72a8154cd319a42c525f2f9064d`
(Espressif) and
`ba1b3dd0396ea79e51eebe95d25b9318e9b33702c65fb44141b3387d19bd5bf1`
(Waveshare).

#### Earlier buffered reset trials

The first buffered S3 reset trial per direction used the same shared OMR and a C6
starting as a router. Both survivors stayed selected through election,
both C6 reattachments were as a child, and all election sequences were
received. The separate initial handoff still lost traffic.

| Promoted host | Initial lost sequences (1 Hz) | Election losses | Slowest reply near promotion | 1,280-byte probes after election |
| --- | --- | ---: | ---: | ---: |
| Waveshare | 31–55 | 0 | 939 ms | 5/5 |
| Espressif | 31–58 | 0 | 1,275 ms | 5/5 |

With Espressif taking over, the interval between replies 152 and 153
was 2.25 seconds. Clients with a one-second timeout can still fail.
Neither run logged an address query restart, so these runs exercise
the buffer but do not establish the benefit of additional retries.
Repeat under load and with actual power removal. Application SHA-256
digests were `6090ccacfcf18eb6c5226f20853b5c2f74dc2bcbb1413fe4016b93bfedf63228`
(Espressif) and
`7938114bc53c98d2ac28aab0875e5fdb81bccfe701b9e810518116dbeec55270`
(Waveshare).

After the first trial, the buffer gained per-packet expiry and stale
batch eviction. A neighbor first seen at or beyond the five-second
deadline now starts a fresh qualification period. This prevents the
queue from staying blocked indefinitely. The final reset trials used
the same setup.

| Promoted host | Initial missed probes | Election misses | Late election reply | Full-size probes after election |
| --- | ---: | ---: | --- | ---: |
| Waveshare | 29 (31–59) | 0 | 161 at 1,497 ms | 5/5 |
| Espressif | 21 (32–52) | 0 | 162 at 1,011 ms | 5/5 |

Both promotions kept the same Ethernet gateway and route readiness.
The election loss column covers the five-second promotion window.
Espressif also missed one later probe (188), about 25 seconds after
promotion. The C6 had returned to router mode by the next check. The
cause of that isolated loss is unknown.
One reply in each election arrived after the one-second deadline.
The four missing sequences from the previous build were eliminated in
these trials, but a one-second service deadline was not met. Repeat the
physical power pulls and test sustained traffic before qualification.
Final application SHA-256 digests were
`b81abd9b9810f4c7c5ce4da0ece5b2c56a2e724eb1330557c13e360f27ec17ff`
(Espressif) and
`1aa8c20ec527b5aeb56f2a2cfa73fc549384ee6137750f7f4627dddba5e2451a`
(Waveshare).

#### Earlier leader election with a bounded retry

The follow-up used S3 resets with the shared OMR, one probe per second
and a C6 initially operating as a router. An established router promoted
directly to leader on the same dataset keeps its running routing manager
for up to five seconds while neighbors return. A new isolated leader
still has to qualify. Holding the manager alone kept the Mac on Waveshare
but lost 19 consecutive probes during election.

OpenThread clears address mappings on leader promotion. An unanswered
query can wait 15 seconds before retry. For eight seconds after promotion,
once a neighbor is present, the firmware permits one early retry by
clearing the EID cache only if every entry is a timed-out query for the
current OMR. Live queries and usable mappings prevent this operation.

| Reset leader | Initial missed sequences | Election misses | Post-election 1,280-byte replies |
| --- | --- | --- | --- |
| Espressif | 31–60 | 160–163 | 3/3 |
| Waveshare | 31–60 | 157–160 | 5/5 |

Neither trial showed a gateway switch back to the idle host during
election. Espressif logged both the promotion and retry when it took
over. The C6 reattached as a child in each trial. Four probes were
still lost in each election. These are single trials per direction.
Physical power loss on these images and uninterrupted recovery remain
unverified. Application SHA-256 digests were
`d35e9ed60061c3118f0c5cfbe3892e3fca895932ff7677f3e5c716de731e2dd4`
(Espressif) and
`df2117a4f0e05185fd56a3ce630c74867b930e7b4d592b8f721cfa51190f1f27`
(Waveshare).

#### Earlier leader loss and recovery

With the controlled-withdrawal images above, removing power from the
Espressif caused two outages. The Mac switched gateways after about
10 seconds. Probes 53–72 were lost, then 73–178 succeeded. About 126
seconds after power loss, Waveshare became leader and automatic routing
stopped. A manual `lab auto` was needed. A short test would have missed
the second outage.

The next build checks the saved active dataset byte for byte when
OpenThread signals an active dataset change. A duplicate notification
can accompany leader election. A changed or unreadable dataset still
cancels automatic routing. The application SHA-256 digests are
`119ae93edb3ab51324354ef0c3ac087dc4b4a4e0709593de606bf94ffb9fe715`
(Espressif) and
`41894048ab964a73eaaa8d8b8da4fea112ca6169a97d8e56a7d74fc8e5fdd866`
(Waveshare).

With the updated images, resetting the Espressif S3 left it idle but
reachable on Ethernet. The Mac still selected it after 36 seconds, and
its denied counter increased. Holding it in the bootloader then took the
host offline. The Mac switched to Waveshare about 19 seconds later.
The first gap was probes 7–64. This was an assisted switchover.

Waveshare became leader about 133 seconds after reset. Routing stayed
enabled and the C6 reattached as a child on the new partition. Probes
138–155 were lost at 1 Hz. Replies resumed at 156 without intervention.
After the Espressif rejoined as a router and routing was explicitly
started, both boards listed the other as a peer. The Mac switched back
to Espressif and missed probes 196–198.
Separate 1,280-byte probes passed 3/3 before election, failed 0/3 during
the gap and passed 3/3 afterward. This trial tested leader election after
a host reset. Repeat the physical power pull on these images separately.

#### Earlier same-name dataset replacement

With Waveshare still running, the Espressif stopped Thread and joined a
temporary dataset with the same name and a different extended PAN ID.
`lab auto` rejected activation and forwarding remained disabled. Restoring
the original dataset allowed activation, but the Espressif formed its
own partition. Both boards reported leader with different partition IDs.
The Mac selected Espressif and received 0/3 replies. Withdrawing that
route restored 3/3 full-size replies through Waveshare. Restarting Thread
on Espressif alone did not reunite the partitions during the test.

Before enabling a second border router, compare `ot partitionid` on
both routers and the peer. Matching datasets and a ready route do not
prove that the destination is reachable. Live dataset replacement remains
unqualified.

### Automatic routing over direct Ethernet

The Mac mini used Wi-Fi for its default route and a direct 100 Mbps Ethernet
link to the W5500. Before `lab auto`, Ethernet had only a link-local IPv6
address. macOS subsequently configured an address in
`fdbf:62eb:40e8:8060::/64` and learned `fddf:e554:be7d:1::/64` via the
S3's link-local gateway on `en0`. No static address or route was added.
The C6's target address was absent from the S3 address list. The firmware
was the same verified `b1b8170` image described below, application SHA-256
`0ce20b1e3f0015b2f6cdc8d61e5a720dbb8e8d7ee04d3d1abb0b986e609764d5`.

| Mac to C6 test | Replies | Mean RTT | Request / reply counter changes |
| --- | --- | --- | --- |
| Initial automatic route | 5/5 | 49.642 ms | +5 / +5 |
| C6 Thread and interface down | 0/3 | — | +3 / +0 |
| After C6 interface restart and reattachment | 0/5 | — | +5 / +0 |
| After first routing manager restart | 5/5 | 37.969 ms | +5 / +5 |
| After a second C6 interface cycle, across three batches | 0/13 | — | +13 / +0 |
| After second routing manager restart | 3/3 | 37.329 ms | +3 / +3 |
| C6 Thread stopped, interface up | 0/3 | — | +3 / +0 |
| C6 Thread restarted, interface stayed up | 5/5 | 50.289 ms | +5 / +5 |
| 1,280-byte IPv6 packets (1,232-byte ping payload) | 3/3 | 435.690 ms | +3 / +3 |

Successful replies arrived with hop limit 254. Final counters were 45
requests, 21 replies and zero policy denials. With the C6 interface cycled,
the C6 reattached and retained its preferred address, but forwarded replies
did not resume during the probes. Direct C6-to-router pings still worked
during the second failure. Restarting the routing manager restored transit
both times. The Thread-only test below isolated a peer-side failure.

Each `lab stop` withdrew the Thread route and deprecated the Mac's Ethernet
address. The W5500 driver reported multicast filter removal errors during
shutdown. The Mac still removed the route. The C6 dataset was restored
and verified, and both devices were left with Thread disabled.

### C6 interface recovery

With Ethernet advertisements off, the S3 published a temporary on-mesh
prefix using `ot prefix add fd71:abcd:1::/64 paos` and `ot netdata register`.
The S3 pinged the C6's preferred SLAAC address directly over Thread.
The initial result was 3/3. Both repetitions of the following test failed
and recovered without restarting the S3 or changing the prefix.

1. On the C6, run `ot thread stop`, `ot ifconfig down`, `ot ifconfig up`
   and `ot thread start`. Wait for attachment.
2. Compare `ot ipaddr -v` (OpenThread) with `ot ip print` (lwIP). OpenThread
   retained the valid, preferred address. The lwIP `ot` interface lacked it.
   The S3 received 0/3 replies in each cycle. In the first cycle, the C6's
   current router locator answered 3/3 while the SLAAC address still failed.
3. On this ESP CLI build, run `ot ip add ot <address>` only for the missing
   preferred address. Verify it with `ot ip print`. The same SLAAC target
   answered 3/3 immediately after each repair.

On the C6 build (ESP-IDF `9a97f6c5`, OpenThread `8a6c3d6`),
`esp_netif_down` clears lwIP's IPv6 slots. OpenThread keeps its SLAAC
address even while down. The ESP-IDF OpenThread glue mirrors address
changes but does not replay retained addresses on interface up. Ordinary
echo requests depend on lwIP, while OpenThread handles locator echoes.

**Patched peer.** Apply [the C6 patch](tools/c6-slaac.patch) with
`git apply /path/to/c6-slaac.patch` from the ESP-IDF 6.1
`examples/openthread/ot_cli` project root with platform netif enabled.
The bench used the existing C6 CLI project with the ESP CLI extension.
The patch registers a state callback after IDF's callback so the normal
interface-up event precedes the replay of valid SLAAC addresses. It copies
the preferred flag and leaves other address types to the standard glue.
Queue failures are logged and have no automatic retry.

The application-only update (`lab-c6-slaac-2`, image SHA-256
`4c525ce978e8361af912f9a655137ab22a2a9f7960fb2cec9d70fbea6b66a96c`)
passed flash readback. The S3 received 3/3 replies before cycling and
3/3 after each of three cycles. Both stacks showed the same preferred
address each time without manual repair. After prefix withdrawal a fourth
cycle preserved the address as deprecated in both stacks.

### Ethernet retest with the patched C6

An isolated switch VLAN connected the Mac mini, Espressif S3/H2 and
Waveshare board. Wi-Fi carried the Mac's default route. An Ethernet
prefix was already present before `lab auto`. The S3 selected it, and
macOS deprecated the S3's alternative prefix. The Mac learned the Thread
/64 via the Espressif S3's link-local gateway. This run tested that path
only. It did not establish failover between border routers.

| Mac to C6 over Ethernet and Thread | Replies | Mean RTT |
| --- | --- | --- |
| Initial probe | 3/3 | 52.349 ms |
| Baseline before cycling | 5/5 | 44.583 ms |
| After C6 interface cycle 1 | 5/5 | 46.060 ms |
| After C6 interface cycle 2 | 5/5 | 45.766 ms |
| After C6 interface cycle 3 | 5/5 | 47.796 ms |
| 1,280-byte IPv6 packets after cycle 3 | 3/3 | 461.115 ms |

After each reattachment the C6 was a child with the same preferred
address in both stacks. No manual address repair or routing manager
restart was needed. The S3 counted 26 additional requests and 26 replies
with no new denials. The Mac removed the Thread route after `lab stop`.
The W5500 multicast filter removal error recurred. The original C6
dataset was restored and verified, and Thread was disabled on the
Espressif S3 and C6.

### Ethernet cable recovery

With the W5500 change, the S3 image SHA-256 was
`305602870cea05893389a8c043935676b3377ce41a2bbcc760c59cb5f436754c`.
Its application partition passed readback. The initial 5/5 probe passed.
The first cable pull overlapped a manager stop, so only the second pull
tested automatic recovery. The switch kept the Mac connected throughout.

| Second pull, same S3 gateway and C6 target | Replies | Mean RTT |
| --- | --- | --- |
| Before disconnect | 5/5 | 35.540 ms |
| Ethernet disconnected | 0/3 | — |
| After automatic recovery | 5/5 | 37.444 ms |
| 1,280-byte IPv6 packets after recovery | 3/3 | 464.766 ms |

The S3 reported inactive routes with routing still enabled. The C6 stayed
attached and lost the published prefix and route from Thread Network Data.
The Mac retained its cached route during the outage. About 43 seconds
elapsed between the first inactive and first ready samples, **including**
the cable outage. No manager restart, address repair or static route was
needed. The S3 counted eight more requests and replies after recovery,
zero policy denials and one additional ND drop during the second pull.

The W5500 always accepts IPv6 multicast. The Ethernet setup now skips
its hardware MLD filter callback while preserving software membership
and IPv4 filtering. A connected `lab stop` withdrew the Mac's Thread route
without the earlier filter removal error. The original C6 dataset was
restored and verified. Both test devices finished with Thread disabled.

### Dual border router failover

The Espressif S3/H2 ran the cable recovery image above. The Waveshare
S3/H2 ran its existing `9675f1c4-66adc00` firmware. Both shared an isolated
Ethernet VLAN and the C6's channel 20 test partition. The Espressif stayed
Thread leader throughout. This exercises interoperability with a second
implementation and does not qualify two copies of the earlier leader-only image.

With automatic prefixes, the Mac initially reached the C6 via Espressif
(5/5). After `lab stop`, the Mac selected Waveshare, whose unicast counters
increased by three in each direction (3/3). The original address still
worked but was deprecated. Waveshare had selected a different OMR prefix.

For stable addressing, the Waveshare CLI temporarily used
`ot br omrconfig custom <Espressif-OMR/64> low`. Confirm both publishers
in `ot netdata show`, the same preferred address in `ot ipaddr -v` and
the selected gateway with `route -n get -inet6 "$PEER"`. Send 15 probes
one second apart, disabling the selected manager after the third probe.
Measure from command invocation to the first observed gateway change.

| Manager stopped | Surviving gateway | Gateway change | Replies |
| --- | --- | ---: | ---: |
| Espressif (`lab stop`) | Waveshare | 1.59 s | 14/15 |
| Waveshare (`ot br disable`) | Espressif | 1.05 s | 14/15 |

The reverse test used `ot br rioprf high` on Waveshare to select it first.
Both trials lost sequence 3 and delivered the remaining 11 probes via the
survivor. The C6 address stayed preferred. In the reverse trial, three
initial replies already traversed Espressif despite requests entering
via Waveshare. Check both boards' counters to detect asymmetric routing.

**Abrupt Ethernet loss.** With the shared OMR prefix and Waveshare RIO
preference set to low, disconnect only the Espressif Ethernet link.
Both radios and the Thread leader stayed powered. The Mac switched to
Waveshare about 3.5 seconds after the first inactive Espressif sample
(roughly 1.1-second sampling interval). Of 165 one-second probes, 161
returned. Only sequences 29–32 were missing. Waveshare forwarded 3/3
additional 1,280-byte packets while Espressif Ethernet was down.

The first reconnection did not restore link-local reachability. After
reseating the cable, both routers published the prefix again. The Mac
kept using Waveshare (5/5), then switched back to Espressif (5/5) after
an explicit Waveshare withdrawal. Automatic failback was not observed.
The physical cause of the delayed link recovery remains unknown.

After testing, clear the temporary preference with `ot br rioprf clear`
and restore `ot br omrconfig auto`. On this Waveshare build, restoring
the dataset with the manager disabled left the lab Ethernet prefix cached.
Keep the manager enabled while Thread is stopped and the interface is down
when changing datasets. Verify the restored dataset and check both
`ot br onlinkprefix` and `ot br omrprefix` after reattachment. Keep
the dataset backups private.

### Automatic-capable firmware, manual mode

The spare ESP32-S3 booted the 950,864-byte application from commit
`b1b8170`. Flash verification passed and the boot ELF prefix `f3774130c`
matched the build. The W5500 negotiated 100 Mbps full duplex. The Mac
received 5/5 link-local replies with a mean RTT of 2.247 ms.

Before Thread started, `lab auto` returned `InvalidState`. The saved lab
mesh then reached leader on channel 20 and `lab publish` succeeded without
a reboot. A separate ESP32-C6 joined as a child, became a router and
learned both prefixes. The C6 received 3/3 replies from the S3/H2, and the
S3/H2 received 5/5 replies from the C6 with a mean RTT of 34.8 ms.
Both forwarding counters stayed at zero, as expected for endpoint pings.

Stopping Thread disabled forwarding. A software reset returned the
routing manager to `uninitialized`. The C6's original dataset was restored
and verified before the direct Ethernet test.

### Original manual-only firmware

The spare 8 MB Espressif board booted `open_br_ping` version `0.1.0-lab`
at offset `0x20000`. The boot log's ELF digest prefix `88150c09d`
matches the verified build. The application image is 894,608 bytes with
SHA-256 `bcc24fe9e543ad92342f822b8eee63e5b8974a29af256f59bbcbcd717fd1d71e`.

| Check | Result |
| --- | --- |
| S3 host | ESP-IDF 6.2-beta1 with OpenThread `66adc00` |
| H2 radio | Existing UART Spinel firmware `9a97f6c5-8a6c3d6` responded |
| W5500 | 100 Mbps full duplex, `fd5a:33b4:1701:1::1/64` configured |
| Mac to S3 Ethernet link-local | 1/3 during startup, then 5/5 with 2.208 ms mean RTT |
| Thread | `OpenBR-Lab` on channel 20 reached leader |
| Thread Network Data | `fd5a:33b4:1701:2::/64` on-mesh and `fd5a:33b4:1701:1::/64` external |
| Transit | Awaiting independent peer. Baseline counters were zero in both directions. |

A second run on the original image recovered the saved channel 20 mesh
after a USB reset. The H2 responded, the router regained leadership, and
`lab publish` restored both prefixes. The Mac received 5/5 link-local
replies with a 1.930 ms mean RTT. The neighbor and child tables were empty
and both transit counters remained zero. This was a gateway test only.

On this Mac, opening the console with pySerial triggered
`USB_UART_CHIP_RESET` even with DTR and RTS set to false. Reopening the
raw serial device without modem-control calls and with HUPCL cleared
preserved leadership and `lab enabled=1`. After a reset, restart Thread
and publish again. Keep dataset exports and flash backups private.

## Board profiles

| Profile | Host and wiring | Evidence |
| --- | --- | --- |
| [s3](boards/s3.defaults) (default) | ESP32-S3 on ESP Thread BR-Zigbee GW with GW_SUB | Bench results above with an H2 RCP |
| [waveshare](boards/waveshare.defaults) | 16 MB ESP32-S3 Ethernet, W5500 and UART H2 | Dual-router bench |
| [c3](boards/c3.defaults) | ESP32-C3 with external W5500 and UART RCP | Experimental build only, no hardware test |

The s3 and c3 profiles use 8 MB flash. Waveshare uses 16 MB and SPI3
at 20 MHz with SCLK/MOSI/MISO on GPIO 13/11/12 and CS/interrupt/reset
on GPIO 14/10/9. All profiles use USB Serial/JTAG and a radio configured
for 460800 baud, 8N1 without flow control. Cross host TX to radio RX and
host RX to radio TX. Confirm the Spinel firmware and board wiring before
use. A successful host build cannot establish radio compatibility.

The C3 profile proposes UART1 RX/TX on GPIO 0/1 and SPI2 (host index 1) at 20 MHz with
SCLK/MOSI/MISO on GPIO 4/6/5 and CS/interrupt/reset on GPIO 7/3/10.
Check your module's flash size and pin availability. The C3 profile
does not describe a specific commercial board.

### Reference bench hardware

Use the 8 MB **ESP Thread BR-Zigbee GW** with its **GW_SUB** W5500
daughterboard. Some early samples have 4 MB. The partition table requires
8 MB. The Waveshare S3 Ethernet board has different wiring.

| Connection | ESP32-S3 settings |
| --- | --- |
| H2 Spinel RCP | UART1, RX 17, TX 18, 460800 baud, 8N1 |
| W5500 | SPI3 (host index 2), 36 MHz, SCLK 21, MOSI 45, MISO 38 |
| W5500 control | CS 41, interrupt 39, reset 40, PHY address 1 |
| Console and host programming | S3 USB Serial/JTAG |

The H2 must already run compatible UART Spinel RCP firmware. This project
builds only host firmware. It does not program the RCP or control its reset/boot pins.
A separate Thread CLI device, such as a spare C6, is the ping destination.

## What this implements

The fixed addresses below apply to the manual baseline.

```text
Ethernet host                  ESP + W5500      RCP             Thread peer
fd5a:33b4:1701:1::2  ──────  …:1::1 / lwIP ── UART RCP ── RF ── …:2:<peer IID>
```

- [main.c](main/main.c) starts Ethernet and the ESP-IDF OpenThread FTD
  port. The USB command `lab publish` uses upstream OpenThread Network Data
  APIs to advertise a stable on-mesh SLAAC prefix and a specific Ethernet
  return route. It requires a leader named `OpenBR-Lab`.
- `lab auto` runs upstream OpenThread's routing manager. [CMake](CMakeLists.txt)
  adds its sources directly to the IDF OpenThread target and keeps the IDF
  vendor BR switch off. [infra.c](main/infra.c) joins the Ethernet all-routers
  group, delivers discovery messages to OpenThread and follows its favored
  on-link and off-mesh-routable (OMR) prefixes. [nd.c](main/nd.c) checks
  incoming ICMPv6 checksums and sends discovery traffic with hop limit 255.
- [forward.c](main/forward.c) supplies the IPv6 input and route hooks.
  lwIP decrements the hop limit and transmits via the selected interface.
  ESP-IDF's source-built OpenThread network interface handles transfer to and
  from OpenThread. The vendor BR option stays disabled.
- [policy.c](main/policy.c) by default allows direct ICMPv6 echo requests from the
  designated Ethernet host in manual mode or the selected Ethernet /64
  in automatic mode to the Thread /64, plus replies in the reverse direction.
  Both modes offer an opt-in [Thread-initiated echo test](#optional-thread-initiated-echo).
  Manual mode also supports a [single UDP or TCP service](docs/application.md).
  Automatic mode can temporarily allow [one controller and up to two Thread devices](docs/application.md#automatic-matter-pair)
  over UDP on multiple routers. These experiments are off at boot.
  Transit excludes extension headers, fragments and IPv6 packets
  over 1280 bytes. Local traffic and neighbor discovery stay with lwIP.
  The filter does not authenticate application sessions.
- The automatic data path handles one pair of distinct /64s. It does not
  forward general application traffic or multicast. Service discovery,
  NAT64, physical Matter commissioning and production recovery remain outside this experiment.

## Build and verify

Use Bash and a dedicated ESP-IDF checkout. The tested S3 build used
the following revisions.

| Dependency | Revision |
| --- | --- |
| ESP-IDF v6.2-beta1 | `9675f1c40ed1233502d2764767edf4537dec13e0` |
| OpenThread override | `66adc00a6b3ec68a866a63d9b1cb6650a760ffdf` |
| esp-lwIP (as pinned by IDF) | `1fca0d20768f2339815dbf90dc07532fd630fe17` |
| Ethernet components | ethernet_init 1.5.0, w5500 2.0.1, wiznet_common 1.1.0 |

The election adapter in `main/election.cpp` uses OpenThread's internal
`AddressResolver::RestartAddressQueries()` to keep queued packets. Before
upgrading, check that it still restarts both pending lists, review the
OMR-only filter and rerun the promotion tests. `tools/build.sh` checks the
three Git revisions and compares the two host sources with a freshly
patched copy from the pinned revision. It rejects unexpected staged,
unstaged and non-ignored untracked changes in IDF, OpenThread and lwIP.
For each radio-only file below, the index and working copy must match
either the pinned IDF version or the reviewed lab version identified by
its Git blob ID in `tools/check-sdk.sh`. The ELF verifier checks
both the adapter and the resolver method.

Start in the repository root. The patch adapts the IDF host port to updated
OpenThread return values. The H2 uses its existing firmware.

```bash
repo="$PWD"
git clone --recursive --branch v6.2-beta1 https://github.com/espressif/esp-idf.git ../open-br-idf
cd ../open-br-idf
git -C components/openthread/openthread fetch origin 66adc00a6b3ec68a866a63d9b1cb6650a760ffdf
git -C components/openthread/openthread checkout --detach 66adc00a6b3ec68a866a63d9b1cb6650a760ffdf
git -C components/openthread/openthread submodule update --init --recursive
git apply "$repo/tools/idf62-host.patch"
./install.sh esp32s3,esp32c3
source ./export.sh
cd "$repo"
tools/check-sdk.sh
tools/test.sh
tools/build.sh s3
tools/build.sh waveshare
tools/build.sh c3
```

The UART builds share `managed_components`. Concurrent invocations of
`tools/build.sh` queue at the IDF step so switching Ethernet drivers
cannot remove sources from another build. Direct `idf.py` invocations
bypass the lock. P4 has a separate project tree.

An IDF submodule warning is expected for the deliberate OpenThread override.
The prepared lab SDK also has edits to `srcs_radio.cmake` and
`src/ncp/esp_openthread_ncp.cpp` under `components/openthread`. Omit both
for host builds. FTD selects `srcs_ftd_mtd.cmake`, which collects
`frame_data.cpp` directly and excludes the radio NCP implementation.
The verifier rejects that NCP source in the host compilation database.
A clean local S3 SDK clone with only the override and host patch passed
verification using the prepared toolchain and cached Ethernet components.
The generated sdkconfig and partition image matched the prepared build.
Bootloader and application hashes differed. The firmware embeds build
timestamps, so these hashes identify individual artifacts.

For the existing isolated bundle, set `LAB` to the directory containing
`esp-idf/` and `toolchain/` and source `tools/lab-env.sh` instead of
installing tools again. The helper expects one IDF 6.2 Python environment
and one ROM ELF version in the bundle. It validates both before changing
the caller's SDK variables or search path. The build, verification and
test scripts resolve relative `IDF_PATH` values from the caller's working
directory. Run `tests/check-sdk.sh` with a full local SDK to test rejection
of staged, unstaged and untracked changes in disposable local clones.
The lightweight CI checkout includes both network stacks and the pinned
ESP-IDF bootloader support and app update sources for
[OTA reset tests](docs/ota-rollback.md#boot-selection-replay).

The host tests require native C and C++ compilers, CMake, Ninja, Python 3,
zlib development headers and the SDK's lwIP Unix port. The firmware build
checks resolved
GPIOs, SDK settings, the Ninja build graph, linker map, and ELF symbols.
It checks the application image digest and matches its embedded ELF hash
to the ELF used for symbol checks. Compare the full `app_elf_sha256` in
the build output with `lab status` on each router. Record the separate
binary hashes for the files used during installation. This comparison
helps identify mixed builds and does not authenticate firmware. Run `tools/build.sh`
without arguments for the reference S3. Recheck an existing build with
`python3 tools/verify.py build-s3` or `python3 tools/verify.py build-c3`.

After a successful build, `tools/qualify.py`, `tools/qualify_fleet.py`
and `tools/qualify_ota.py` publish their report and automatically remove
reproducible compiler objects and static libraries from the builds they
qualified. Host cleanup applies only when the runner also ran host tests.
Failed qualifications and read-only rechecks leave intermediates alone.
The runners retain flash images, ELF files, maps, configuration, logs,
host executables and the objects needed to verify OTA and USB restarts.
A later incremental build or `idf.py flash` may recompile missing objects.
Keep concurrent builds in separate checkouts.

For a full local preflight run `python3 tools/qualify.py` in the pinned
ESP-IDF environment. It checks the SDK, runs host tests and builds the
factory, OTA, Thread-local SRP and experimental Ethernet mDNS variants of all
three W5500 boards (S3, C3 and Waveshare S3/H2). P4 and MP10 require
separate checks. The runner checks each resolved board and profile against
the requested build before recording it. Standard qualification excludes
the [fast NUD experiment](docs/mp10.md#isolated-lan-experiment-for-silent-loss).
It checks both the CMake setting and the status string in the flash image,
including when rechecking older builds that predate the switch.
Each run creates a new
ignored `build-qualification-*` directory. Keep its logs private. A
successful run writes `report.json` with SDK revisions, dependency
versions, Ethernet component hashes from the lock file, image hashes,
command log hashes and the checkout state. Each application must match
the expected chip, flash size and ELF digest. The runner reopens the
twelve image sets, checks their distinct ELF identities against the build
logs, then rechecks the checkout and all fourteen logs before saving the
report. To check a retained directory against its trusted report,
run `python3 tools/qualify.py --check-logs <directory>` without the SDK.
This detects changed or missing logs but cannot authenticate a replaced
report. Paired-router and OTA preflight require clean qualification reports. No board connection
is needed.

Before using retained images, activate the pinned SDK Python environment
and run `python3 tools/qualify.py --check-artifacts <directory>`. Keep the
original build directories and dependency locks in place. This offline
check verifies all fourteen logs and reconstructs all twelve build records
from the local ELF files, flash images, configurations and dependency
locks. Each board/profile pair must occur once, with a distinct ELF digest
matching its build log. A rebuild that replaced any recorded file may
require a new qualification. This check neither rebuilds the current
checkout nor identifies firmware installed on a device.

Board profiles supply wiring and serial settings on top of the shared
[sdkconfig defaults](sdkconfig.defaults). ESP-IDF retains the generated
sdkconfig across builds. If the build script reports stale settings, move
the generated sdkconfig aside and rebuild to apply the new defaults.

To add another UART/W5500 board, copy a profile to `boards/<name>.defaults`,
set its IDF target and wiring, install the matching toolchain and run
`tools/build.sh <name>`. Use lowercase letters, digits, underscores or
hyphens. Keep the generated dependency lock for each new target. Verify
the chip supports the selected UART and USB Serial/JTAG. The verifier
checks the port against the target's high-performance UART count and
accepts baud rates from 9,600 through 5,000,000. Use plain decimal
digits without leading zeros and match the radio's configured rate.
The compiler
checks input and output capability against the chip's GPIO masks, including
the gap at GPIOs 22–25 on the S3. Check the actual module schematic for
reserved flash, PSRAM and strapping pins before testing on hardware.

## Automatic route test

Use a spare router, an independent Thread peer and an isolated wired link.
The board sends IPv6 router advertisements in this mode. Keep it off a
shared LAN. The host needs SLAAC and support for IPv6 Route Information
Options (RIOs). Use the [reference boot procedure](#1-start-the-s3) through
`ot state` and wait for the `OpenBR-Lab` leader. Skip `lab publish` and
all manual address and route commands. Connect Ethernet before starting
automatic routing. Reboot to change modes after a successful start.

The candidate checks the network name, extended PAN ID and active dataset
before and after applying automatic routes and before sending ordinary
Neighbor Discovery traffic. A mismatch or failed dataset read cancels
automatic routing even if the change notification is late. Check the
dataset and partition before running `lab auto` again. Restoring the
previous dataset alone does not rearm routing.

1. Run `lab auto` and [join the separate peer](#2-join-the-independent-thread-peer)
   using the private dataset. A lone leader waits without advertising.
   Automatic routing requires a neighbor on the same observed partition
   for three seconds. For a router neighbor the candidate requires an
   established direct link with positive quality in both directions. Check `Link`, `LQ In`
   and `LQ Out` in `ot router table`. A listed router can have zero
   outbound quality after failed transmissions. A different usable router
   or an eligible child can still qualify the partition.
   Check `ot partitionid` on both nodes. After qualification,
   a continuous neighbor outage of 1.5 seconds triggers withdrawal outside
   election grace. Ethernet loss closes transit immediately while Thread
   qualification continues independently.
2. Check `lab status` and `ot netdata show`. Allow time for router discovery,
   prefix selection and duplicate address detection. Wait for
   `routes ready ethernet=… thread=…` and a rising ND sent count.
   `enabled=1` alone only means automatic routing was requested.
   Use [`lab rio`](docs/health.md#local-advertisement-and-route-timing)
   to compare local advertisement and route installation times on a
   supporting build. The experimental Backbone TMF profile waits for
   [route installation](docs/logs/failover-simulations-2026-12.md#first-advertisement-after-route-installation)
   before the first policy advertisement. Check host receipt separately.
   If the automatic address under the Ethernet /64 is duplicated, `lab status`
   reports the conflict. The router releases its own address and retries after
   ten seconds. Resolve persistent conflicts on the isolated link.
   Choose the peer address under the **reported Thread /64**
   instead of the fixed example. Exclude the router's own `ot ipaddr` entries.
3. On macOS, set `IFACE` to the isolated interface and `PEER` to that address.
   Confirm the host has an address under the reported Ethernet /64 and the
   route uses the router's link-local gateway on that interface.

   ```bash
   ifconfig "${IFACE:?Set the dedicated interface}"
   route -n get -inet6 "${PEER:?Set the peer OMR address}"
   ping6 -n -c 5 "$PEER"
   ```

4. Check that the host received replies and both `lab stats` counters
   advanced. Inspect Router Advertisements for the Ethernet prefix and
   Thread RIO if the route is missing. ND counts measure local packet
   handling and cannot establish delivery.
5. On a switch, disconnect just the router's Ethernet cable for 20 seconds.
   Leave the host connected and keep both boards powered. Check for
   `automatic routes inactive` on the router. Record the host route separately.
   A disconnected router cannot send withdrawals, so the host may retain
   the route until expiry.
6. Reconnect to the same port. Without restarting the manager or peer, wait
   for `routes ready`, recheck the gateway and repeat the probes and counter
   checks. A different gateway indicates a separate path.
7. Use `lab stop` with Ethernet connected to request withdrawal. Capture
   `withdrawal_ra` and `cleanup` before rearming. For a running automatic
   manager, expect `withdrawal_ra=sent cleanup=ok`. This only confirms
   local output and cleanup. Verify that the host loses the Thread route.
   Run `lab auto` again and repeat.

For a two-gateway handoff, use the [peer trace](FAILOVER-PLAN.md#correlate-the-independent-thread-peer)
on a third board with forwarding off. The commands `lab trace HOST PEER`
and `lab trace end` bracket one ping stream and report which sequences
arrived and which replies the local Thread interface accepted. Keep the
trace and matching tap capture private.

Automatic forwarding accepts leaders and routers. A child or detached
node pauses forwarding until it returns to an eligible role. Stopping
Thread, changing the dataset or running `lab stop` cancels the request.
Recheck the mesh and explicitly restart routing. A changed extended PAN ID
or stale local Ethernet prefix can require a reboot before reactivation.
The partition check blocks a lone leader, but two partitions can each
have neighbors. Confirm the peer and both routers share a partition.
A transient loss of just the Thread prefix closes transit while retaining
the valid Ethernet address. Role changes invalidate forwarding immediately
when eligibility is lost. Queued withdrawals can still leave on the same
link. The disconnect event invalidates the current policy and queued work.
A worker also samples Ethernet every 500 ms under normal load. The lwIP
thread installs fresh routes only after address validation.

Automatic mode defaults to direct ICMPv6 echo transit. Use the
[temporary Matter grant](docs/application.md#automatic-matter-pair) for a bounded
UDP test on both routers. Check the active peer count and remaining
grant time with `lab stats`. The [controller restart trial](docs/application.md#controller-restart-and-port-changes)
covers port changes and offline Ethernet capture checks.
Run `tools/test.sh` to exercise
packet handling, policy, manual withdrawal, worker qualification, promotion,
link loss, dataset changes and storage recovery checks. The harness drives
`infra.c` with a controlled clock, a bounded queue and injected failures.
It exercises full-queue disconnects, promotion expiry, polling intervals,
address cancellation races and recovery console commands. The same
command runs `tools/test-routing.sh` for the upstream manager on its simulated
platform. Hardware tests still need to cover task scheduling and real links.

### Ethernet link-local recovery

ESP-IDF clears Ethernet IPv6 addresses on disconnect. On connection,
`Ethernet up, IPv6 link-local setup checked` means the callback ran.
Duplicate address detection (DAD) may still be in progress. If the callback
cannot run, the console reports `Ethernet IPv6 setup deferred to routing worker`.
With automatic routing enabled (including a restored boot profile) or a
manual publication active, the worker retries setup on the next successful
poll with the interface up, carrier present and link-local slot zero invalid.
No second cable cycle is needed for a missed callback.

Neither a late connection event nor a poll restarts DAD on a tentative
address or replaces a valid or duplicate link-local address. Automatic
routes and the manual gateway wait for a valid link-local address.
If the active worker sees a duplicate with carrier up, it prints
`Duplicate Ethernet link-local address. Resolve the conflict and reconnect Ethernet.`
once. Repeated polls stay quiet until a disconnect event or a poll
observes the interface down, carrier lost or the duplicate cleared.

Resolve the Ethernet identity conflict before reconnecting. The ten-second
retry applies only to the automatic address under the Ethernet /64.
Polling cannot restore a stopped driver or a cancelled routing session.

### Recovery after a missed OpenThread sample

If the automatic worker cannot acquire the OpenThread lock or obtain
an instance for its routing sample, the current routing session becomes
invalid. The worker discards that sample and retries after a queued
event or a 500 ms wait. On regaining access it must qualify the
partition again before admitting transit. Check the route update
failure count and require fresh forwarding evidence.

If the Ethernet inspection also fails, the worker immediately discards
the cached link identity. A delayed shutdown cannot send a withdrawal
advertisement using that identity. Before resuming, the worker must
report the outage to OpenThread and repeat duplicate address detection
on its own Ethernet address.

In manual mode, detecting a duplicate gateway address immediately
closes the fixed routes on lwIP, including ordinary echo forwarding.
If the lock or instance is unavailable, the worker revokes the optional
traffic grants and defers withdrawal until it can safely access OpenThread.
The publication can still appear enabled during this interval. Verify
it stopped before resolving the conflict and publishing again.
The replacement must pass its address check before transit resumes.
A duplicate result from an older session cannot cancel a new one.

## Optional Thread-local SRP server

Build with `tools/build.sh --srp s3` and follow the
[registration experiment](docs/srp.md). The SRP server starts disabled.
After manual publication, `lab srp on`, `lab srp status` and `lab srp off`
control registration. This build also starts the Thread-internal DNS-SD
responder when the Thread IPv6 interface comes up.

The separate `tools/build.sh --mdns s3` profile includes both the SRP
advertising proxy and the DNS-SD discovery proxy. Use
`tools/build-p4-usb.sh --mdns` for P4. After manual publication or
[automatic route qualification](docs/srp.md#discovery-with-automatic-routing),
use `lab srp on`, then `lab srp mdns on`. Manual discovery leaves the
routing manager disabled. Automatic discovery uses the running manager.
In an automatic two-server trial, `lab srp mdns require` opts into
[withdrawing SRP on mDNS failure](docs/srp.md#service-discovery-across-a-router-outage).
A failed socket can then remove local registrations. On the surviving
router, `lab srp mdns follow` additionally permits a fresh start after
a [direct change of Thread prefix](docs/srp.md#follow-a-replacement-thread-prefix).
The setting expires on link loss or reboot. For planned
maintenance, `lab srp off` withdraws the server and stops publishing.
Stopping only mDNS leaves the Thread server available.
The experimental responder [combines local and LAN instance names](docs/srp.md#browsing-when-registrations-are-split-across-routers)
for a base service browse, including when all instances are on Ethernet.
Follow the
[isolated discovery procedure](ROADMAP.md#3-make-services-discoverable)
to test each direction. Physical discovery remains unverified.

## Optional Thread listener observation

Build with `tools/build.sh --bbr s3` for the separate factory-layout
[Backbone Router observation experiment](docs/multicast.md#passive-thread-observation).
It includes the mDNS profile. With routing active, `lab mld on` starts
passive observation on both links. Check `lab mld status` and use
`lab mld off` to clear the monitor. These commands do not activate
the Backbone Router role or forward multicast packets.

For an attended, isolated lab, `tools/build.sh --btmf s3` and
`tools/build-p4-usb.sh --btmf` add an
[Ethernet Backbone TMF transport](docs/multicast.md#isolated-backbone-tmf-transport).
The separate `lab btmf on` command can advertise a Backbone Router
service. A second [single-group grant](docs/multicast.md#single-group-forwarding-on-the-isolated-bench)
allows UDP forwarding for one group and port while this router is primary.
With [automatic routing](docs/multicast.md#multicast-with-automatic-routing),
`lab group ADDRESS PORT HOST` selects one wired sender for delivery to
Thread. A secondary can take over with a [five-minute standby reservation](docs/multicast.md#one-shot-standby)
for its next promotion. Without one, issue a fresh grant. Leave both features
off during baseline unicast failover and endurance measurements.

### Four-board Backbone TMF preflight

For a single candidate, use a fresh checkout at the chosen commit.
Activate the pinned SDK and run `python3 tools/qualify_fleet.py`.
It runs the host tests, builds all four images and checks their logs
and artifacts against one clean revision. New qualifications require
echo sequence and millisecond timestamp fields,
[local echo reply outcomes](docs/health.md#local-echo-reply-outcomes),
[host echo queue diagnostics](docs/health.md#reading-the-host-echo-queue-on-a-candidate),
[router neighbor history](docs/health.md#router-neighbor-history), the paired
`mac_unknown` and `mac_sec` counters, the
[active return trace](FAILOVER-PLAN.md#trace-replies-on-an-active-gateway) and all three
[handoff traces](FAILOVER-PLAN.md#follow-a-missing-reply-across-the-four-boards)
in each application binary and ELF. The traces record survivor admission,
peer output and rejection by the departing gateway. Historical report
checks retain their original scope.
The build rejects pre-existing
Backbone TMF output directories. Keep the checkout in place because
the generated project metadata includes absolute paths. Preserve
`build-fleet-qualification/report.json`, its adjacent logs, the four
build directories and the staged P4 project. These files are local
build evidence. They contain no measurements from running routers.

Recheck in that checkout with `python3 tools/qualify_fleet.py --check`.
After collecting the four sessions below, add
`--status-dir private/btmf-preflight` to match them to the retained
candidate. Keep raw logs private. Build and replay never access boards.

Use `python3 tools/qualify_fleet.py --replay` for unattended development.
After compiler cleanup it rechecks retained artifacts and runs 24 simulated
power cuts and returns, [two service edits during leader loss](docs/srp.md#service-edit-during-a-guarded-leader-cut),
48 handoffs with synchronized Ethernet captures,
[48 cable outages with symmetric and asymmetric returns](FAILOVER-PLAN.md#replay-a-shared-prefix-ethernet-cable-pull),
48 discovery queries,
[four simulated cold starts](docs/health.md#cold-start-replay-on-one-gateway),
four more with delayed Ethernet carrier,
[eight paired console and Ethernet tap replays](docs/health.md#correlate-cold-starts-with-an-independent-ethernet-tap),
[eight simulated route-learning checks](docs/health.md#check-for-route-learning-after-a-cold-start),
[synthetic Matter commands on all 12 gateway pairs](docs/matter-controller.md#record-both-gateway-grants-during-commissioning),
[sleepy UDP recovery traces on all 12 gateway and parent pairs](docs/renumbering.md#check-for-early-reports-during-udp-timeouts)
and [a synthetic 48-hour soak with a late-reply control](docs/health.md#check-retained-histories-across-recovery-and-endurance-polls).
All twelve fixtures use the same SHA-256 digest of the published report.
To rerun them without rebuilding or deleting anything, use
`python3 tools/qualify_fleet.py --check --replay`. A fixture failure exits
with an error and leaves the build report available for investigation.
These simulations validate the trial tools against the retained images.
They do not execute those images on hardware.

For incremental development, use the standalone checks below.

Build each UART profile with `tools/build.sh --btmf BOARD` for `s3`,
`waveshare` and `mp10`, then run `tools/build-p4-usb.sh --btmf`. In the
same SDK shell, run `python3 tools/btmf_fleet.py`. This checks the exact
board and feature switches, runs artifact verification and requires
four distinct ELF identities. It does not flash or contact a device.

Once all four candidates are attached as routers, capture one short
session per board in the same stable window. Expect one leader and
four distinct router locators on one channel and partition. Do this
before setting up a sleepy child or injecting faults.

Run `lab status`, then `lab boot`, then `ot txpower` with no argument.
On P4 only, finish with `lab usb`. Keep the raw command echoes and
responses without timestamps or other commands. The version in
`lab status` is cached. Reading transmit power sends a fresh Spinel
request without changing the setting.

Keep the boot ID line immediately after `thread_router` in `lab status`.
Current UART images print `uart_boot_id` and P4 prints `p4_boot_id`,
each with 16 lowercase hexadecimal digits. The checker requires that
line exactly once when the board's retained ELF supports it and rejects
it for older images without the field. This single snapshot cannot
establish boot continuity through the later radio check.

A valid P4 log can end like this.

```text
open-br> lab boot
Next boot: idle
open-br> ot txpower
-4 dBm
Done
open-br> lab usb
usb ready=1 fault=0 halted=0 disconnects=0 errors=0 overflows=0 tx_failures=0 attempts=0 reopens=0 restore_requests=0
```

The boot preference and power value may differ. UART captures end
after `Done`. P4 must be ready with all fault and recovery counters
shown above at zero. Initial connection does not count as recovery.
Keep failed attempts separately and take a fresh capture if unrelated
output interrupts the sequence.

Save the logs privately as `s3.log`, `waveshare.log`, `mp10.log` and
`p4.log` under `private/btmf-preflight/`. Run
`python3 tools/btmf_fleet.py --status-dir private/btmf-preflight`.
This matches firmware and transport settings and checks that each
radio answered during its capture. The logs cannot establish
simultaneity, continuing radio health, Backbone Router ownership or
[multicast delivery](docs/multicast.md#six-packet-receiver-trial).

### Compare factory applications before a fleet change

Leave the active endurance run undisturbed. Keep both checkouts, the
installation records and any readbacks in their original locations.
After `qualify_fleet.py --check` succeeds in the candidate checkout,
return to the checkout holding the four original baseline builds.
Run this offline comparison with the candidate directory as the first
argument and the installation records as the second.

```bash
python3 tools/factory_transition.py "$CANDIDATE" private/four-flash \
  --report-sha256 "$EXPECTED_REPORT_SHA256"
```

Use the independently recorded qualification digest for the selected
candidate. The [automatic return preflight](docs/logs/roadmap-2026-12.md#automatic-return-preflight-on-december-23)
lists the report digest for `02ecd1d`.

For each of `s3`, `waveshare`, `mp10` and `p4`, the installation directory
must contain seven files named with that board stem. Use `.candidate`
for the original verifier output, `.status` for one post-installation
status capture, and `.pt` and `.freshpt` for the two 3,072-byte partition
table reads at 0x8000. The earlier 2 MiB factory slot at 0x20000 goes
in `.before.bin` with its bare SHA-256 hex digest in `.before.sha256`.
An intact backup can predate the installed application. The field
`historical_slot_matches_installed` distinguishes those cases.
The comparison checks both generated `config/sdkconfig.h` files against
the board definitions in the checkout running the comparison. Keep the
original headers with the builds. Waveshare S3 and MP10 share chip and
flash geometry but use opposite UART pins and different Ethernet chips.
A status capture matching the wrong header cannot qualify that pairing.
The `generated_bootloader` field compares the two build artifacts.
`timestamp_and_trailer_only` confines differences to the build time,
checksum and digest fields. Review `other_changes` separately. Neither
comparison identifies the bootloader actually on a board.

When the boards are available for maintenance, collect independent
`.status`, `.pt`, `.before.bin` and `.before.sha256` files for each
board in a new private directory. Verify the readbacks against the
devices. Add `--readback-dir "$CURRENT"` to require a complete copy of
the installed application at the start of each full slot. The checker
allows a longer previous image to have left bytes after the current
image. A missing or mismatched readback fails this check. Retain the
comparison report with the backups. Each board's `historical_slot_sha256`
and `readback_slot_sha256` identify the full 2 MiB files checked, including
any trailing bytes. The latter is null when no readback was supplied.

This comparison reads local files only. It cannot establish when a
file was captured, confirm the connected USB device, verify the
bootloader on flash or establish that an image will boot. It supplies
no flash commands and does not qualify a partition layout change.

### Collect current factory backups during attended maintenance

**Entering ROM download mode interrupts routing.** Wait for the endurance
owner to release the consoles and confirm no follow-up job has reserved
them. Opening USB alone can reset a host. Work on one positively identified
host at a time. Use the host's native USB Serial/JTAG port, including on
P4. Leave the RCP and its USB connection alone.

1. Use the pinned lab SDK with esptool 5.7.0. Keep each board's
   `BOARD.ident.log` from the original successful base MAC read in
   `private/four-flash`. The helper expects two matching MAC lines per
   host, the expected chip family and four distinct identities.
2. Create a new private directory with mode 0700. Before entering
   download mode, record one fresh `lab status` from the exclusive
   console owner in `BOARD.status` there. Keep the adjacent ELF and
   host lines intact. The current radio version must match the original
   installation. Changes of Thread role and channel are allowed.
3. Release the runtime console and put that host into ROM download
   mode under supervision. With `tools` on the Python path, pass the
   selected port and board to the helper from the maintenance owner.
   Do not choose ports by enumeration order.

```python
from pathlib import Path
import esptool
from factory_backup import collect

def connect():
    return esptool.detect_chip(port=selected_port, baud=115200,
                               connect_mode="no-reset", connect_attempts=1)

receipt = collect(board, Path("private/four-flash"), current_directory, connect)
```

The helper checks the chip, native USB transport and base MAC before
loading a temporary RAM stub. It rejects secure download mode, secure
boot and encrypted flash. It checks flash capacity and reads the table
before the factory slot. It reads the table, boot region and entire
2 MiB slot twice on one connection. The boot region starts at 0x2000
on P4 and zero on S3 and ends immediately before the table at 0x8000.
Neither NVS partition is read. No flash write or erase is issued.

Keep the resulting `.boot.bin`, `.pt`, `.before.bin`,
`.before.sha256` and final `.backup.json` receipt private. Existing
files are never overwritten. Preserve interrupted attempts separately.
The helper closes the loader without requesting an application restart.
After each attempt, restore normal boot under supervision and check the
running firmware, radio and intended routing state before continuing.

The private receipt records the SHA-256 of the exact `BOARD.ident.log`
used at collection. Keep the original bytes, including line endings.
Offline review rejects a changed log or an older receipt missing
`identity_log_sha256`. Keep older receipts as historical records.
Adding a digest later cannot establish which log was used at collection.

After all four reads, run both offline checks in the baseline checkout.

```bash
python3 tools/factory_backup.py private/four-flash "$CURRENT"
python3 tools/factory_transition.py "$CANDIDATE" private/four-flash \
  --report-sha256 "$EXPECTED_REPORT_SHA256" --readback-dir "$CURRENT"
```

The first recomputes the backup receipts. `boot_matches_generated`
compares the beginning of each boot region with the baseline build's
bootloader. A false value requires separate review because earlier
application-only installs left the existing bootloader in place. The
second compares the installed and proposed application artifacts.
Preserve separate records of board identity and collection time. Neither
report can prove the files are fresh or authorize flashing.

To rehearse both checks offline, run this from the baseline checkout
with its four original builds and a retained clean candidate.

```bash
python3 -BE tests/factory_fleet.py --fleet "$CANDIDATE" \
  --report-sha256 "$EXPECTED_REPORT_SHA256"
```

The rehearsal uses local firmware binaries and temporary simulated
devices, identities and status records. It checks all four full slots
and tests whether both checks reject a Waveshare application in the
MP10 slot even with a recomputed checksum. It opens no serial ports.

## Optional dual-slot build

Run `tools/build.sh --ota s3` to build and verify two application slots
in a separate directory. The default build retains the factory layout.
The [rollback design and bench plan](docs/ota-rollback.md) describes
migration and recovery. Pending OTA images confirm after local startup
checks. Use `lab ota` to inspect the slot and trial status. No update
transport is included, and physical rollback still needs bench testing.

The P4 has a separate [dual-slot USB recovery experiment](experiments/p4-router/README.md#dual-slot-usb-recovery).
Run `tools/build-p4-usb.sh --ota-recovery` to build and verify it offline.
Only a confirmed, selected slot can arm its USB restart supervisor.

## Runtime diagnostics

Run [`lab health`](docs/health.md) to check uptime, reset cause, heap and
stack headroom, Thread buffers, child capacity and packet counters. If
the OpenThread lock times out, the command still reports system metrics.
Run `python3 tools/endurance.py private/soak.log` for an
[offline 48-hour coverage and health report](docs/health.md#offline-endurance-analysis).

## Unattended lab startup

The default remains idle. On a spare, first commission the private
`OpenBR-Lab` dataset, start Thread and run `lab auto`. Wait for the
border routing manager to be running. Configure the desired automatic or
custom OMR /64 before saving. Choose the Route Information Option (RIO)
preference for the next boot explicitly.

| Command | Effect |
| --- | --- |
| `lab boot` | Show next-boot mode and preferences without printing credentials |
| `lab boot check` | Compare the next boot profile with the running automatic session without changing either |
| `lab boot save auto` | Save the current OMR configuration and let OpenThread choose RIO preference |
| `lab boot save low`, `med` or `high` | Save the current OMR configuration and the selected fixed RIO preference |
| `lab boot off` | Remove the profile for future boots, leaving the current session unchanged |
| `lab stop` | Cancel a pending restore or stop automatic routing for this session. Manual publication stays active. |

Before an attended power trial, run `lab boot check` on the selected
leader. Require `boot_check=match`. This checks the current NVS record,
dataset and routing session, OMR mode, custom prefix and preference,
and effective RIO preference. Routes must be ready at both ends of the
check and the discovery epoch must stay unchanged throughout it.
For a router or leader, a saved dynamic
RIO expects medium. An explicit medium override is indistinguishable
from dynamic at that instant. `boot_check=unverified` includes read and
lock failures. Stop the trial and investigate. The check cannot predict
future carrier, radio startup or attachment.

The versioned profile lives in default NVS. It stores the OMR settings,
RIO preference and a SHA-256 fingerprint of the active dataset TLVs.
The dataset stays in `br_lab`. Protect both NVS backups. Someone with the
fingerprint can check guesses of the complete dataset against it.
Erasing default NVS also disables unattended
startup. A missing, invalid or mismatched profile leaves routing idle.
The save command checks that the current dataset and extended PAN ID still
match the running routing session. After changing datasets, start a fresh
session on the intended network before saving again.

On a match the host starts Thread and waits for a router or leader role
and Ethernet carrier. It rechecks identity before applying preferences
and arming the existing neighbor and partition guards. Use `lab status`
and `lab stats` to check progress. Cancelling a pending restore or failing
to apply the saved settings stops Ethernet if the restore started it.
During Ethernet startup, `lab stop` requests cancellation. The worker
waits for the matching Ethernet STOP event after the SDK interface
handler runs. This prevents an immediate retry from using a stale
interface index. If the driver fails to stop or the event is missing
after 200 ten-millisecond waits, routing stays blocked until reboot.
A late notification cannot clear that failure. Once
the worker starts applying the saved profile, cancellation is too late.
If the console reports a busy restore, retry `lab stop` after startup.
A missing cable keeps the restore pending. If the link drops during
activation and the six-second link wait expires, the worker retries
after one second and rechecks the dataset and Thread role. It also
waits if Thread has become detached or a child by either role check
during activation. It keeps the existing Ethernet driver and requires
a router or leader role again before applying the profile.

During boot only, a failed Ethernet start with `ESP_FAIL`,
`ESP_ERR_TIMEOUT` or `ESP_ERR_NO_MEM` allows two retries. Each needs
a confirmed driver stop, a one-second delay and a fresh dataset and
role check. Cancellation during cleanup or the delay stops the retry.
A worker allocation or lwIP preparation failure with `OT_ERROR_NO_BUFS`
shares that two-retry budget. It retains the live Ethernet driver and
rechecks Thread after one second. No retry is allowed after the profile
callback claims the operation.
An explicit `lab auto` from idle makes one attempt. If it starts Ethernet
but activation fails, including a six-second link timeout, it waits for
the driver to stop before returning to idle. A failed stop requires a
reboot. Retrying `lab auto` in automatic mode preserves the existing
driver. On first `lab publish`, the router checks the leader and dataset
before starting Ethernet and again before advertising Thread routes.
A driver startup failure leaves those routes unpublished. A running
driver can still wait for a late cable.

`lab status` reports the [boot worker's recorded outcome](docs/health.md#automatic-startup-after-a-reset).
It stays separate from the current routing state and the profile
selected for the next boot.
Stopping routing does not disable the
Thread interface. Disable the boot profile before idle-boot trials.

**Physical qualification pending.** On both boards, compare the configured
OMR and RIO before and after a cold boot, repeat with delayed Ethernet,
cancel a pending restore and confirm that reconnecting the cable elicits
no neighbor replies, then retry `lab auto`. Verify a changed dataset
prevents startup and that an isolated
leader does not advertise. Check transit and counters after rejoining
without console intervention. Keep the profile and flash backups private.

## NVS recovery over USB

If startup cannot initialize `nvs` or `br_lab`, routing stays offline.
Connect to the USB console and run `storage-status` to see the failed
partition and error, even if you missed the boot log. This read-only
command is available for every NVS initialization failure.
For a full partition or an incompatible NVS format, the USB console offers
`reset-storage` for the failed partition only. Back up the board first.
For a version mismatch, try the firmware that wrote the data before erasing it.
Run `reset-storage` without arguments to repeat the error and data-loss
warning. Erasure requires the exact partition name and uppercase `ERASE`.
`reset-storage nvs ERASE` deletes default settings. **`reset-storage br_lab ERASE`
permanently deletes the Thread dataset** and requires reprovisioning.
A successful erase restarts the board. Other storage errors require diagnosis
or backup restoration. Normal startup never automatically erases either partition.

## Physical ping test

These instructions apply to the S3/H2 reference bench.
Use an isolated Ethernet link and spare devices. Leave devices participating
in a soak alone. Keep a private recovery backup of the spare before writing.
All flashing is manual and attended over USB. The lab partition table
replaces the existing S3 boot layout and uses a dedicated `br_lab` NVS
partition at 0x500000. Do not use this image on the installed fleet.

### 1. Start the S3

Confirm the S3 USB port, the 8 MB flash size and the compatible H2 RCP.
After a successful build, the operator can run this command with `S3_PORT`
set to the verified host port. It writes the bootloader, partition table
and application at the offsets in `build-s3/flash_args`.

```bash
idf.py -B build-s3 -p "${S3_PORT:?Set the spare S3 USB port}" flash monitor
```

Check for `open-br>`. Without a boot profile, Ethernet stays idle after a reboot so the MAC
will not answer neighbor probes for a previously advertised route.
After starting a lab mode, check [Ethernet link-local setup](#ethernet-link-local-recovery).
After a successful `lab publish`, the worker waits for a valid link-local
address before assigning `fd5a:33b4:1701:1::1/64` for the manual test.
On a fresh lab board, create a new random dataset once. Use a channel clear
of other bench traffic. The example uses channel 20.

```text
ot dataset init new
ot dataset networkname OpenBR-Lab
ot dataset channel 20
ot dataset commit active
ot ifconfig up
ot thread start
ot state
```

Wait for `leader`, then record `lab status` before publishing. It prints
the application ELF digest, host target, UART wiring and speed, Thread role
and channel, RCP version and forwarding counters. The radio version comes from the Spinel handshake.
Use a physical peer ping to check that the radio still passes traffic.

```text
lab status
lab publish
ot netdata show
ot ipaddr
lab stats
```

Look for `fd5a:33b4:1701:2::/64` under Prefixes and
`fd5a:33b4:1701:1::/64` under Routes. On reboot reuse the saved lab dataset
with `ot ifconfig up` and `ot thread start`, then repeat `lab publish`.
Loss of leadership, a network name or extended PAN ID change, or a changed
active dataset disables forwarding. The host removes both manual entries
from local Network Data and logs cancellation. The worker removes the
manual Ethernet gateway address on the TCP/IP thread if it installed it.
A pre-existing address is left alone. New addresses undergo lwIP duplicate
address detection before use. The worker checks the latest state
on wakeup and every 500 ms to handle cable changes and missed callbacks.
A disconnect wakes the worker and forces fresh duplicate address detection
for an owned gateway even if the link returns between polls.

Repeating `lab publish` on the same active dataset and leader leaves a
healthy gateway in place. If lwIP detects a duplicate gateway, the host
logs the conflict, cancels manual routing and releases its own address
slot. Resolve the conflict on Ethernet, then run `lab publish` to start
a fresh duplicate address check. A borrowed address must be repaired
by its owner.

For an attached router, withdrawal requests a Network Data update.
If Thread is detached or disabled, the console logs the pending withdrawal
and the host requests the update on reattachment. Peers may retain old
routes until the update propagates or stale entries expire. Reattachment
to a different network cannot update the old network. An unchanged
dataset notification alone is ignored. Verify the lab network and repeat
`lab publish` once the router is leader again. Reboot before switching datasets.

### 2. Join the independent Thread peer

Transfer the lab dataset privately from `ot dataset active -x` on the S3.
It contains keys. Disable terminal logging for that step and keep the value
out of Git, test reports and chat. On a spare, idle Thread CLI device run
the following commands, omitting the leading `ot` on a bare OpenThread CLI.

```text
ot dataset set active <private-lab-dataset-hex>
ot ifconfig up
ot thread start
ot state
ot ipaddr
```

Wait for the peer to attach as child or router. Select its address under
`fd5a:33b4:1701:2::/64`. Verify the address is absent from the S3's own
`ot ipaddr` list. Mesh-local and link-local addresses are unsuitable.
Stop if the peer has no address in the advertised prefix.

### 3. Ping from the Ethernet computer

On macOS, use a dedicated wired interface. Set `IFACE` to its BSD name
and `PEER` to the address read from the peer. Check for existing addresses
and routes first. Only remove settings created for this test.

```bash
: "${IFACE:?Set the wired interface}" "${PEER:?Set the Thread peer IPv6 address}"
HOST=fd5a:33b4:1701:1::2
GW=fd5a:33b4:1701:1::1
sudo ifconfig "$IFACE" inet6 "$HOST" prefixlen 64 alias
# Wait for duplicate address detection to complete.
ping6 -n -S "$HOST" -c 3 "$GW"
sudo route -n add -inet6 -net fd5a:33b4:1701:2::/64 "$GW"
route -n get -inet6 "$PEER"
ping6 -n -S "$HOST" -c 5 "$PEER"
```

Verify the gateway and interface in the route output. The gateway ping
only tests Ethernet. Run `lab stats` on the S3 before and after the peer
ping. The counters measure packets admitted for forwarding. The filter
rejects transit if either link is down or the destination is an address
on the router's other interface. Check actual replies at the host.

**Pass condition** — receive an echo reply from the independent peer and
observe both counters advance. Record the firmware digest, peer address,
route output, packet loss and counter deltas. Aim for 5/5 replies. As a
negative control, stop Thread on the spare peer and confirm replies stop,
then restart the peer and retest.

### Optional Thread-initiated echo

Use the same isolated manual setup before removing the wired address and
return route. Wait for the gateway ping to work. On the router, run
`lab reverse on` after `lab publish`. Check `lab stats` for
`manual_reverse_echo=1`. On the independent peer, substitute its actual
address under `fd5a:33b4:1701:2::/64` and run

```text
ot ping -I <peer-address> fd5a:33b4:1701:1::2 8 5
```

Check the replies on the peer and compare `reverse_requests` and
`reverse_replies` in `lab stats` before and after. These cumulative
counters measure admissions. The original `requests` and `replies`
still count only the wired-initiated direction. The filter is stateless.
While enabled, it accepts echo replies from the designated wired host to
the Thread lab prefix even without a matching request.

Run `lab reverse off` and repeat the peer ping as a negative control.
Reverse echo starts off and clears on Ethernet disconnect or withdrawal of
the manual publication. The leader-election queue never handles reverse
echo. Manual reverse echo has simulation coverage. Automatic reverse echo
also has physical coverage below.

#### Automatic mode with one endpoint pair

On an isolated link, run `lab auto` and wait for `lab status` to show
ready routes. Confirm wired-initiated echo first. Choose the Mac's address
under the current Ethernet /64 and the peer's address under the OMR /64.

1. On the peer, run `ot ping -I <peer-address> <wired-address> 8 5`.
   Confirm it fails with reverse echo off and no other router active.
2. On the router, run `lab reverse <wired-address> <peer-address>`.
   Check `lab stats` for `auto_reverse_echo=1`. Repeat the peer ping and
   check both reverse counters and the five replies.
3. Run `lab reverse off` and confirm the peer ping fails again while
   wired-initiated echo still works.

The automatic grant admits reverse echo for that exact pair. It does
not correlate identifiers or sequence numbers. The manual shortcut
`lab reverse on` cannot enable it. Reissue the grant after a route
withdrawal, prefix change, session invalidation or reboot. The candidate
rejects reverse echo and automatic Matter requests queued before or during
a withdrawal even if the same prefixes return before lwIP processes them.
An uninterrupted refresh of the same routes preserves the grant. In a two-router
test each router needs its own grant. With both gateways active the two directions can use
different routers. A test that steers both directions through one
router can restrict the grant to that selected router.

#### Four-board reverse echo on 22 December 2026

With equal preferences, the MP10 handled both directions of five
successful peer pings while the P4 counters stayed flat. With the two
S3 gateways active, the reference S3 handled five requests and
Waveshare returned all five replies. Both gateways needed grants in
that split case.

To isolate each board, raise its Thread external route and Ethernet
RIO preferences temporarily. Wait for the peer to see the higher
preference and the Mac to select the matching gateway on en0. Grant
only that gateway the exact peer and wired addresses. Clear the grant
after five probes, then clear both preference overrides after the
controls. Leave the other gateway operational throughout.

Each selected gateway counted five new reverse requests and five
reverse replies. The partner counted zero. The peer received 5/5
replies with the grant and 0/5 both before and after it. Wired echo
still worked after revocation. The MP10 and P4 trials used the reference
S3 as peer. The two S3 trials used MP10 as peer. These tests exercised
ICMPv6 echo only.

With the grant cleared, each selected router denied one wired request
with hop limit 1 and forwarded the request with hop limit 2. A 1,232-byte
payload returned through each gateway. At 1,233 bytes the Mac recorded
one transmission, no reply and the gateway recorded two denials. The
Mac rejected the no-fragment socket option before any traffic, so these
results use the default fragmentation behavior. Without a capture we
cannot distinguish fragment rejection from other causes or establish
Packet Too Big signaling.

### Clean up the manual test

Remove only the temporary test settings.

```bash
sudo route -n delete -inet6 -net fd5a:33b4:1701:2::/64 "$GW"
sudo ifconfig "$IFACE" inet6 "$HOST" -alias
```

If requests stay at zero, check the source address, route, Ethernet link,
Thread interface and `lab publish`. If only requests increase, check
`ot netdata show` on the peer, its SLAAC address and radio connectivity.
If both increase without a reply at the host, inspect Ethernet neighbor
discovery and the host packet capture.

## License

Original OpenBR code is available under the [MIT License](LICENSE).
ESP-IDF, OpenThread, lwIP and other third-party software retain their own
licenses, including upstream code shown in patches.
