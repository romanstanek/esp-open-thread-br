# December 2026 Failover Simulation Logs

Nexus leader-loss, return-path and relay-link simulation logs archived from
[FAILOVER-PLAN.md](../../FAILOVER-PLAN.md).

## Automatic routing during simulated leader loss

Run `tools/test-weight-recovery.sh` and repeat with `--board-timers`.
Both commands include the [automatic routing manager trial](../../tests/manager_loss.cpp).
The following results use the same deterministic Nexus seed with TREL
disabled. Both timer settings produced the same results in this topology.

The leader A and router B both run the pinned routing manager. B starts
first and supplies the automatic OMR. A wired host takes an address from
the advertised on-link prefix. A separate FTD obtains its OMR address
via SLAAC. At baseline the peer returns traffic through B. Lower B's
route preference and power off A as soon as the peer selects it, 4 ms
later. Continue injecting one request per second through B. Clear B's
preference override after five misses, including four direct MAC retry
expiries. This deliberately stresses a cut during a route update.
The host always uses B, so host gateway selection cannot explain a miss.

B restored medium preference locally at 5.001 s. It became leader at
129.428 s and immediately reported the original OMR as favored. Its
active dataset stayed byte-identical. The first worker poll that saw
the new child ran at 131.228 s. The timing below is seconds from loss.

| Input and notifier | Route published | Peer selected B | Query restarts | First reply ID | Arrival |
| --- | ---: | ---: | ---: | ---: | ---: |
| Direct Thread, stock | 172.077 | 172.078 | 1 | 174 | 173.000 |
| Direct Thread, experimental | 129.428 | 131.138 | 1 | 132 | 131.232 |
| lwIP, stock | 172.077 | 172.079 | 0 | 174 | 173.002 |
| lwIP, experimental | 129.428 | 131.138 | 0 | 131 | 131.230 |

The opt-in experiment cancels a pending Server Data notification when
B becomes leader of another partition. It modifies a generated copy of
the notifier in the build directory. No board image uses it. The stock
manager demonstrates why a favored prefix alone cannot prove that the
peer learned a return route.

The [lwIP test](../../tests/weight_wire.c) passes the complete IPv6 request
through the firmware input path and sends the resulting datagram into
OpenThread. The election queue holds probes 131 and 132 for 1,228 and
228 ms. Both runs release them in order. Only the experimental run has
a return route in time for these two probes. The queue prevents those
requests from starting address resolution during reattachment. The
test validates six consecutive replies through the reverse lwIP path,
including checksums, addresses, identifiers and the hop decrement.

The simulated Ethernet link stays up. The test supplies ready interfaces,
calls the worker checks synchronously and captures packets at the output
interface. It excludes driver scheduling, physical radio interference,
host route caching and real cable loss. Repeat on an idle bench before
using the timings to set any hardware acceptance threshold.

### Varying the cut time

The [paired timing sweep](../../tests/manager_sweep.py) runs automatically
with both forms of `tools/test-weight-recovery.sh`. Each invocation uses
Nexus seeds 1–100, four timing conditions and two notifier builds. The
same seed and traffic are used on both sides of a comparison. Both
address-query timer configurations produced the same aggregate results.

The observer matches the low-preference Server Data POST received by A
and the corresponding CoAP acknowledgment at B by addresses, TMF ports,
message ID and token. The timestamps are in microseconds from demotion.
The delay starts at the first 1 ms sample showing that the peer selected
A and learned B's low route. The observer remains on B until just before
rollback. No matching ACK arrived during those five seconds after loss.

| Delay after switch sample | ACK seen before cut | Pending requests canceled | Earlier / same / later first arrival | Median time saved |
| --- | ---: | ---: | ---: | ---: |
| 0 ms | 28 | 69 | 66 / 32 / 2 | 13.714 s |
| 1 ms | 64 | 34 | 33 / 67 / 0 | 0 s |
| 10 ms | 100 | 0 | 0 / 100 / 0 | 0 s |
| 10 ms, first matching ACK consumed before CoAP dispatch | 100 | 99 | 97 / 1 / 2 | 24.121 s |

The last row changes only delivery of the matched ACK to the CoAP client.
It preserves the command, observed selection, request, ACK observation
and power-cut times of the preceding row for each seed. It does not
model radio packet loss. A missing acknowledgment alone did not predict
a pending request at election in every run. The intervention had no
effect in all acknowledged, unsuppressed pairs.

Elapsed times include the wait for the peer to reattach. In immediate
cuts with seeds 88 and 94, the peer first attempted attachment to the
better partition 310 and 608 ms later in the experimental runs. The
first replies arrived 299 and 597 ms later with unchanged probe IDs.
With suppression, seeds 51 and 88 took 1 and 299 ms longer. A 1 ms
difference is at the sampling resolution. These results do not justify
enabling the modification on the shared bench. In particular the
single-seed 41.772 s improvement does not predict a typical outage.

Follow the [physical replacement-leader procedure](../../docs/replacement-leader.md)
to verify fixed ingress and actual return paths. A CLI completion or
a change of gateway on Ethernet cannot establish CoAP acknowledgment
timing.

### Survivor Network ID timeout

On 24 December, both forms of `tools/test-weight-recovery.sh` ran a
Nexus comparison with the stock notifier. [The permanent loss
test](../../tests/manager_timeout.py) changes only B's local Network ID
timeout at the cut, 10 ms after the peer selects A. A and the peer
keep 120 seconds. All six runs per seed match the initial routes,
request, observed acknowledgment and demotion timing. The suppression
arm consumes that acknowledgment before B's CoAP client receives it.

| B timeout | Median first reply, ACK delivered | Median first reply, ACK suppressed |
| ---: | ---: | ---: |
| 120 s | 129.773 s | 154.001 s |
| 60 s | 83.001 s | 81.004 s |
| 30 s | 47.001 s | 45.001 s |

Each cell covers 100 seeds with six consecutive replies per seed.
Both shorter settings beat 120 seconds on every matched first arrival.
At 30 seconds, 13 of 200 arrivals were later than at 60 seconds.
In the largest reversal (seed 42, ACK delivered), both published at
74.192 s. The 30-second run released probes 44 and 45 at 44.435 s,
well before publication. The 60-second run released probes 74 and 75
at 74.400 s and delivered the first reply 594 ms earlier.

[The temporary isolation test](../../tests/manager_isolation.py) keeps A
powered. Only A moves outside both other nodes' radio range. B and
the peer remain neighbors. The simulated LAN stays up and both
routing managers continue running. The harness stops its permanent-loss
callbacks and polling, clears B's low preference at five seconds and
samples Thread roles every millisecond. This measures partition behavior.
It does not test forwarding during a merge or the firmware worker.
The Network ID timeout uses the age of the last router ID sequence
update, so its clock can already be running at isolation.

| Radio gap | B timeout | B attempted attachment | Concurrent leaders | Completed with a single leader |
| ---: | ---: | ---: | ---: | ---: |
| 0 s | each | 0 | 0 | 100/100 |
| 15 s | 30 s | 26 | 0 | 100/100 |
| 45 s | 60 s | 19 | 0 | 100/100 |
| 45 s | 30 s | ≥95 | 100 | 95/100 |
| 75 s | 60 s | 100 | 100 | 100/100 |
| 75 s | 30 s | 100 | 100 | 100/100 |

Attachment counts exclude aborted runs. All omitted combinations retained A without observed attachment
attempts. Completion requires unchanged final datasets and all three
nodes attached with one leader, matching leader router IDs and matching
partition IDs for at least the last 30 of 240 seconds after restoration.
Overlapping leadership includes the isolated interval. At 75 seconds
of isolation, median overlap was 11.986 s with the 60-second setting
and 42.532 s with the 30-second setting.

With 45 seconds of isolation and a 30-second timeout, seeds 50, 63, 79,
84 and 91 promoted B while A still led its partition. After radio
contact returned, B emitted 1,024 Network Data change notifications
in one simulated millisecond. [The guard](../../tests/manager_isolation.hpp)
ends those trials with exit 3. At notifications 16 through 23, the
Network Data version advanced each time. B alternated between favoring
and publishing its local OMR prefix and doing neither, without changing
role or partition. The comparison checks the five failures explicitly
and excludes them from completed-run timing statistics. Reproducing
the burst establishes neither its root cause nor a physical device hang.

Two more runs per seed held B's promotion time fixed. Immediately
before radio restoration, A selected a custom low-preference prefix.
Selecting A's own prefix reproduced all five bursts and added seed 67.
Its first 1,024 notifications at the triggering tick occurred 3.650 s
after restoration. Selecting B's prefix gave 100/100 completed merges,
with the final stable interval beginning within 13.506 s of restoration.
This points to competing OMR prefixes. The custom setting itself can
change the outcome, as seed 67 shows.

Keep the 120-second firmware default. Before considering a bench trial,
verify bidirectional forwarding and withdrawal across the merge and
check what happens when the shared prefix's original publisher leaves.
Both timer profiles reproduced the same results. No board settings changed.

### Forwarding during a merge and publisher withdrawal

On 24 December the [Nexus transit test](../../tests/manager_transit.py)
repeated 100 seeds with 45 seconds of radio isolation and B's 30-second
Network ID timeout. A selected B's OMR just before reunion. In all
four variants a simulated Ethernet host sent one echo per second to
the peer's original SLAAC address for 285 seconds. Ingress was fixed
at B until 120 seconds, then A. Each request crossed the lwIP input
hook. The peer's ICMP handler logged request IDs. A and B identified
the actual return gateway before passing replies through the shared
lwIP fixture, which checked the checksum, addresses, ID and hop decrement.

With `--board-timers`, no replies arrived for the 4,500 probes sent
during isolation in each variant. The peer handler observed 3,856 of those requests. After
reconnection, the first reply to a new probe arrived in 3.004 to 18.007
seconds (median 11.008). From 45 to 110 seconds, each variant missed
1,162 of 6,500 probes. Six of those misses had a peer observation.

| Preparation at 110 s | B at 120 s | Lost in preparation / 1,000 | Lost after switch / 16,500 | Lost after peer observation across both periods |
| --- | --- | ---: | ---: | ---: |
| None | Keep routing | 0 | 40 | 0 |
| None | Stop routing | 0 | 64 | 23 |
| Lower B's route preference | Stop routing | 3 | 53 | 23 |
| Request router role on A if still a child | Stop routing | 0 | 40 | 0 |

In the immediate withdrawal runs, all 23 missed replies with a peer
observation followed requests sent within one second of A becoming a
router. The early request applied to 43 seeds. It saved one probe in
24 seeds and cost none relative to immediate withdrawal. The remaining
40 losses matched the keep control in count for each seed. Of these,
33 probes were sent within one second of the peer becoming a router.
Timing alone cannot establish why a packet went missing.

With both managers active, 94 seeds still returned traffic via B after
the switch to A. With B disabled, no later reply used B. The last ten
probes in every withdrawal run returned via A. At each of those sends
all three nodes saw only A publishing the original OMR and external
route. The original peer address remained valid and preferred. B stayed
attached to Thread. Stopping its manager withdrew both publications,
so this experiment cannot attribute the result to one of them.

Without `--board-timers`, Nexus uses a 6 s address query timeout and
4 s initial retry delay instead of 3 s and 15 s. In each variant
17 probes sent during isolation received replies. After reunion the
median first arrival for new probes was 4.007 s, with 445 losses from
45 to 110 seconds. Across the 17,500 probes per variant from 110 seconds
onward, losses were 43 with both gateways, 67 with immediate withdrawal,
57 after lowering preference and 43 after requesting router status.
The role request again saved a probe in 24 seeds with no regressions.
The two timing parameters varied together.

These runs use a fixed host path and a single simulated lwIP stack.
They exclude the host route cache, Ethernet scheduling, the election
queue and the firmware's pause while A is a child. Early router promotion
is an experimental control. No timeout, role or OMR override was applied
to the boards.

### Qualifying the returning router under traffic

On 24 December the [Nexus return test](../../tests/manager_return.py) kept
B active throughout the 45-second isolation and reunion. As above, A
used B's prefix on return and only B used a 30-second Network ID timeout.
The [harness](../../tests/manager_return.hpp) paused A in the child role and
sampled the neighbor and partition checks every 500 ms after promotion.
It required at least three seconds of qualification and matching
favored on-link and OMR prefixes before admitting ingress through A.

The fixed arm sent through A from 120 seconds. The checked arm kept B
until the peer also showed A's current router locator publishing the
OMR and external route. It used a regular one-second probe through A
to confirm delivery before committing. Both arms used the same checks
on A. The third arm changed just the first probe after the peer became
a router if it would have entered A, sending it through B instead.
Run `tools/test-weight-recovery.sh` with and without `--board-timers`.
Each cell counts misses in 16,500 requests starting at 120 seconds
across 100 matched seeds.

| Timers | Fixed | Checked | Checked with one diversion |
| --- | ---: | ---: | ---: |
| Board | 1,358 | 23 | 23 |
| Nexus default | 1,499 | 19 | 19 |

Waiting avoided 1,335 premature lwIP ingress rejections with board
timers and 1,480 with default timers. With board timers A qualified
50.5–171.5 seconds after isolation began. Its first checked reply
arrived at 120–182.003 seconds. Of the successful requests entering A,
14,320 returned through B and 825 through A. This does not establish
that B can safely withdraw.

All 23 remaining board-timer misses and all 19 default-timer misses
occurred on the first probe after the peer became a router. Before
each send, B knew the new router locator and A still had the peer's
previous child locator. The peer did not see the request. At the next
send A had no entry and the probe succeeded. One second later A had
the current locator. Diverting that first probe through B delivered it
but left A's old mapping in place. The next probe through A missed
and the following one succeeded. The test reads the cache without
refreshing it. It does not establish where the packet was discarded.

The simulator observes peer state unavailable to a normal LAN host.
It models a single lwIP stack and rejects premature A egress at the
Thread callback. Before 120 seconds this blocked 21 replies with board
timers and 19 with default timers in each arm. The experiment omits
real Ethernet scheduling and host route selection. These results do
not explain either physical soak timeout.

### Retrying a missed probe after the peer becomes a router

The [host retry test](../../tests/manager_retry.py) starts from the checked
return above. A wired sender waits for an echo reply and, if none has
arrived by the chosen deadline, sends one fresh echo with its own ID.
Only requests entering A from 120 seconds onward are eligible. The
sender uses neither the peer's role nor the cache to decide when to
repeat. Both 250 ms arms start the repeat with matching cache entries,
link state and next hop. The simulated host explicitly selects ingress.

On 24 December, each timer profile ran the checked control and five
variants across 100 seeds each. The same original probes missed in
each variant. A recovery requires a separate reply at the simulated
Ethernet output within one second of the original send. Times below
include the wait before resending.

| Repeat ingress | Wait | Board timers recovered | Board elapsed range | Default timers recovered | Default elapsed range |
| --- | ---: | ---: | ---: | ---: | ---: |
| Returning A | 50 ms | 5/23 | 63–124 ms | 6/19 | 61–104 ms |
| Returning A | 100 ms | 7/23 | 113–174 ms | 9/19 | 111–169 ms |
| Returning A | 250 ms | 10/23 | 265–317 ms | 11/19 | 261–319 ms |
| Returning A | 750 ms | 23/23 | 751–817 ms | 19/19 | 752–823 ms |
| Survivor B | 250 ms | 23/23 | 250–254 ms | 19/19 | 250–253 ms |

At repeat time A no longer had an address cache entry for the peer
and B knew its current locator. At 250 ms A selected B as its next hop
for all 10 board-timer and 11 default-timer successes through A.
For the other 13 and 8 attempts respectively, A had no next hop and
the repeat failed. Sending those same repeats through B succeeded.
The lookup is a snapshot. At other deadlines a few requests succeeded
even when A had no next hop at send time.

Every successful repeat returned through B.
No late original or duplicate peer delivery occurred in these runs.
Even the 750 ms results depend on B still forwarding replies. A retry
does not qualify a zero-loss run. The experiment changes no firmware
and does not establish that a physical host can select B on demand.

### Withdrawing the survivor after a confirmed return

The [withdrawal comparison](../../tests/manager_withdraw.py) uses the same
45-second initial isolation, shared OMR and 1 Hz traffic as the checked
return. Commit is the first send slot after a successful witness through
A. Compare seven arms per seed with `tools/test-weight-recovery.sh` and
again with `--board-timers`. Each run keeps the original destination.

1. Keep B active as a control.
2. Stop B's routing manager at commit.
3. Wait ten seconds and then stop B.
4. Lower B's route preference at commit and stop it ten seconds later.
   Require the peer to select A, all three nodes to see the preference
   change and the last probe to have returned through A before stopping B.
5. Repeat step 4 and move B out of radio range from 210 to 255 seconds
   after the initial cut.
6. Repeat step 2 with one fresh host echo through A at 750 ms if an
   original sent after withdrawal has no reply.
7. Repeat step 6 with a 900 ms wait.

On 24 December the initial 100 seeds exposed a missed retry with board
timers in seed 47. A had no next hop 750 ms after the request. The
900 ms variant was added after this finding. Seeds 101–200 provided
a second comparison. The table counts original misses after commit
and separate retries reaching simulated Ethernet within one second
of the original send. Retries are never credited to the original ID.

| Timers | Seeds | Original misses / requests per arm | Recovered at 750 ms | Recovered at 900 ms |
| --- | --- | ---: | ---: | ---: |
| Board | 1–100 | 23 / 15,068 | 22/23 | 23/23 |
| Board | 101–200 | 26 / 15,089 | 26/26 | 26/26 |
| Default | 1–100 | 19 / 14,919 | 19/19 | 19/19 |
| Default | 101–200 | 27 / 15,148 | 27/27 | 27/27 |

Seed 184 also missed the first witness at 120 seconds in both profiles.
The sender used B at 121 seconds, confirmed A ingress at 122 seconds
and committed at 123 seconds. This loss precedes withdrawal and is
excluded from the table. Neither retry variant acts before withdrawal.

The confirmation reply used B in 193/200 board-timer and 194/200
default-timer runs. With staging, every reply received from commit
onward used A. Simply waiting ten seconds still sent 1,919 and 1,930
replies respectively through B in that window. The original missing
probe IDs after commit matched across all arms in each seed.

In the radio isolation arm, all three nodes saw only A publishing the
shared OMR and external route during the final 75 seconds. B's receive
counter stayed constant during isolation. All 9,000 probes per profile
in that interval returned through A before B moved back. All 6,000
subsequent probes per profile returned through A. B received frames
again and both routers reported an established link with nonzero
quality in each direction at the end. B's routing manager remained
disabled. This bounded interval ends before the default
120-second Network ID timeout. It does not test prolonged leader loss,
physical Ethernet routing or a real power cut.

### Fragmented probes after survivor withdrawal

[The payload comparison](../../tests/withdraw_payload.py) repeats immediate
withdrawal at commit with no retry or a single retry after 250, 500,
750 or 900 ms. Run `tools/test-weight-recovery.sh` with and without
`--board-timers` for seeds 1–100. To include the second block in one
summary, use the built harnesses with

```sh
python3 tests/withdraw_payload.py build-ot-weight-recovery-board 200
python3 tests/withdraw_payload.py build-ot-weight-recovery 200
```

The lwIP harness checks both the 48-byte IPv6 control and a 1,280-byte
packet with 1,232 identifier-dependent data bytes, including the complete
echo checksum and payload on return. Nexus carries the latter over
multiple Thread frames. This simulation has no physical radio airtime
model. Larger packets can change routing events even before withdrawal.
Compare each retry policy with its own same-size control, matching
history up to the first retry. Count from commit through the end of the
285-second stream. A retry uses a fresh ID through A and must return
within one second of the original send to count as on time.

In 2,400 simulations on 24 December, the 900 ms control recovered all
49 small misses with board timers and all 46 with default timers.
Full-size results across seeds 1–200 follow. The three retry columns
partition the original misses in that row. Missing means no receipt
before the simulation ended.

| Timers | Retry delay | Original misses / sent | Retry on time | Retry late | Retry missing | Next originals gained |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Board | None | 56 / 29,329 | — | — | — | — |
| Board | 750 ms | 46 / 29,329 | 14 | 20 | 12 | 10 |
| Board | 900 ms | 46 / 29,329 | 13 | 23 | 10 | 10 |
| Default | None | 51 / 29,171 | — | — | — | — |
| Default | 750 ms | 43 / 29,171 | 13 | 21 | 9 | 8 |
| Default | 900 ms | 42 / 29,171 | 11 | 22 | 9 | 9 |

Every original that improved relative to its matched control was the
next scheduled probe after a retry. No original moved the other way.
For example, the board 900 ms arm gained 23 timely responses overall.
Only 13 were direct recoveries. The other ten were later original IDs.
Five missing originals with board timers and six with default timers
reached the peer in each full-size arm. Missing Ethernet replies alone
cannot identify a failed request path. On hardware record both sizes,
per-ID peer observations and late arrivals before choosing a retry delay.

#### Earlier retries and duplicate delivery

The expanded Nexus sweep repeated seeds 1–200 with five policies, two
sizes and both timer profiles. Each policy has its own post-commit
traffic history. Count a rescue only if the original missed the
one-second deadline and the fresh ID met it. Count a duplicate at the
peer when it saw both IDs. The final probe has only one second of
observation, so later receipts beyond the stream are unknown.

| Wait | Small rescues / misses | Full-size rescues / misses | Full-size retries | Both IDs at peer by deadline | Full-size deadlines missed after retry |
| --- | ---: | ---: | ---: | ---: | ---: |
| 250 ms | 50/95 | 29/90 | 326 | 234 | 61 |
| 500 ms | 81/95 | 59/89 | 89 | 0 | 30 |
| 750 ms | 94/95 | 27/89 | 89 | 0 | 62 |
| 900 ms | 95/95 | 24/88 | 88 | 0 | 64 |

At 250 ms, 236 full-size originals still met their deadlines after
a retry was sent. The peer received both IDs in 234 of those cases.
The test uses distinct ICMP echo IDs. Duplicate application operations
and Matter retransmission behavior are outside this experiment.

An early retry can occur while the target is a child. Record the
child locator until promotion and query router information only after
that transition. In board-timer seed 3, probe 139 returned at 250.560 ms.
The millisecond log appeared to show a response at the retry tick.
The replay now checks microsecond peer and return events against the
truncated clock. A response exactly at the scheduled retry suppresses
it. A response one microsecond later does not.

For an independent check, repeat the commands above with
`100 --first-seed 201` in place of `200`. In seeds 201–300 the
500 ms delay again left the fewest full-size deadlines missed.
It recovered 22/40 within one second, compared with 7/40 at 900 ms.
Neither produced duplicate peer deliveries. At 250 ms the peer saw
both requests 126 times. For the small controls the 900 ms delay
recovered 37/37 and the 500 ms delay recovered 31/37. On the bench,
compare 500 and 900 ms with both packet sizes before changing any
policy. These independent streams do not test mixed packet sizes.

#### Alternating packet sizes during withdrawal

Run the same immediate withdrawal with alternating 48-byte and
1,280-byte IPv6 requests at 1 Hz. Start once with each size. The
simulated host chooses the delay at send time, using only packet
length. It waits 900 ms for a small request and 500 ms for a full-size
one, then sends at most one fresh ID of the original size. The replay
checks the frame lengths in transmission order, including when a
retry ID has opposite parity to its parent. Compare with no retry
and each fixed delay on the same seed, timer profile and starting order.

```sh
for build in build-ot-weight-recovery-board build-ot-weight-recovery
do
    python3 tests/withdraw_payload.py "$build" 200 --mixed
    python3 tests/withdraw_payload.py "$build" 100 --mixed --first-seed 201
done
```

The table counts one-second deadlines missed after commit. Either
the original or its retry can meet the deadline. Each column uses
the same number of original requests within each block.

| Seeds | Requests per policy | No retry | Fixed 500 ms | Fixed 900 ms | By size |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1–200 | 118,416 | 186 | 57 | 71 | 36 |
| 201–300 | 59,575 | 117 | 42 | 42 | 21 |

Across both blocks, the size-dependent policy met 220 deadlines
through a retry and gained another 26 on the next original after a
retry. The peer never received both IDs for the same request. All
57 remaining misses were full-size requests. Of 1,200 matched cases,
42 had fewer misses than fixed 500 ms and 56 had fewer than fixed
900 ms. The remaining cases tied each respective control.

These Nexus runs use simulated Ethernet and radio. The result suggests
a mixed-size bench comparison. It does not establish a forwarding
policy for arbitrary UDP traffic or Matter commands.

#### First-hop evidence during peer promotion

[The transmit comparison](../../tests/withdraw_tx.py) repeats the adaptive
arm with an OpenThread transmit callback on each admitted request and
retry. After building both profiles as above, run

```sh
python3 tests/withdraw_tx.py build-ot-weight-recovery-board 300
python3 tests/withdraw_tx.py build-ot-weight-recovery 300
```

For each starting order and seed, the runner checks the adaptive arm
against the no-retry control through the first retry. It then requires
the entire adaptive log to match the uninstrumented run after removing
only the callback lines. Each sent ID must have exactly one callback.
An `OK` result for these unicast requests means the immediate neighbor
acknowledged all fragments. The recorded mesh destination is the
message metadata at callback time. Zero alone cannot distinguish an
uninitialized value from a valid locator.

All 1,200 pairs matched. Of 277 retries, 220 recovered a missed
deadline and 57 went unanswered. None of those 57 retries reached
the peer's echo handler. In each case A's lookup for the promoted
router showed no next hop when the retry began.

| Original sent relative to promotion | A's cache at retry | Retry result | Original reached peer | Count |
| --- | --- | --- | --- | ---: |
| Before | Former child locator | OK, former child destination | Yes | 13 |
| Before | Former child locator | OK, former child destination | No | 15 |
| After | Absent | NoRoute | No | 29 |

All 57 originals received first-hop acknowledgments with the former
child destination. In the 13 cases with peer receipt, the original
request made it through but its reply did not reach simulated Ethernet.
The trace does not identify the downstream discard point.

Six other retries recovered despite the missing next hop at send time,
three per size. The other 214 retries all had a next hop and recovered.
The simulation knows the peer's current locator independently of A's
cache. A physical host cannot assume that knowledge. Record the route
snapshot, first-hop result and peer receipt separately on the bench.

#### Waiting for a next hop during peer promotion

[The matched wait experiment](../../tests/withdraw_wait.py) starts with
the same alternating streams, immediate withdrawal and one-second
deadline. Keep the small retry at 900 ms. Compare the existing 500 ms
full-size retry with a fixed 750 ms retry and a conditional wait.
For the conditional wait, start at 500 ms and check A's next hop for
the promoted peer every 25 ms. Retry at the first usable hop or at
750 ms, whichever comes first. Cancel if the original reply arrives.
A peer still attached as a child gets the ordinary 500 ms retry.

This is a simulation control. The lookup uses the simulator's knowledge
of the promoted peer's current router locator. A is a router or leader
at each lookup and retains its own address cache for the actual send.
The experiment does not install a route or repair a stale mapping.

After the mixed and transmit comparisons, run both timer profiles.
The runner reuses saved controls when present. It checks prior probes,
callbacks and earlier retries through the first possible change in
timing, then compares each original ID's deadline across policies.

```sh
python3 tests/withdraw_wait.py build-ot-weight-recovery-board 300
python3 tests/withdraw_wait.py build-ot-weight-recovery 300
```

Across 1,200 matched cases each policy sent 177,991 originals and 277
retries. No peer saw both IDs for the same request.

| Full-size retry | First reply on time | Late | Unanswered | Missed deadlines |
| --- | ---: | ---: | ---: | ---: |
| 500 ms | 177,934 | 0 | 57 | 57 |
| Fixed 750 ms | 177,882 | 74 | 35 | 109 |
| Conditional 500–750 ms | 177,951 | 5 | 35 | 40 |

The conditional wait recovered 17 of the 29 previous `NoRoute`
misses and lost no previously timely receipts. None of the 28 misses
with first-hop acknowledgment toward the former child locator recovered.
Of 155 full-size retries, all 95 with a hop at 500 ms met the deadline,
20 of 28 with a hop appearing later met it, and none of the 32 without
a hop at the cap did. Waiting unconditionally lost 52 deadlines.
These results support investigating stale destination handling separately
from route availability. They do not justify a firmware delay change.

#### Waiting for a locally visible route after withdrawal

Can A recover the same deadlines without looking up the peer's new
locator? In these Nexus trials A records the destination's cache entry
before each full-size original and a bit per other router ID with a
usable next hop. Compare three times for saving that set of reachable IDs.

* `stop-growth` samples the set just before each full-size original.
* `stop-snapshot` samples it once when B withdraws after the successful
  witness through A. Only the router set is frozen.
* `stop-witness` samples it before each handoff probe through A and
  retains the last sample when the probe succeeds. This captures the
  set one second before withdrawal.

At the host's 500 ms timeout, wait only if the original had a child
mapping, the entry is now absent and no additional ID is reachable.
Check every 25 ms. Retry once when any condition clears or at 750 ms.
Cancel on an original reply. Small requests retain their 900 ms retry.
Neither arm modifies the cache. The peer locator and promotion time
serve as diagnostics after the decision.

The [runner](../../tests/withdraw_wait.py) compares the same primary IDs
against both the adaptive retry and the simulator's peer-aware wait.
It checks the history through the first deferral and requires an unchanged
trace, apart from instrumentation, in trials without a deferral.
Replay also checks the order of withdrawal, snapshot, frames, polls and
resends, and compares overlapping cache samples with the promotion log.

```sh
for build in build-ot-weight-recovery-board build-ot-weight-recovery
do
    python3 tests/withdraw_wait.py "$build" 300
    python3 tests/withdraw_wait.py "$build" 100 --first-seed 301
    python3 tests/withdraw_wait.py "$build" 50 --first-seed 401
done
```

Across the original 1,200 trials each arm sent 177,991 originals and
277 retries. No peer received both copies. Gains and losses are relative
to the 500 ms adaptive retry for the same request.

| Route observation | Timely | Late | Unanswered | Gained | Lost |
| --- | ---: | ---: | ---: | ---: | ---: |
| Peer-aware wait | 177,951 | 5 | 35 | 17 | 0 |
| Local set at original | 177,944 | 12 | 35 | 17 | 7 |
| Local set at withdrawal | 177,951 | 5 | 35 | 17 | 0 |

In all seven regressions the promoted router was already reachable at
the original send. Waiting for another ID held the retry until 750 ms.
The withdrawal snapshot let all seven retry at 500 ms and restored
their original reply times. Of 155 full-size retries with that snapshot,
123 went immediately, 23 saw a new route while waiting and nine hit the
cap. The corresponding timely counts were 95, 20 and zero. All 28
former-child misses remained unresolved.

Seeds 301–400 exposed one regression in 400 additional trials. Across
59,241 originals, the adaptive retry missed 13 deadlines. The withdrawal
snapshot recovered four and lost one. In default-timer small-first seed
364, the peer promoted at 120.415 s. Its route was already present at
withdrawal at 121 s. The snapshot pushed request 122's retry from
500 to 750 ms. Its reply moved from 790.640 to 1,041.960 ms.

In seed 364 the successful witness started at 120 s. Sampling then
captured the table before promotion and restored the 790.640 ms reply.
Across seeds 1–400 this earlier snapshot recovered 21 deadlines and
lost none. Seeds 401–450 added 200 trials and 29,402 originals. In
that final set both the adaptive and witness policies missed ten
deadlines. One unanswered request became a late reply. There was
no additional gain in timely replies.

Overall, across 1,800 simulated withdrawals and 266,634 originals,
the witness snapshot reduced misses from 80 to 59 (eight late, 51
unanswered). It matched the peer-aware wait on each request's deadline
outcome. Both the adaptive and witness policies used 427 retries and
no peer saw both copies.

Only the delay decision uses A's local route and cache observations.
The harness supplies the host timeout, knows the withdrawal instant
and still inspects peer Network Data during handoff. An unrelated router
can release the wait in a larger mesh. The three-node result does not
establish firmware behavior, safety for non-idempotent traffic or
physical recovery.

#### An unrelated fourth Thread router during withdrawal

The [four-node simulation](../../tests/withdraw_four.py) creates another
Thread device after the first original at withdrawal. The simulated LAN
host remains separate. The newcomer copies A's dataset, joins over the
simulated radio and requests promotion after attachment. Record its
router locator, the first time A can route to it and its final membership
in the same partition with the same dataset. The newcomer runs no border
routing manager. This experiment has two gateways and two Thread devices.

The prior witness snapshot stays fixed. The new `stop-rolling` arm
instead records reachable router IDs at the immediately preceding small
probe, one second before each full-size original. Both arms retain the
child-to-absent cache check and the same 500–750 ms wait. A route that
appeared earlier than that small probe can no longer release the wait
just because it was absent at handoff.

Run after building the two weight-recovery profiles. The three-node
runner includes the new arm. Four-node logs have separate filenames.

```sh
for build in build-ot-weight-recovery-board build-ot-weight-recovery
do
    python3 tests/withdraw_four.py "$build" 100
    python3 tests/withdraw_four.py "$build" 100 --first-seed 101
    python3 tests/withdraw_wait.py "$build" 450
done
```

Across 400 four-node trials (seeds 1–100, both size orders and timer
profiles), each arm sent 58,963 originals and 89 retries. No peer
received both IDs for a request. All misses were unanswered.

| Full-size retry rule | Timely | Missed | Gained vs 500 ms | Lost vs 500 ms |
| --- | ---: | ---: | ---: | ---: |
| 500 ms | 58,945 | 18 | 0 | 0 |
| Witness snapshot | 58,946 | 17 | 1 | 0 |
| Preceding small probe | 58,951 | 12 | 6 | 0 |
| Peer-aware wait | 58,951 | 12 | 6 | 0 |

In six of 49 full-size retry decisions the newcomer was the only
additional reachable router relative to the witness snapshot. The
destination had no next hop, yet that new bit released the retry.
All six missed. Sampling at the preceding small probe recovered five
of them. Across the original 1,800 three-node cases, the updated rule
retained all 21 gains and matched every peer-aware deadline outcome.

Seeds 101–200 added another 400 trials, 59,453 originals and 85 retries
per arm. The adaptive and witness rules each missed 19 deadlines. The
preceding-probe and peer-aware rules each missed ten (two late, eight
unanswered). All nine additional gains involved the newcomer releasing
a witness retry without a next hop to the peer. Across both sets the
preceding-probe rule reduced misses from 37 to 22 with no new misses.
The peer-aware rule matched its deadline outcome for every request.

The fourth node always began joining at withdrawal. A route appearing
in the final second before the original or during the retry window can
still mislead this rule. The simulation uses an external timeout signal
and no change to firmware. Check later joins and multiple simultaneous
promotions before considering a deployment.

#### Selective child locator refresh at retry

Can A use the host timeout and its local cache to repair those 28
misses? In Nexus, immediately before a retry, A removes only a cached
or snooped child locator for the destination EID. The retry then uses
ordinary address resolution. Pending, absent and router entries stay
untouched. The decision uses no knowledge of the peer's promotion.
The harness checks the actual peer locator separately.

Run after the mixed and transmit comparisons. Each pair uses the same
seed, size order, timer profile and retry timing. The runner requires
matching histories through the first removal decision and identical
packet traces when no entry changes.

```sh
for build in build-ot-weight-recovery-board build-ot-weight-recovery
do
    python3 tests/withdraw_refresh.py "$build" 300
    python3 tests/withdraw_refresh.py "$build" 300 --early
done
```

Each row covers 1,200 simulations and 177,991 original requests.
Small requests retain the 900 ms timeout. The last column counts
originals for which the peer received both the original and its retry.

| Full-size timeout | Remove child entry | Removals | Retries | Missed deadlines | Both at peer |
| --- | --- | ---: | ---: | ---: | ---: |
| 500 ms | No | 0 | 277 | 57 | 0 |
| 500 ms | Yes | 28 | 279 | 57 | 0 |
| 250 ms | No | 0 | 684 | 90 | 399 |
| 250 ms | Yes | 416 | 685 | 84 | 398 |

At 500 ms all 28 removals followed promotion. Every affected retry
changed from a first-hop acknowledgment toward the former child to
`NoRoute`. No deadline changed, including the 29 existing `NoRoute`
misses. Two subsequent small requests needed extra retries.

At 250 ms, 386 removals happened before promotion. In all 386 the
locator still matched the child and the original reply arrived on time.
Compared with the 250 ms control, 12 deadlines improved and six regressed.
Once an entry changes, later requests can follow different paths, so
these paired totals cannot attribute each change to a single removal.
A timeout alone is insufficient evidence that a child mapping expired.
Keep this experiment in simulation and leave firmware caches intact.

### A second leader loss after withdrawal

The [second isolation test](../../tests/manager_second.py) continues the
staged withdrawal at 285 seconds. B still leads Thread with its routing
manager disabled. A is the sole gateway. The model gives qualified A
local leader weight 66. A and the peer retain the 120-second Network
ID timeout. B keeps the earlier experimental 30-second setting.
All 360 additional probes per seed enter A at one-second intervals.
B's receive counter must stay fixed during the cut and increase after
radio contact resumes. A, B and the peer must finish on one partition
with one leader for at least 30 seconds, A publishing both routes and
the original peer address still valid and preferred.

Run `tools/test-weight-recovery.sh` with and without `--board-timers`.
On 24 December, 100 matched seeds per timer profile gave the following
counts. Assign each probe by send time. A missing reply never reached
the simulated Ethernet output by the end. Late means a received reply
took more than a second.

| Timers | B out of range | Promotion handling | B return | Missing while away | Late while away | Missing after return | Runs losing probes after return |
| --- | ---: | --- | --- | ---: | ---: | ---: | ---: |
| Board | 90 s | No election | Normal | 0 | 0 | 323 | 4 |
| Board | 150 s | Requalify | Normal | 1,465 | 0 | 1,601 | 88 |
| Board | 150 s | Hold | Normal | 17 | 55 | 1,853 | 85 |
| Board | 150 s | Hold | Fresh attachment | 17 | 55 | 0 | 0 |
| Default | 90 s | No election | Normal | 0 | 0 | 115 | 2 |
| Default | 150 s | Requalify | Normal | 1,460 | 0 | 2,059 | 90 |
| Default | 150 s | Hold | Normal | 12 | 67 | 1,462 | 90 |
| Default | 150 s | Hold | Fresh attachment | 12 | 67 | 0 | 0 |

The 90-second arm sent 9,000 probes during isolation and 27,000 after
return per profile. Each longer arm sent 15,000 and 21,000. The
[harness](../../tests/manager_second.hpp) checks matching observations up to
the first intervention. With board timers A became leader 120.046 to
134.564 seconds after the cut. With default timers the range was
112.449 to 134.478 seconds. Leader information already had an age at
the cut. The timeout does not start when the test moves B.

The hold arm uses the five-second election window, three-second packet
lifetime, neighbor checks and real lwIP input queue. The other control
requalifies A on its new partition without retaining the installed
routes. Holding reduced losses during isolation in every seed. Of 156
queued requests with board timers, one expired. Two of 166 expired
with default timers. No address query restart was recorded.

With a normal return after 150 seconds, every run ending with B as
leader lost probes after reunion. Every run ending with A as leader
had none after reunion. With board timers and the hold, A denied 1,783
requests across the runs while its routes were unavailable. The loss
on reunion can exceed the loss during election.

The fresh attachment control disables and immediately re-enables Thread
on simulated B just before it moves back. A remained leader and all
21,000 subsequent probes returned in each profile. This intervention
assumes the test driver knows the reunion time. It is neither an
automatic device policy nor a recommendation to cycle a live interface.
The simulation uses millisecond role observations and synchronous
route application. It omits physical radio, host route selection, RTOS
scheduling and any services affected by detachment.

### Detecting reunion from local receive activity

The [local observer](../../tests/manager_silence.hpp) has no access to the
radio cut schedule, A's role or the peer's observations. Starting in
the preceding handoff, it samples B every 100 ms. Tracking requires
B to be a leader with its routing manager disabled and no children.
Losing eligibility, changing partition or seeing the counter decrease
resets the baseline. The first increase in the MAC data frame counter
after a long enough quiet interval triggers at most one simulated
Thread interface cycle. The passive control only logs that decision.
The [comparison](../../tests/manager_silence.py) replays the counter changes
and matches the traffic history before intervention.

On 24 December, each row below used 100 seeds per profile. Run
`tools/test-weight-recovery.sh` with and without `--board-timers`.
Counts are **board timers / default timers**. Missing replies are for
probes sent from radio restoration to the end of the original 360 s
window, at one request per second per seed. The comparison excludes
losses during isolation.

| Radio gap | Passive misses | 120 s threshold misses | 135 s threshold misses | Cycles at 120 s | Cycles at 135 s |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0 s | 0 / 0 | 0 / 0 | — | 0 / 0 | — |
| 90 s | 323 / 115 | 323 / 115 | — | 0 / 0 | — |
| 119 s | 7,443 / 8,367 | 1,147 / 715 | 7,443 / 8,367 | 92 / 95 | 0 / 0 |
| 130 s | 4,139 / 3,931 | 7 / 27 | 2,722 / 2,737 | 100 / 100 | 53 / 51 |
| 135 s | 1,822 / 1,428 | 0 / 0 | 0 / 0 | 100 / 100 | 100 / 100 |
| 150 s | 1,853 / 1,462 | 0 / 0 | 0 / 0 | 100 / 100 | 100 / 100 |

At 150 seconds both thresholds recovered all 21,000 post-return
probes per profile within one second. Decisions came 0.1–11.2 seconds
after radio restoration with board timers and 0.2–12.4 seconds with
default timers. At 135 seconds, five and one replies respectively
took more than one second with each threshold.

Silence can start before the cut and extend beyond reunion. At 119
seconds the shorter rule cycled B without an observed prior promotion
of A in 91 and 92 runs respectively. Three board-timer seeds and one
default seed lost more probes than their passive controls. The longer
rule avoided these cycles, but still acted before A's promotion in
nine and five runs respectively at 130 seconds.

Default seed 53 in the passive 119-second trial had only 2.041 seconds
of stable membership at the original deadline. All 119-second arms
therefore continued for another 180 seconds, retaining the original
window for comparison. The passive and longer-threshold arms each
missed another 124 default-timer probes. All other follow-up probes
returned. The final checks still require 30 seconds of common membership,
the preferred peer address, A's routes and the last ten replies.

Keep this experiment in Nexus. The counter cannot identify the sender
or prove a usable two-way link. The no-cut control has normal traffic,
not every possible quiet or asymmetric radio condition. B remains
withdrawn from Ethernet forwarding. The next experiment checks for a prior
election independently of the silence measurement.

### Recognizing the other gateway at reunion

On 24 December the [paired experiment](../../tests/manager_contact.py) repeated
four gaps with seeds 1–100 for both profiles. At withdrawal B uses its own
Network Data to identify the unique other publisher of the shared OMR and
checks its medium ULA route. B remembers the direct neighbor's extended
address locally, without logging it. In the passive controls, from reunion
through 500 ms after the silence trigger, the pinned neighbor's frame
counters advanced on a continuous usable link in just two runs, both at
119 s. A new locator, lost neighbor or counter decrease resets the baseline.

A [separate Nexus executable](../../tests/manager_contact.cmake) observes
different-partition MLE advertisements after OpenThread's margin and
stale partition checks, before partition comparison. The observer
requires a route TLV and a sender matching both the pinned address and
the advertised leader router ID. B checks at the 120 s silence trigger
and every 100 ms for up to 500 ms. It cycles once only for an observation
less than 100 ms old while still a childless leader on its original
partition, with routing disabled and no native attach in progress.
Replay checks A's role at advertisement time and matches the passive
history through the instant before intervention. Without a cycle the
entire probe history must match.

Counts use the same board / default order and post-return window as above.

| Radio gap | Cycles | Missing replies | Seeds with fewer misses |
| --- | ---: | ---: | ---: |
| 119 s | 0 / 3 | 7,443 / 8,265 | 0 / 3 |
| 130 s | 56 / 52 | 3,196 / 2,731 | 54 / 50 |
| 135 s | 64 / 67 | 594 / 519 | 62 / 65 |
| 150 s | 42 / 30 | 898 / 1,051 | 38 / 30 |

Across 800 pairs, misses fell from 30,445 to 24,697. No seed lost more
replies. Fifteen replies took over one second. The extended 119 s
default window still lost another 124. All 314 cycles followed A's
promotion. This avoided early cycles but left most losses unresolved.
Of 443 lossy runs with a trigger and no cycle, 416 logged no qualifying
advertisement at all. Only 26 saw one between 500 ms and 5 seconds
after the trigger. This bounds what extending the window could cover
on these traces, without assuming that a later cycle would help.
An advertisement alone cannot establish bidirectional connectivity or
predict which partition OpenThread will prefer. The observer lives only
in the build tree. No SDK source, device policy or physical result changed.

### Hearing another router during reunion

On 24 December, [the same Nexus comparison](../../tests/manager_contact.py)
ran passive, direct and any-router arms on each of 100 seeds for every
gap and timer profile. Both active arms now check the router locator and
require the route mask to contain the sender and advertised leader IDs.
The direct results above reproduced. The any-router arm accepts a
different partition's router even when the sender is not the pinned
gateway. All other timing, role and attachment guards remain in place.

| Gap | Any-router misses, board / default | Fewer misses than direct, seeds | Manager stopped, both profiles | Waiting for favored prefixes, both profiles |
| --- | ---: | ---: | ---: | ---: |
| 119 s | 7,443 / 8,265 | 0 | 13,682 | 1,897 |
| 130 s | 3,098 / 2,625 | 2 | 4,694 | 883 |
| 135 s | 459 / 397 | 5 | 229 | 572 |
| 150 s | 793 / 832 | 6 | 552 | 988 |

The broader rule reduced post-return misses from 24,697 to 23,912.
Thirteen trials improved and none lost more replies. Seventeen replies
took over one second, up from fifteen. The extended 119 s default
window still missed 124 more. Of 326 cycles, 12 relied solely on
nonleader advertisements and nine saw another leader without a direct
observation of A in that poll. Replay confirmed A was a leader at
observation time in every cycle. That check uses simulator history.
B cannot infer A's identity or reachability from another router's
partition-scoped ID. These results do not establish safety with an
unrelated partition.

For each missed probe the replay checks the routing manager state at
send time. The harness denied 19,157 while A's manager was stopped and
4,340 while it was running without both expected favored prefixes.
Of the remaining probes, 414 never reached the peer and one reached it
without a reply. These are simulated admission and delivery counts.
At 150 s all 101 lossy runs without a cycle lacked a qualifying
advertisement throughout. The following comparison separates qualification
from prefix selection without changing the partition guard.

### Sampling favored prefixes after a second loss

On 24 December, [the Nexus replay](../../tests/manager_scan.py) compared
three sampling schedules on the same 800 seeds and timer combinations
as above. B stayed passive in all three arms. A still had to qualify
for at least three seconds. Probes continued once per second on a fixed
schedule. The control checked every 500 ms outside election retries.
The wake arm also checked 10 ms after the first positive advertisement
of the shared OMR if the next regular check had not already succeeded.
The polling arm used 100 ms checks only from 9 to 10 seconds after
manager restart. The replay checks the stop, restart, advertisement,
prefix sequence and traffic before the first possible earlier admission.

| Outage | Restarts | Control misses | Wake misses | Poll misses |
| --- | ---: | ---: | ---: | ---: |
| 119 s | 199 | 15,810 | 15,766 | 15,772 |
| 130 s | 195 | 8,070 | 8,031 | 8,039 |
| 135 s | 190 | 3,250 | 3,202 | 3,212 |
| 150 s | 175 | 3,315 | 3,277 | 3,283 |

Across 759 restarts, every sample before the advertisement found the
expected OMR but lacked the favored on-link prefix. Discovery took
9–10 seconds. The maximum additional wait to see both prefixes was
499 ms for the control, 10 ms with a wake and 99 ms with faster polling.
Control and wake each used 15,538 samples from restart through readiness.
Polling used 18,508. These counts exclude subsequent worker activity.

The wake recovered 170 individual replies and lost one that had
succeeded. Polling recovered 140 and lost the same one. Board-timer
seed 82 at 130 seconds gained probes 431 and 514 and lost 515.
The peer changed from child to router between 514 and 515 in the
earlier arms. No seed lost more replies overall. Each arm missed
another 124 during the extended default-timer 119 s follow-up.

This simulation observes ungated Ethernet output and models a 10 ms
worker delay. It does not measure scheduling, DAD or physical transit.
On Backbone TMF builds, the first advertisement must wait for installed
routes. The [initial advertisement gate](../../main/infra.c) now requests
one nonblocking worker sample per manager lifetime when the previous
on-link prefix was missing and both favored /64s are available. That
attempt still refuses the advertisement. Only a subsequent evaluation
can approve it after the usual checks. Host tests exercised both roles,
missing prefixes, changed partition, a full queue and tentative address
handling. All four Backbone TMF profiles built and verified locally.
Actual recovery time on these builds remains unmeasured.

### Pausing a returning gateway in the child role

A separate no-traffic comparison applies
[`lab_role_allowed`](../../main/eligibility.h) every simulated millisecond
to A. When it becomes a child, the harness stops A's routing manager
and reports its infrastructure interface down. On return to router
role, it enables the manager and reports the interface up. This models
eligibility only. It omits the worker's qualification delay, services
and Ethernet driver. The radio outage, timeout and B's promotion time
match the preceding no-traffic experiments.

With automatic OMR selection all 100 trials finished without a
notification burst. A paused for 2.655 to 119.723 s (median 56.803).
Both managers agreed on the favored prefix at the end. B alone
published the original OMR in 95 runs. In seeds 16, 23, 55, 57 and 85
A alone published the new favored prefix. The peer had a preferred
address on the new prefix. Its old address remained valid but was
deprecated. These are different seeds from the five notification
bursts with continuously running managers. With the shared prefix,
all 100 retained the original preferred address with both publishers.

### Traffic across automatic OMR replacement

On 24 December the [renumbering sweep](../../tests/manager_renumber.py)
repeated the role eligibility trial with both forms of
`tools/test-weight-recovery.sh`. Each combination used the same 100
seeds for automatic and shared prefix selection. With the default
120-second Network ID timeout, the original address was still preferred
at the final sample in all runs after 135 and 150 seconds of isolation.
The following results concern the **five automatic replacements** at
the shorter 30-second timeout after 45 seconds of isolation. They do
not establish a need for a firmware change at the default timeout.

B's favored prefix changed 59.400 to 66.266 seconds after isolation
began. The peer acquired a preferred address on that prefix within
0 to 2 ms of the change. The test samples B's favored prefixes on a
fixed schedule aligned with the cut. With 500 ms sampling, the new
route was installed 100 to 234 ms after selection. The test captured
lwIP output before installation, when only the old destination was
admitted. After installation it checked that the old destination was
rejected and sent 30 requests at 1 Hz to the new address through B.
No old probe was sent into Thread during this initial admission check.

| Sample interval | Treatment at B | Requests observed by peer | Peer had no return route | Wired replies |
| --- | --- | ---: | ---: | ---: |
| 500 ms | Send immediately | 150 | 7 | 143 |
| 500 ms | Wait for route | 150 | 0 | 150 |
| 100 ms | Send immediately | 150 | 8 | 142 |
| 100 ms | Wait for route | 150 | 0 | 150 |

The [experimental hold](../../tests/manager_renumber.hpp) uses the firmware
echo queue and checks B's learned Network Data every 100 ms for a
stable non-NAT64 `fc00::/7` route. B learned it within 1.8 seconds of
installation. Its presence agreed with B's internal route lookup in
these trials. The peer's independent lookup at ICMP receipt matched
the actual return gateway for every delivered reply. The peer never
controlled the queue. These results cover one or two queued requests
at a time. They exclude prolonged route absence, production worker
scheduling, physical Ethernet and host route selection.

The second check starts 240 seconds after reunion and repeats 310
seconds later. It compares six direct Thread probes from B's mesh-local
address with six wired requests through B per destination in each
phase. Concurrent probes can share address resolution. The deadline
is one second per probe, followed by a final five-second observation
window for late replies.

| Peer address | Direct during overlap | Wired during overlap | Direct after expiry | Wired after expiry |
| --- | ---: | ---: | ---: | ---: |
| Original | 30/30 | 0/30 | 0/30 | 0/30 |
| New preferred | 30/30 | 30/30 | 30/30 | 30/30 |

While the old address was valid but deprecated, lwIP already rejected
all wired requests to it. In the later sample the old address was no
longer valid. Successful direct pings during overlap cannot establish
Ethernet reachability. The [physical procedure](../../docs/renumbering.md)
still requires host route and packet evidence on an idle bench.

### Returning leader configured with its own prefix

On 24 December, 300 radio-only Nexus runs compared three choices on A
just before radio contact resumed. Each used seeds 1–100, board address
query timers, 45 seconds of isolation, B's shortened 30-second Network
ID timeout and the child-role pause above. All 300 completed without
the notification burst seen with continuously running managers. With
A's own prefix explicitly selected at low preference, A paused for
2.655–119.746 seconds (median 56.803). The same five seeds renumbered
as under automatic selection. Sharing B's prefix avoided renumbering.

For those five replacements, B sent 30 requests per seed immediately
after installing the new route on a 500 ms polling schedule. Selecting
A's own prefix yielded 140/150 wired replies versus 143/150 with
automatic selection. The peer received every request and lacked a
return route for each miss. In five additional runs with A's own
prefix, waiting for a learned route delivered all 150 replies, 144
within the strict one-second deadline. The shared arm issued no
replacement probes. This comparison isolates the configured prefix
choice in the simulator. It does not measure the full firmware
qualification delay or physical delivery.

After `tools/test-weight-recovery.sh --board-timers`, run in Bash from
the repository root. Columns give mode, completed runs, replacements,
requests, replies and timely replies.

```bash
set -euo pipefail
bin=build-ot-weight-recovery-board/openbr-manager-wire
run_prefix_trial() {
  OT_NEXUS_SEED="$1" "$bin" --settle-ms 10 --network-id-timeout 30 \
    --isolate-s 45 --role-gate --renumber "${@:2}"
}
for mode in auto own shared wait; do
  case $mode in
    auto) args=() ;;
    own|shared) args=(--leader-omr "$mode") ;;
    wait) args=(--leader-omr own --wait-route) ;;
  esac
  for seed in {1..100}; do
    if [[ $mode == wait && ! $seed =~ ^(16|23|55|57|85)$ ]]; then continue; fi
    run_prefix_trial "$seed" "${args[@]}"
  done | awk -v mode="$mode" -F'[ =]' '
    /^gate_end / {runs++; changed += ($3 == 0)}
    /^early / {sent++; received += ($9 >= 0); timely += ($9 >= 0 && $9 < 1000 * $3)}
    END {print mode, runs, changed+0, sent+0, received+0, timely+0}'
done
```

#### Where the late replies spent time

The [optional timing regression](../../tests/manager_own_timing.py) repeats
seeds 16, 23, 55, 57 and 85 with A's own prefix. After building the two
timer profiles with `tools/test-weight-recovery.sh` and its
`--board-timers` option, run each comparison from the repository root.

```bash
python3 tests/manager_own_timing.py build-ot-weight-recovery
python3 tests/manager_own_timing.py build-ot-weight-recovery-board
```

Both profiles gave the same results on 24 December. Each row covers
150 probes per profile. The test pairs the same cut, child-role pause,
prefix change and first local route observation across all four arms.
Timely means strictly less than 1,000 ms from each scheduled send.

| B's installation interval | Action | Timely | Late | Missing |
| --- | --- | ---: | ---: | ---: |
| 500 ms | Send immediately | 140 | 0 | 10 |
| 500 ms | Wait for route | 144 | 6 | 0 |
| 100 ms | Send immediately | 140 | 0 | 10 |
| 100 ms | Wait for route | 143 | 6 | 1 |

The six late probes spent 1,000–2,700 ms queued with 500 ms sampling
and 1,000–2,400 ms with 100 ms sampling. After release, they took
2–6 ms to reach the peer and another 2–10 ms to return through A.
On seed 57 the faster sampling installed the prefix at 63.7 seconds
instead of 64.0 seconds after isolation began. That also started the
probe stream 300 ms earlier. Both queues released at 66.7 seconds.
The first probe in the earlier stream reached the exact 3,000 ms
packet age limit and expired before reaching the peer. This tests
the effect of aligning sends with installation. A host on an independent
send schedule could see a different result.

#### Identical send times across installation intervals

Repeat both commands above with `--grid`. For each replacement the
first send is on the first 500 ms boundary at or after the prefix
change, plus an offset of 0 through 900 ms in 100 ms steps. Each run
logs all 30 send times relative to the start of isolation. Both
installation intervals must match the same schedule. This excludes
requests before the slower installation.

On 24 December both timer profiles passed. Per profile, installation
interval and forwarding policy, the five seeds and ten offsets gave
1,500 probes. Sending immediately delivered 1,426 on time and lost 74.
Waiting for B's return route delivered 1,466 on time and 34 late.
All 34 late replies corresponded to requests lost with immediate
forwarding. The two installation intervals matched on every missing
and late ID. Seed 57's three-second expiry disappeared when both
streams began at or after the later installation. These simulated
results do not justify changing the firmware's polling period.

### Deadline costs during automatic prefix replacement

On 24 December, [the paired sweep](../../tests/manager_renumber.py) counted
a reply as timely only when it arrived **less than 1,000 ms after that
request was issued**. For the five automatic replacements, all seven
immediate losses at 500 ms sampling and all eight at 100 ms sampling
were IDs that the wait experiment queued. Ordinary waiting delivered
146 of 150 replies on time with either sampling interval. Four more
arrived late. Immediate sending delivered 143 and 142 on time,
respectively. Counting only eventual delivery overstates the benefit.

The following simulation delayed acting on B's Network Data after
installing the new prefix with 500 ms sampling. The observer continued
checking every 100 ms. It saw the route before the imposed delay in
every case. This isolates delayed recognition. The route was usable
during much of the interval, so these results cannot predict delivery
during an actual outage. Each cell covers 150 requests, 30 per seed,
at one request per second. The two windows use the same packet lifetime
of three seconds. Results are **eventual / timely** replies.

| Earliest action after installation | 3 s hold limit | 5 s hold limit |
| --- | ---: | ---: |
| 2.9 s | 150 / 140 | 150 / 140 |
| 3.0 s | 135 / 135 | 145 / 135 |
| 4.9 s | 135 / 135 | 140 / 130 |
| 5.0, 5.1 or 10 s, each | 135 / 135 | 125 / 125 |

The [lwIP queue](../../main/forward.c) cancels its remaining batch at the
absolute deadline before admitting the next probe. With the five-second
limit and a five-second delay, ten packets aged out during admission
and fifteen were cancelled at the deadline. All 125 subsequent requests
reached the peer and received timely replies. With the three-second
limit, fifteen packets were cancelled and none aged out earlier.
A separate [burst check](../../tests/weight_wire_checks.c) filled all four
slots and verified that two simultaneous expirations freed both slots
without reordering younger requests.

Repeat with `tools/test-weight-recovery.sh` and its `--board-timers`
variant. Compare the matched cut, promotion, prefix selection, route
observation and gateway role traces before comparing packet IDs. These
are test-only queue policies for renumbering. Keep firmware settings
unchanged pending physical timing and host route evidence.

## Restoring both directions of a relay link

On 24 December, `tests/relay_restore.py` ran the same 100 Nexus seeds
with five restoration times in each of `build-ot-return` and
`build-ot-radio`. The two builds gave identical totals. The TREL-enabled
build recorded zero TREL packets during the probes. Each trial kept the
relay as leader and both gateways and the peer as routers. Both gateways
used the same simulated echo address. The alternate sent ten requests at
1 Hz. Only the preferred gateway moved out of radio range. Both directions
returned immediately before the indicated probe. Probe 1 is the control
with no simulated time spent out of range.

Each row covers 1,000 requests per build. A miss means neither gateway
received the matching reply within that one-second observation interval.

| Restore before probe | Replies at original | Replies at alternate | Misses | Relay retry expiries | First successful probe (trials) |
| --- | ---: | ---: | ---: | ---: | --- |
| 1 | 1,000 | 0 | 0 | 0 | 1 (100) |
| 3 | 800 | 0 | 200 | 200 | 3 (100) |
| 4 | 700 | 0 | 300 | 300 | 4 (100) |
| 5 | 299 | 162 | 539 | 400 | 5 (5), 6 (51), 7 (44) |
| 6 | 208 | 248 | 544 | 400 | 5 (5), 6 (46), 7 (49) |

After four retry expiries, restoring the link one second earlier
(probe 5 versus 6) advanced the first reply by one probe in only five
paired seeds. In the other 95 the first reply came at the same time.
In five trials the peer had already chosen the alternate before probe 5.
In the remaining 95 the peer still selected the original gateway, but
the relay's lookup toward it pointed to the alternate in 49 trials and
back toward the peer in 46. All 95 missed probe 5 even with radio range
restored. These pre-request lookups led to a second experiment tracing
each reply.

### Where the simulated relay drops replies

`tools/test-return-path.sh` builds a separate `openbr-relay-trace`
executable from copies of the two pinned OpenThread mesh forwarder
sources. The simulator records the ICMP echo ID, incoming MAC neighbor,
mesh destination, next hop before and after resolving two-hop loops, and
the reachability decision. For a queued frame it follows the same message
through direct transmission completion and records the MAC destination
and result. The fixture permits one outstanding forwarded echo at a time.
The installed SDK and firmware are unchanged.

Across 500 paired trials per configuration, removing the extra trace
lines gave the same output as the stock Nexus run for each seed and
timing. The checker also rejected seven corrupted traces. With both
directions restored before probe 5, the 539 missed replies broke down
as follows in each build.

| Observation | Count | Last observed event |
| --- | ---: | --- |
| Probes 1 through 4 | 400 | Relay finished transmission toward the isolated gateway with `NoAck` |
| Probe 5, relay route pointed back to peer | 46 | Relay cleared the loop and returned `NoRoute` |
| Probe 5, relay forwarded toward alternate | 49 | Alternate cleared its route back to the relay and returned `NoRoute`. Relay recorded MAC success |
| Probe 6, relay had no next hop | 43 | Relay returned `NoRoute` |
| Probe 6, relay route pointed back to peer | 1 | Relay cleared the loop and returned `NoRoute` |

Waiting until probe 6 to restore both directions increased the missing
next hop count from 43 to 48. All other miss counts stayed the same.
The alternate can acknowledge a frame whose mesh destination still
names the original gateway. Check the mesh destination and final echo
receipt before counting that acknowledgment as a successful handoff.

The peer kept the same MAC hop and recorded zero retry expiries. For a
physical comparison record `lab health` and `ot counters mac` on the
relay and peer, together with both route lookups and independent wired
replies. Compare `mac_direct_exp` deltas on both nodes. Background traffic
can also advance these counters. The simulated timing does not establish
a physical recovery deadline or explain an isolated mesh probe timeout.

### Steering before isolating the preferred gateway

On 24 December, `tests/relay_steer.py` repeated the four-router Nexus
experiment with a four-second radio outage. The relay remained leader.
The departing gateway published low preference for the external route
while the alternate stayed at medium. The simulator sampled each
router's Network Data every millisecond until the requested condition,
then isolated the departing gateway. It restored both radio directions
before probe 5 and requested medium preference after probe 10.

Each row covers 100 seeds and 1,000 probes in one configuration.
Radio-only and TREL-enabled builds gave identical totals. The stock and
instrumented runs agreed on the route observations and echo receipts.

| Condition at isolation | Missed replies | Relay retry expiries | Rollbacks still low after 180 s |
| --- | ---: | ---: | ---: |
| Leader sees low | 0 | 96 | 50 |
| Same cut, one conditional registration retry during rollback | 0 | 96 | 0 |
| All four see low | 0 | 72 | 0 |
| All four see low, then wait one second | 0 | 0 | 0 |
| Equal preferences, same cut time as preceding row | 545 | 400 | No rollback requested |

In 75 leader-triggered trials only the leader saw low at isolation.
The peer's initial lookup still selected the departing gateway. By
the time the relay received the first echo reply its mesh destination
was the alternate. All ten replies reached the alternate in every
steered trial. The aggregate retry expiries include other traffic.
In one equal-preference control (seed 80, probe 6), the relay had no
route before injection and a route back to the sender at ingress.
The per-message trace confirmed loop rejection.

In all 50 incomplete rollbacks the departing router's Network Data
still showed medium when the local preference was reset to medium.
Its copy subsequently caught up with the earlier demotion. All four
views then showed low at the 180-second limit despite a medium local
route. The paired retry trial called `otBorderRouterRegister` once
when the departing router saw low with a medium local route, at least
one second after the reset. Only the 50 affected trials retried.
All four views returned to medium within 15.5 seconds of the reset
and still showed medium at a recheck 30 seconds later. Waiting for
all four views before isolation restored medium by the first 100 ms
poll in every trial.

This experiment uses direct Network Data publication and a simulated
radio outage. It does not exercise the firmware routing manager, host
RIO selection or hardware stop sequence. Keep the existing staged
handoff checks in `tools/handoff_trial.py` at 22 to 25 seconds. Verify
all four views after clearing preferences even when probes succeeded.
The direct-publication comparison is a simulation. The candidate
worker policy below adds a longer mismatch check.

### Routing manager rollback after relay isolation

The `--relay-manager` comparison on 24 December replaced direct route
publication with two OpenThread routing managers using a shared custom
OMR. The peer acquired its address through SLAAC. A simulated LAN host
provided the source address, and both gateways checked the returned
ICMP IDs and addresses at the Thread-to-host receive callback. This
measures delivery to that callback. Ethernet transmission, host route
choice and the ESP forwarding worker remain outside the simulation.
Both Nexus builds ran with TREL disabled for this comparison.

The manager set and cleared the Thread route preference through the
public API. Each row covers 100 seeds per build. Both builds produced
the same counts, and the instrumented and stock runs agreed. The
simulator polled rollback every 100 ms for up to six minutes and
rechecked restored preferences 30 seconds later.

| Isolation condition | Misses in 1,000 probes | Relay retry expiries | Longest rollback |
| --- | ---: | ---: | ---: |
| Leader sees low | 0 | 92 | 299 s |
| Same cut with a conditional registration retry | 0 | 92 | 14.2 s |
| Same cut with the firmware policy sampled every 500 ms | 0 | 92 | 15.6 s |
| All four see low | 0 | 66 | 100 ms |
| All four see low plus one second | 0 | 0 | 100 ms |
| Equal preferences at the preceding cut times | 531 | 400 | No reset requested |

In 46 early cuts all four views took 296.1 to 299 seconds to return
to medium. Only these 46 paired trials triggered a retry. A successful
echo alone therefore cannot confirm rollback. In two equal-preference
controls, the peer switched back to the original gateway during probe 7.
Both the relay trace and the receiving gateway confirmed that switch.

### Fixed-time relay cuts during planned handoff

On 24 December, [the timing sweep](../../tests/relay_timing.py) compared the
22 and 25 second waits after the preference change against an immediate
cut. These waits exceed the physical plan's 14 to under 17 seconds
between demotion and stop. At each endpoint the routing manager either kept both
routes at medium or lowered the departing route at time zero. The test
cut radio contact at the specified time regardless of convergence. It
required all four views to show low and the peer to select the alternate
at each demoted cut. Both radio directions returned before probe 5.
Each row represents 100 seeds and ten one-second probes per seed, per
build. Both Nexus builds produced the same totals. Each instrumented
run matched its stock run.

| Cut time | Departing preference | Misses | Relay retry expiries | Longest preference rollback |
| --- | --- | ---: | ---: | ---: |
| Immediate | Medium | 529 | 400 | Unchanged |
| 22 s | Medium | 528 | 400 | Unchanged |
| 22 s | Low | 0 | 0 | 100 ms |
| 25 s | Medium | 541 | 400 | Unchanged |
| 25 s | Low | 0 | 0 | 100 ms |

Waiting at equal preference reduced misses in 12 seeds at 22 seconds
and five seeds at 25 seconds. It increased misses in 11 and 14 seeds,
respectively. At 25 seconds in seed 89 the alternate rejected probe
5's reply after clearing a loop. The relay sent probe 6's reply there
again, but the alternate already had no route. By probe 7 the relay
itself had no route. Probe 8 first reached the original gateway.

Repeat with `python3 tests/relay_timing.py build-ot-radio` or
`build-ot-return` after building both relay executables with
`tools/test-return-path.sh` for that configuration. The experiment
supports checking actual peer selection before a planned cut. It
does not establish that either delay is sufficient on hardware. It
omits Ethernet route choice, traffic during the wait and a physical
power cycle.

### Continuous relay traffic through rollback

On 24 December, [the stream experiment](../../tests/relay_stream.py) used
the primary send times in the planned physical handoff. It sent one
numbered echo each second from 0 through 35. Just before the send at
second 8, the routing manager either lowered the departing Thread
route or kept both routes at medium. Both radio directions went out of
range for four seconds starting at second 22 or 24. The test cleared
the override at second 36, kept sending through second 40, checked
preferences at second 41 and sent a separate probe at second 71.

Each row covers 100 matched seeds per Nexus build. Each build ran
stock and instrumented executables with TREL disabled. The initial
eight probes and topology matched across all four cases within each
seed. Both builds produced the same counts. The maximum observed
round trip for a delivered reply was 79 ms.

| Radio cut | Departing route | Misses in 3,600 primary probes | Relay retry expiries | Survivor receipts at second 71 |
| --- | --- | ---: | ---: | ---: |
| 22 s | Medium | 542 | 400 | 0/100 |
| 22 s | Low | 0 | 0 | 100/100 |
| 24 s | Medium | 536 | 400 | 0/100 |
| 24 s | Low | 0 | 0 | 100/100 |

At the second 8 send, the peer still selected the original gateway.
For each cut time, six replies reached that gateway's host callback.
Another 38 went straight to the survivor. In 56 cases the relay first
transmitted to the old gateway, then saw the same ID from that gateway
and forwarded it to the survivor. The checker requires both successful
MAC completions for this path. By second 9 every demoted trial showed
low on all four nodes and selected the survivor.

All 500 probes at seconds 36–40 per row returned. By second 37 all four
views showed medium again. The final selection and receipt at second 71
still favored the survivor in every demoted trial. Verify preference
restoration separately from which gateway carries the next reply.
A survivor receipt during demotion alone cannot establish the peer's
initial choice.

Run `python3 tests/relay_stream.py build-ot-radio` or use
`build-ot-return` after building the corresponding relay executables.
The simulation injects small requests through the survivor throughout.
It measures Thread return traffic to a gateway callback. It omits the
wired host's RIO decisions, secondary probes, Ethernet transmission,
firmware stop and physical power loss. The fixed cut does not replace
the live survivor checks.

### Reverse handoff after preference rollback

The same [stream sweep](../../tests/relay_stream.py) also runs
`--relay-rotate`. The first pass lowers A at second 8, isolates A at
second 22 and verifies the reply through B at second 71. At second
72, the original gateway A returns to its initial position. The next
pass injects traffic through A and isolates B. Both managers keep
running. The fixture checks that A and the peer stay in range of the
relay when its radio range shrinks again.

Each second pass starts with eight replies through B. The test
compares the complete first pass across cases, checks the swapped
gateway identities, Network Data version and simulation clock, then
uses IDs 43–84. Within each preference setting, transmissions match
through second 21 of the second pass. The checker rejects reused IDs,
a shifted start, mistimed restoration and relabeled cuts. These checks
are separate from agreement between stock and traced executables.

On 24 December both Nexus builds gave the same results. Times in the
table start at the beginning of the second pass. Each row covers 100
seeds per build. A is the restored gateway.

| B isolated at | B preference | Misses in 3,600 primary probes | Relay retry expiries | A receipts at second 71 |
| --- | --- | ---: | ---: | ---: |
| 22 s | Medium | 529 | 400 | 0/100 |
| 22 s | Low | 0 | 0 | 100/100 |
| 24 s | Medium | 529 | 400 | 0/100 |
| 24 s | Low | 0 | 0 | 100/100 |

The equal totals hide timing differences. Moving the cut from 22 to
24 seconds reduced losses in 15 seeds and increased them in 15 others.
With B demoted, A received 93 of the 100 replies to the second 8
probe at each timing. Of these, 51 went through B first. From second
9 onward A received every reply, including the five after clearing
B's override and the separate recheck. The longest delivered round
trip in a demoted second pass was 21 ms. This demonstrates reuse of
the original Thread return path under a second planned demotion.
The hardware and Ethernet limits of the single pass still apply.

For a physical trial retry following a cancelled staged withdrawal,
`run(..., prior_health=(failed / "before",))` in
[the handoff collector](../../tools/handoff_trial.py) compares the opening
health samples across attempts. In a synthetic retry, changing only
P4's boot ID stopped the comparison before steering or withdrawal.
An independent pass with a new baseline completed all 12 withdrawals.
That fresh pass makes no claim about continuity with the cancelled
attempt. Require boot IDs for evidence of same-boot recovery.

### Fragmented replies during reverse handoff

On 24 December, [the paired stream sweep](../../tests/relay_stream.py) repeated
the two-pass rotation with 8 and 1,232 echo payload bytes, giving 56
and 1,280 IPv6 bytes. Each pair starts with the same Nexus seed. Size
changes traffic throughout both passes, so radio events can diverge
before the second cut. Results below cover the second pass, with A
restored and B isolated for four seconds. Each row covers 100 seeds
per build. All misses occurred during the 36 primary sends per seed.
All five rollback sends and the separate recheck per seed succeeded.

| Payload bytes | B cut at | B preference | Misses in 3,600 probes | Relay retry expiries | Longest delivered RTT |
| ---: | ---: | --- | ---: | ---: | ---: |
| 8 | 22 s | Medium | 529 | 400 | 8 ms |
| 8 | 24 s | Medium | 529 | 400 | 8 ms |
| 1,232 | 22 s | Medium | 153 | 824 | 365 ms |
| 1,232 | 24 s | Medium | 156 | 797 | 324 ms |
| 8 | 22 or 24 s, each | Low | 0 | 0 | 21 ms |
| 1,232 | 22 or 24 s, each | Low | 0 | 0 | 259 ms |

With equal preferences, every paired seed lost fewer full-size probes
than small ones. The full-size run had more relay retry expiries in
39 seeds at 22 seconds and 35 at 24 seconds. In 24 and 23 seeds,
respectively, the counter rose during a slot with a successful reply.
The counter covers the entire relay. It cannot identify which fragment
or datagram exhausted a retry budget. The first isolated full-size
slot already recorded four expiries. The small probes accumulated four
over four slots. A full-size-only test would understate small-packet
loss in this fixture.

With B demoted, all 100 full-size replies sent at the demotion boundary
reached A directly through the relay. At 8 bytes, 42 went directly to
A, 51 went through B first and seven reached B. All four nodes showed
the lower preference by the next sample in both sizes.

The peer checks request ID, addresses and every payload byte after
reassembly. Each gateway verifies reply origin, endpoints, payload
length, byte pattern and ICMPv6 checksum. The checker requires peer
receipt before or in the same millisecond as the matching reply and a
round trip under one second. The forwarding trace identifies the
fragment carrying the ICMP header. Only a complete gateway callback
counts as delivery. Negative controls retain the trace while removing
the gateway receipt or shifting the peer timestamp beyond the window.

Repeat with `python3 tests/relay_stream.py build-ot-radio` and
`build-ot-return` after rebuilding the stock and traced executables.
The results measure simulated Thread delivery to the host callback.
The Ethernet path and actual four-board handoff still need measurement.

### Recovery before radio restoration

A short outage can hide which router restored service. On 24 December,
[paired Nexus runs](../../tests/relay_duration.py) kept the first handoff at
four seconds and extended only the reverse isolation of B from four to
twelve seconds. The simulator checked radio range in both directions.
The checker matched all events up to the earlier restoration, including
relay transmissions, and compared each trace to an uninstrumented run.
Each row below covers 100 seeds per build and 36 primary probes per seed
during the reverse handoff. Delay is the send time of the first probe
answered through A during the longer isolation, relative to cut time.
The simulator sent one probe per second.

| Payload bytes | Cut at | B preference | Misses at 4 s | Misses at 12 s | First survivor probe |
| ---: | ---: | --- | ---: | ---: | ---: |
| 8 | 22 s | Medium | 529 | 536 | 4–6 s |
| 8 | 24 s | Medium | 529 | 534 | 4–6 s |
| 1,232 | 22 s | Medium | 153 | 153 | 1–3 s |
| 1,232 | 24 s | Medium | 156 | 156 | 1–3 s |
| 8 or 1,232, each | 22 or 24 s, each | Low | 0 | 0 | 0 s |

In all twelve additional misses the relay recorded `NoRoute`. In the
matched short outages B itself had received those replies after its
radio returned. Total relay retry expiries stayed at 400 per small
equal-preference row for either duration. A reply after restoration
alone can therefore overstate recovery through the survivor. For
physical acceptance, check the receiving gateway and timestamp before
restoring the departing path. Keep existing lab safety limits intact.

With B demoted at second 8, A received all 4,800 probes sent during
the twelve-second cuts per build. Every arm delivered the first probe
after restoration, all five rollback probes and the recheck at second
71. For the later cut, radio restoration and preference clear both
occurred at second 36, in that order. Fixed ingress through A and
simulated host callbacks leave physical Ethernet routing untested.

Run `python3 -B tests/relay_duration.py build-ot-return --seeds 100`
and repeat with `build-ot-radio` after building both executables.
The host suite runs three seeds by default. Seed one also checks 180
altered traces across the eight configurations, including a fabricated
receipt through B while still isolated.

### Firmware retry after clearing route preference

The candidate automatic worker watches a low-to-medium transition on
a qualified Thread router. It checks the manager and its single stable
local `fc00::/7` route under the OpenThread lock. For 30 seconds after
the first medium sample, it compares the learned external route for its
own RLOC16. A delayed low publication can appear after the two copies
initially agree. Low must persist across samples at least one second
apart. Agreement or a missing entry resets that timer. The worker calls
`otBorderRouterRegister` at most once per transition, even on error.
It does not set a preference or replace the routing manager's entry.

The `worker` arm of `tests/relay_steer.py` uses the firmware decision
function with real Nexus managers. It samples low immediately before
clearing, then polls every 500 ms. All 46 slow cases triggered one
retry per build. The remaining 54 triggered none. All four views were
medium at the 30-second recheck. Nexus bypasses ESP task scheduling and
router qualification. Separate host worker tests cover missed locks,
neighbor loss, role and locator changes, an Ethernet disconnect during
the final route read, and the 1,000 ms and 30,000 ms boundaries.
Installing the sample releases the OpenThread lock. The worker now
rechecks adjacency and both favored /64 prefixes when it reacquires
the lock. Host tests interrupt each separately after 500 or 1,000 ms
and reverse the change before the next poll. Each cancels the retry.

On the bench, a `Route preference rollback` line reports the local
request result only. Check both route preferences on all four boards
after clearing, including when there is no retry. A brief demotion
between worker samples or a loss of qualification can leave recovery
to OpenThread. Keep the extended observation below. Physical validation
of this candidate remains open.

### Neighbor loss during relay rollback

On 24 December, `tests/relay_neighbor.py` paired four Nexus runs per
seed with the same four routers and a passive LAN host. After the
leader accepted low preference, the survivor sent ten one-second
probes to the peer using the LAN source. The departing gateway was
out of radio range for the first four seconds in two runs. The active
run added four separately identified echoes from that gateway to the
relay RLOC. Two controls sent those same echoes in range. One kept the
manager running. The other stopped the departing manager and its
infrastructure interface at 4.5 seconds and restarted both at 9 seconds,
without losing radio adjacency.

Both Nexus builds gave the following results per 100 seeds with TREL
unused. Recovery time starts at preference clear after the tenth probe.
The direct retry counter includes control traffic through that probe.

| Condition | Gateway echo replies | Direct retry expiries | Manager stops | Registration retries | Recovery |
| --- | ---: | ---: | ---: | ---: | ---: |
| In range | 400/400 | 0 | 0 | 0 | 0.5 s |
| In range, scheduled restart | 400/400 | 0 | 100 | 0 | 8–9 s |
| Isolated, quiet | None sent | 92 | 0 | 46 | 0.5–16 s |
| Isolated, active | 0/400 | 400 | 93 | 0 | 0.5–9.5 s |

The survivor received all 4,000 replies per build. Stock and traced
runs agreed, and relay forwarding records confirmed each destination.
Only the active isolation removed usable adjacency. Seven runs regained
it within the 1.5-second grace period. The remaining 93 stopped the
manager and required three seconds of continuous adjacency to restart.
In those 93 runs, both routes appeared medium on all four nodes up
to 8.5 seconds before the gateway met all recovery checks.

In all 193 restarts per build, the favored on-link prefix getter
succeeded with length zero while initial router discovery was pending.
The original OMR was already present. From the first all-medium sample
onward, the local route and adjacency also passed. The on-link /64
returned on the first poll showing discovery complete. Counting from
restart, the 93 radio-loss cases took 9.5 seconds (40) or 10 seconds
(53). Scheduled restarts took 9 seconds (2), 9.5 seconds (40) or
10 seconds (58). Preference clear occurred one second after the
scheduled restart. Restarting the manager and interface together can
therefore reproduce the gap with all radio echoes delivered.

The Nexus Ethernet transmit hook recorded a zero lifetime for the
shared OMR at every manager stop. After each restart the gateway sent
three router solicitations four seconds apart. The first positive OMR
RIO (1,800 seconds) followed the third solicitation by exactly one
second. At transmission, initial discovery had finished and the original
on-link prefix was back. The 93 radio-loss cases took 9.001–9.991 seconds
from restart to first advertisement. The 100 in-range controls took
9.000–9.991 seconds. The next simulated worker sample followed the
advertisement by 0–499 ms. Both builds agreed. Altered lifetimes,
missing solicitations and early positive advertisements failed replay.
The transmit hook measures neither host route selection nor DAD.
See [delayed advertisements](../../FAILOVER-PLAN.md#delayed-advertisements-during-recovery)
for the separate host dispatch tests.

The simulation polls every 500 ms. Recovery requires a running manager,
usable adjacency, the original favored on-link and OMR prefixes,
one stable medium local ULA route and both medium routes in all four
views. These conditions held for another 30 seconds. Nexus exercises
the firmware neighbor, partition and retry decisions with a fixed link
epoch. It does not install ESP routes or measure physical Ethernet
delivery. A separate host worker test returns an empty on-link prefix
after restart, then a /64 with a tentative Ethernet address. Request
and reply forwarding and gateway qualification remain closed until
duplicate address detection completes. On the bench, check gateway
readiness and independent probes even when all route preferences agree.

### First probe after route advertisement

On 24 December, `tests/first_rio.py build-ot-radio` compared six
simulated host choices for each of 100 seeds. A's manager and
infrastructure interface were down for 4.5 seconds. B kept forwarding.
After A restarted, the host sent one echo relative to A's first
positive medium OMR advertisement. The experiment checks matching
advertisement histories and request bytes, the selected gateway's
lwIP ingress, Thread peer receipt, return gateway and LAN receipt.

| Request | Periodic installation | Extra sample after 10 ms |
| --- | ---: | ---: |
| Via A after 1 ms | 1/100 | 1/100 |
| Via A after 250 ms | 49/100 | 100/100 |
| Via A once installed, at least 1 ms later than the advertisement | 100/100 | — |
| Via B after 1 ms | 100/100 | — |

With a 500 ms poll interval, installation followed advertisement by
1–497 ms. In the one successful 1 ms case the poll installed the route
before the send on the same tick. All missing requests stopped at A's
ingress. Every delivered reply used B, even for requests sent to A.
The simulated host's chosen next hop is an input. These results do not
estimate loss rates on macOS or the four boards.

The candidate now wakes the worker after successful local multicast
output of a new, unambiguous positive /64 while forwarding routes
are absent. It requests a fresh OpenThread sample through the existing
queue. Repeated announcements of the same candidate do not add wakeups.
A full queue already has work pending. The normal partition, prefix and
address checks still apply. The comparison models one 100 Hz scheduler
tick for the extra sample and no DAD delay. The boards' actual scheduling
delay is unknown. A request can still arrive too early.

Separate host tests check the wake, full queue and cancellation of
stale measurements. Injected address validation held installation
500 ms after output, or 10.6 seconds with a duplicate and retry.
Use [local timing](../../docs/health.md#local-advertisement-and-route-timing)
and an independent tap on the next attended cold start. Compare the
first request and its reply path separately.

### First advertisement after route installation

On 24 December the experimental Backbone TMF builds added a check
before OpenThread constructs the first policy advertisement after each
manager start. Prefix selection still runs. The worker confirms the
lwIP installation under the OpenThread lock after address validation.
At send time the check requires the same session, link, route epoch,
stable partition, usable neighbor and matching Ethernet and OMR /64s.
Either a router or a leader can qualify.

If the check fails, OpenThread schedules another policy evaluation
using its randomized 2–4 second delay. An earlier evaluation can still
run. No packet is held. The manager constructs fresh options when ready.
There is no timeout that bypasses the check. This can delay the first
on-link prefix announcement and the policy loop's automatic SRP enable
step. Switching SRP auto mode separately can still enable it earlier.
The check stays active until lwIP reports local output of a matching
positive OMR advertisement. Later policy advertisements and explicit
shutdown withdrawals use the original paths.
The build generates this change from a pinned source in the build
directory and leaves the installed SDK unchanged.

The expanded `tests/first_rio.py build-ot-radio` ran 11 cases per seed
for 100 seeds. The simulated host sent one request through A **1 ms**
after the first positive advertisement following restart. These paired
trials used identical pre-restart advertisements, request bytes and
installation times.

| Extra address validation time | Original replies | Gated replies | Installation to gated advertisement |
| --- | ---: | ---: | ---: |
| None | 1/100 | 100/100 | 1,623–3,873 ms |
| 1 second | 0/100 | 100/100 | 623–2,873 ms |
| 12 seconds | 0/100 | 100/100 | 40–3,782 ms |

All gated replies used B. The 12-second case deferred 4–6 evaluations.
Packet replay checked the 1,800-second route lifetime and matched each
reply. Nexus exercised the generated OpenThread manager and forwarding
path. The 500 ms worker poll, address validation delay and host gateway
choice were modeled. Separate host tests exercised the firmware readiness
check through address conflicts, route replacement and shutdown.

On an attended candidate run, compare the local `lab rio` timestamps
with an independent capture of the first advertisement, host request and
return path. Also measure time to first usable address and service
publication. A later advertisement can improve the first probe while
lengthening startup.

### Rechecking a held advertisement after installation

The 24 December [first RIO sweep](../../tests/first_rio.py) now runs 28
cases per seed with the generated gate in Nexus. After A's 4.5 s
outage, the first blocked policy evaluation with two favored /64s
requests one worker sample. The earlier of the next periodic sample
and the modeled 10 ms wake starts address validation. The model resumes
500 ms sampling from that point and adds the stated validation delay.
The test matches the pre-restart traffic, withdrawal, first policy
attempt and request bytes for each of 100 seeds.

With each validation delay the wake advanced installation in 98 seeds,
saving up to 487 ms. OpenThread's policy retry often still determined
the time of the first advertisement. The Backbone TMF candidate now
requests immediate policy reevaluation after verified installation.
The generated manager keeps its normal retry and minimum advertisement
spacing. The worker neither sends a cached packet nor authorizes output.

| Validation delay | Earlier advertisements with wake vs periodic | Extra time saved by notification vs wake | Replies after notification |
| --- | ---: | ---: | ---: |
| None | 0/100 | 2,033–3,956 ms | 100/100 |
| 1 s | 0/100 | 1,033–2,956 ms | 100/100 |
| 12 s | 7/100 | 27–3,689 ms | 100/100 |

In the 12 s case the wake alone saved up to 3,902 ms by completing
validation before a scheduled retry. With notification, all 300 first
advertisements occurred at installation time in the simulator. The
host sent through A one millisecond later. Each reply returned through
B. These trials do not demonstrate return through A, independent host
route selection or hardware scheduling.

Host tests separately freed a slot after a full-queue wake attempt,
verified that a repeat evaluation left it free, then stopped and
restarted the manager and checked that it could request a new sample.
The worker consumes the pending request under the OpenThread lock
after lwIP apply and relock. It checks the same instance, live link,
partition, session, discovery epoch, favored prefixes and route
readiness. Stop or a successful policy evaluation clears the request.
OpenThread checks readiness again when its timer fires. Only a manager
with zero successful enqueues can register this request. A pending
output confirmation uses the existing delayed retry. The generated
callback retains no manager pointer.

### Faults during installation-triggered evaluation

The same 100 seeds exercised six additional Nexus arms. The simulation
uses the generated OpenThread scheduling code, a modeled worker and
readiness callback, and the test forwarding paths. Each fault shares
the clean notification's initial policy attempt, installation time,
pre-restart trace and request bytes.

| Injected change | First positive advertisement | Successful replies |
| --- | --- | ---: |
| Stop after scheduling, before timer dispatch | None during 6 s observation | 100/100 via B both ways |
| Install another OMR for 5 s before timer dispatch | 6–3,214 ms after original routes returned | 100/100 |
| Reject first enqueue | 2,029–3,958 ms after refusal | 100/100 |
| Reject first enqueue and remove routes | 7–3,685 ms after restoration | 100/100 |
| Drop after enqueue, omit output confirmation control | 7,000–10,948 ms before restoration | 0/100 |
| Drop after enqueue, require output confirmation | 13–3,805 ms after restoration | 100/100 |

Stop occurred before the manager prepared any new route option.
The only zero-lifetime OMR advertisement was the original withdrawal.
During replacement, changing A's installed prefix advanced its discovery
epoch while Thread still favored the original OMR. The modeled gate
rejected 2–3 checks, including the immediate timer. A delayed policy
retry succeeded after the original pair was installed again.

When a send fault also removed routes, the harness detected it on
the following millisecond and restored routes 25 seconds after the
failed attempt. The host sent 1 ms after the first positive advertisement
except in the stop case, when it used B after one second. Every
successful return used B. The premature output control deliberately
omitted the confirmation guard. The candidate retains that guard.
The measurements are simulated. Hardware dispatch and timing remain open.

All four local builds passed `tools/btmf_fleet.py`. The generated
manager matched the Nexus policy source byte for byte before test-only
send fault injection. Its SHA-256 was
`c22ccb3cfc4d2f2811ac7ed06162b4f8319c641c64ea80f185f5791772e427d7`.
The verifier checks the new defer symbol and rejects Nexus fault hooks.
These candidate images were not flashed during the running soak.

| Board | Application ELF SHA-256 |
| --- | --- |
| s3 | `1b6c9630a4f48c600bade614a1e29cfaacc56524877f77f34cd51e04d0a5d7da` |
| waveshare | `81f05b839769d26187eacd822f5725ac3b66ebc637c2faac71b4004eb854ebfc` |
| mp10 | `5918a91c17e402aa9ef88725325f7841e482a3373a766b4145040e3c2fd44d3f` |
| p4 | `189c008b2fb749ecb0231f83d59c836974872a769bed240ae6767d1de910e8fc` |

### Retiring the survivor after the first returning advertisement

Run `python3 tests/rio_retire.py build-ot-radio --sweep` with the radio
Nexus stop-path target. The default set covers keeping B, immediate
withdrawal and paired one- and five-second stops. The sweep adds six
pairs per packet size around the fifth probe and the single-setting
controls below. Each of 100 seeds runs
with both network formation orders and both packet sizes. A restarts
after 4.5 seconds down, with the installation notification above and
no extra address validation delay. B still owns the peer's selected
return path one millisecond after A's first positive RIO. At that
instant the modeled wired host starts 40 echoes through A, 250 ms apart.

For each nonzero stop time, either leave both gateways at medium
preference or lower B's route and RIO preferences at the first send.
Check both route preferences at the peer before stopping B's forwarding
and border routing. Both radios stay attached. Compare startup frames
and all request bytes and timestamps to the same seed with B retained.
For unchanged preference also compare peer observations and LAN replies
strictly before the stop. A missing reply requires a matching forwarding
rejection at B. A different gateway from the peer's initial lookup can
still deliver the packet. Tap order resolves equal timestamps, including
the successful 1,280-byte B reply immediately before its zero RIO in
A-formed seed 68 at 1,040 ms.

| Simulated policy | Runs | Requests | Rejected at B |
| --- | ---: | ---: | ---: |
| Keep B | 400 | 16,000 | 0 |
| Stop B at first send | 400 | 16,000 | 6 |
| Wait at medium preference | 3,200 | 128,000 | 287 |
| Lower B before the same stops | 3,200 | 128,000 | 0 |

All 293 rejections occurred in A-formed trials, one per affected run.
Formation order also changes router IDs. The comparison between
policies holds formation order fixed. Counts below are per 100
A-formed runs at medium preference, measured from the first send.

| Datagram bytes | Stop times (ms) | Rejections in order |
| --- | --- | --- |
| 56 | 0, 996, 998, 1000, 1001, 1002, 1004, 1008, 5000 | 6, 0, 8, 71, 65, 50, 2, 0, 57 |
| 1280 | 0, 1000, 1010, 1015, 1020, 1025, 1030, 1040, 5000 | 0, 0, 0, 0, 2, 13, 19, 0, 0 |

With B lowered, a probe sent by 250 ms always returned via A.
In all stop trials, from the seventh 1 ms sample after stop through
the end at 11 seconds, the peer saw only A publishing the shared OMR
and covering route, selected A and retained its preferred SLAAC address.
This measures one peer with fixed ingress and a modeled worker. Keep
the physical two-peer overlap guard. The experiment cannot establish
host route selection or a safe withdrawal delay on hardware.

#### Separating the two preference changes

At 1,000 ms for short probes, 1,030 ms for full-size probes and
5,000 ms for both, the sweep also runs each override alone. These
1,600 additional trials use the same seeds as the comparisons above.
The table includes the corresponding subset of the original trials.

| B preference lowered | Rejections / 32,000 requests | Runs with a positive low RIO before stop / 800 |
| --- | ---: | ---: |
| Neither | 147 | 0 |
| Thread route only | 0 | 0 |
| Ethernet RIO only | 138 | 432 |
| Both | 0 | 432 |

The peer's covering Thread route was checked independently of B's
configured RIO preference and the actual matching /64 in its LAN
advertisements. In each group with the RIO override, only 32 of 400
short-delay trials emitted a positive low RIO before shutdown. All
400 five-second trials did. Even then, lowering only the RIO lost
60 short probes. With fixed ingress through A, lowering the Thread
route alone sufficed for these returns. Scheduling an advertisement
can change random timing, so the small difference between 147 and
138 losses does not show host steering. The physical test still needs
both directions observed before shutdown.

### Failure to enqueue the first advertisement

On 24 December three more cases in `tests/first_rio.py build-ot-radio`
injected a synchronous no-buffer error at A's first permitted send.
The Nexus executable alone substitutes the error at the platform call.
In the two retry cases the simulated host sent its echo through A one
millisecond after the first positive RIO on the wire. B remained available.

With the policy from `6b9c1c4`, the failed attempt incremented the send
count and bypassed the next readiness check. When A lost its installed
routes for 25 seconds immediately after the error, all 100 seeds emitted
an advertisement 14,118–17,896 ms after the refusal. None of the 100
requests received a reply.

The candidate keeps OpenThread's pre-send hash for loopback detection.
If the first policy send fails synchronously it resets the count, which
also excludes the failed hash from lookup. A zero count after construction
or send schedules a fresh policy evaluation before the SRP enable step.

| Simulated condition | Time from readiness to first advertisement | Replies |
| --- | ---: | ---: |
| Routes stayed installed, measured from refusal | 2,041–3,997 ms | 100/100 |
| Routes absent for 25 seconds, measured from restoration | 29–3,834 ms | 100/100 |

During the outage A deferred 6–9 evaluations and sent no advertisements.
Replay verified one failed attempt, one accepted retry through the first
advertisement, a fresh 1,800-second RIO and a matching reply via B.
The platform returns success when it queues the packet. In `bcb1333`
a subsequent lwIP output failure incremented the local failure counters
but left the next advertisement unchecked. Hardware queue pressure and
host route selection remain unmeasured.

The third case stopped A's manager 500 ms after refusal, while its
retry was pending. In 100/100 seeds A sent a zero-lifetime withdrawal
on shutdown and made no further readiness checks or advertisements
in the following six seconds. All 100 echoes sent through B one second
after shutdown received replies via B.

The four incremental Backbone TMF builds for the synchronous retry
experiment passed `tools/btmf_fleet.py`
with ESP-IDF `9675f1c40ed1`, OpenThread `66adc00a6b3e`, lwIP
`1fca0d20768f` and ethernet_init 1.5.0. P4 used IP101 1.1.0 and
the reference S3 and Waveshare used W5500 2.0.1. MP10 used CH390
0.4.1. Each compiled the same generated
manager with SHA-256 `3eb7633750627d6dd0774c88771c637b36db6f76130e6116b77b986110d1b2d3`.
The verifier rejects the Nexus injection source and symbol in firmware.
This was a build check only. No RCP was queried or flashed.

| Board | Application ELF SHA-256 |
| --- | --- |
| S3 | `dab487aba79c33fe24b69f6866184b71fcbb7f2d15a4816cf679055d5e7a8dfa` |
| Waveshare | `34654bfb83a5947512f41ea422b73c8c197b65bba62c3e3e6132d7356e974019` |
| MP10 | `2ee1d88c9726c034e5fc62d7e3c7d8f54e6279dc5af39bda5a7fbf5e18182e17` |
| P4 | `8c33ef2af672e03e6b383f6d8f7a286ebf41d3413c9641a3577a0491ee04438b` |

### Local output failure after successful enqueue

On 24 December two further Nexus cases in `tests/first_rio.py build-ot-radio`
modeled a successful enqueue with no Ethernet output. The test harness
returned success to OpenThread and omitted A's first send. Both cases
then removed A's forwarding routes for 25 seconds. The host sent an echo
via A one millisecond after the first positive OMR advertisement observed
on the simulated wire. Both cases recorded two SDK transmission successes
through that advertisement. Only one reached the simulated LAN.

| Condition | First advertisement relative to route recovery | Replies |
| --- | ---: | ---: |
| End readiness checks at enqueue | 7,104–10,882 ms early | 0/100 |
| Require successful local output | 28–3,648 ms after recovery | 100/100 |

The candidate deferred 2–5 evaluations while A lacked forwarding routes.
Every successful reply returned through B. An accepted enqueue retains
OpenThread's normal refresh timer, transmit history and SRP enable step.
The next policy evaluation checks readiness again if local output remains
unconfirmed. This does not accelerate a retry when routes stay installed.

In the firmware, a successful `nd_send` for an unambiguous positive
all-nodes /64 matching the installed Thread route confirms the manager
run. Stopping the manager retires its queued advertisements before
withdrawal. If an old send is already in progress, its completion cannot
confirm a restarted manager even when the prefixes and route epoch match.
Separate host tests exercised both races on router and leader paths,
immediate completion, output failure, and unrelated or zero-lifetime
options. An old completion cannot supply a new timing sample. A second
queued advertisement from the same manager still sends after the first
confirms, preserving a withdrawal for a retiring prefix. Both cases
failed before the manager generation was checked separately from the
pending flag. Local output success still needs an independent tap to
establish actual LAN delivery.

The incremental candidate passed four-board build verification with
the same SDK and driver revisions as the synchronous retry experiment.
Each build compiled the routing manager with SHA-256
`1b2584839561e69c838c067ef8f8f612deabd663a29b3cb1446181e85ede06a0`.
These images have no boot or radio observations.

| Board | Application ELF SHA-256 |
| --- | --- |
| S3 | `eb79696f964d69fe3386e3c3fbd54adf8eda2694d48393b800c2fd1f4d763261` |
| Waveshare | `13e408d3c93ff0ae7600bfc1d2e445e404cb092b334d1a82b54a0bab9c897015` |
| MP10 | `e2701536cbe8439046fed66f2eb113ea2cb63ee90d42dc72576087c2a1a9545d` |
| P4 | `6893fe16efc84d5fe9b7cec6e35114e994ebbb3098009a4496fbc6831902220f` |

### Aborted staged handoffs

If steering fails before the stop command, `tools/handoff_trial.py`
attempts to clear both overrides. When both clears are acknowledged,
it checks that both gateways in the interrupted trial appear at medium
in all four Network Data views before another demotion. It waits
30 seconds after the first clean check and reads all four again to
catch a delayed low publication. On both gateways, the runner compares
`ot br onlinkprefix favored` and `ot br omrprefix favored` with the
installed /64s, checks `ot br routeprf` for medium, and requires one
stable medium non-NAT64 `fc00::/7` route in `ot netdata show local`.
The local RLOC can still be pending. A missing prefix or mismatched
local route cannot trigger the extended wait. Injected console tests
verify these failures prevent further demotions and spare stops.
Only a stale low route on the departing gateway qualifies for up to
twenty extra checks 15 seconds apart.
Initial convergence and the delayed recheck share that retry budget.
If the delayed recheck sees low, require three consecutive clean polls
15 seconds apart within the remaining budget. A new low clears the
streak. Insufficient time to observe all three cancels recovery.
The maximum scheduled wait is 340 seconds including ten one-second
convergence waits, plus console time. Every other topology check must pass. A persistent mismatch or
failed verification raises `unconfirmed staged rollback` and leaves the
current gateways forwarding. If a clear remains unacknowledged the
runner still attempts to re-enable MP10 and P4, but blocks further
demotions and spare stops. Temporary OMR settings on active spares
may remain in place. Inspect the active pair before resuming recovery.
Network Data cannot establish the Ethernet RIO preference.

Injected console tests interrupted the Waveshare-to-S3 handoff and
held the Waveshare route low in P4's view, either immediately or after
an initially clean snapshot. A 299-second delay allowed
subsequent restoration of MP10 and P4. When the delayed recheck
failed, clean observations at 300, 315 and 330 seconds allowed recovery.
A return to low at 315 seconds, a first clean observation at 315 seconds
or a persistent mismatch prevented further stops and demotions.
These tests used simulated consoles. Replaying the retained `1ab817e`
builds with synthetic traffic passed all 48 handoffs, 72 post-stop
replies and 24 restoration replies.

