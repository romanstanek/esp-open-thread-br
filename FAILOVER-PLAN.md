# Firmware and failover test plan

The [two-router bench](README.md#dual-border-router-failover) demonstrated
handoff between this firmware and a Waveshare running a different image.
It also showed that requests and replies can use different routers. Use
end-to-end replies, host gateway selection and per-board counter deltas
together when judging a test.

## 1. Close forwarding on every reported Ethernet disconnect

The original host test cleared routes before bringing carrier back.
Skipping the clear reproduced stale forwarding in simulation. The updated
test invalidates the policy and injects a delayed snapshot between link
transitions. The 500 ms worker now receives a wakeup on disconnect.
The host harness exercises a bounded queue, callback failures and
disconnects between samples. It delays a send across a disconnect and
requests a second send before the worker sees the change. Both must be
rejected, even if carrier is back. The next fresh snapshot restores ND.
Manual mode also records the edge and rechecks an owned gateway after
reconnect. Real task scheduling and
Ethernet event ordering still require a physical trial.

A host regression now drops Ethernet again while the replacement
address is undergoing duplicate address detection. The stale address
becomes preferred and its first removal callback fails. Both forwarding
directions remain closed until the next link validates a fresh address
on the same prefix. The physical timing of this sequence remains open.

A second host regression starts the ten-second duplicate-address
backoff twice, once on each link. A missed cleanup callback leaves the
first timer in memory. Reconnecting starts validation immediately, and
the first deadline cannot shorten the second backoff. A further cable
cycle clears that delay. Both forwarding directions stay closed while
the address is tentative, even after the old deadline passes.

The automatic worker also watches carrier during lwIP inspection. When
inspection sees an outage before the Ethernet event, it invalidates queued
ND traffic on the TCP/IP thread and requests an immediate worker pass.
If OpenThread rejects a down notification, the worker retries it before
accepting a new up snapshot. The host test delays an advertisement,
queues four inbound ND messages and restores carrier while the down
notification is failing. No old message may cross the outage. It also
repeats the failure with an explicit disconnect and no queued traffic.

A frame can already be waiting in the lwIP mailbox when the Ethernet
event advances the routing generation. Tagging it only when it reaches
the ND input hook can give it the replacement generation. The hook now
requires carrier, an administratively up interface, successful inspection
of the current link epoch and no pending down notification. A failed
inspection cannot reopen input. After the down transition and inspection,
fresh advertisements can arrive before the worker has learned a route.

The worker also compares the original unicast destination with its new
address snapshot before handing a queued message to OpenThread. Tests
replace the address, invalidate it or return it to tentative state without
changing the link or routing session. Each case suppresses delivery.
A valid local destination still works, and an all-nodes advertisement
survives address replacement. These are simulated queue and link events.
A physical trial needs an independent Ethernet capture to establish when
each frame arrived relative to loss of carrier.

The offline tests also hide the disconnect event and fail an inspection.
Automatic routing discards advertisements queued before the failed check.
Manual routing revokes reverse and service permissions on a failed check
or observed carrier loss. The host tests also keep carrier up while the
gateway address becomes tentative or loses its slot. Both permissions
must expire immediately on detection, and Ethernet discovery must stop
while Thread-local SRP stays available. Restoring the address alone
must not restore those permissions. After a missed callback, the worker removes and
rechecks its owned address for duplicates. Permissions require a new
explicit grant. A separate Thread detach test keeps rejecting the down
notification through router qualification. The disabled manager must
wait for acknowledgment before it can restart.

In automatic mode, keep both routed prefixes stable and assign a
reverse echo endpoint to the router. Test both endpoints on both
interfaces, including replacement of an already valid address. Remove
the address before sending traffic. In the lwIP host test this used to
leave the pair enabled. The address callback now revokes the pair and
both directions stay closed until a fresh grant. A local endpoint also
prevents a new grant. Tentative and unrelated addresses leave the pair
alone. Repeat on candidate hardware in an isolated trial.

Queue an advertisement before Thread detach, then simulate a carrier
drop without an Ethernet event. Repeat after dataset cancellation while
OpenThread rejects the down notification. Restore carrier before running
the delayed send in both cases. The send count must stay unchanged.
Thread shutdown alone leaves the Ethernet link available for withdrawals.
A pending down notification does not establish that a physical disconnect
has already invalidated queued traffic.

A brief outage between successful polls with no driver event is invisible.
These checks cannot remove a route already cached by the wired host.

A failed lwIP route update closes forwarding for that session until a
fresh update succeeds. The host test injects a lost withdrawal and a
failure of both inspection and installation. Record the change in
`Route update failures` from `lab stats` alongside the outage. This
counter tracks failed worker callbacks, including allocation failures,
and excludes normal withdrawals and duplicate address detection.
Even a single failure invalidates queued packets from that session.
The TCP/IP thread releases those copies on the next successful drain
or prune. After two consecutive failures the next worker iteration
stops the routing manager. The worker must successfully apply an empty
update before it can resume advertising. A host may retain an earlier
advertisement until its lifetime expires if withdrawal fails.

- In automatic mode, close the forwarding gate on the disconnect event.
  Invalidate pending snapshots and received ND messages from the previous
  link using a generation number. Keep the operator's routing request set.
- Wake the worker to report the outage to OpenThread even if carrier has
  already returned. Reopen only after fresh prefix selection and successful
  duplicate address detection. Keep orderly withdrawal possible on a live
  link.
- Drive the actual event and policy code in a host test. Deliver down and
  up between two worker samples, then deliver an old snapshot. Expect zero
  transit until a fresh snapshot is ready. Repeat with a different prefix
  and verify the old destination stays blocked.

## 2. Bind automatic routing to the current Thread network

The bench exposed an old Ethernet prefix after restoring a dataset while
the Waveshare manager was disabled. Test this separately on the source-built
image before depending on live dataset changes.

- Record the active network identity at automatic startup. Invalidate it
  on dataset changes. Verify the manager's local prefix separately from
  the favored prefix, which may legitimately belong to another router.
- Exercise A → B → A with different extended PAN IDs and the same network
  name. Test both enabled and disabled manager states. Inspect advertised
  lifetimes, Thread Network Data and host routes. A deprecated prefix may
  remain valid, but must not be advertised as newly preferred.
- If the pinned SDK cannot refresh its cached identity, reject activation
  with a clear diagnostic until reinitialization. Repeating initialization
  with the same interface index does not rebuild the manager in this SDK.

### Check the Ethernet binding before automatic startup

The disabled routing manager shares OpenThread's infrastructure
interface with manual discovery. In the pinned OpenThread simulation,
moving discovery to another interface left that link running even
though routing was disabled. A down notification for the old index
returned `OT_ERROR_INVALID_ARGS`. Rebinding to the original interface
with the link down stopped discovery. Only a matching up notification
allowed the next browse to start there.

On 25 December a host regression reproduced the stale binding in
OpenBR. With an unchanged lwIP index, automatic startup trusted its
cached index and ignored failure to report the old link down.
Startup now reads OpenThread's actual index, reinitializes a mismatched
binding and checks shutdown on reuse. After the lwIP callback it
requires the same Ethernet and OpenThread indices, disabled routing
and a down infrastructure interface before applying a boot profile.
The existing dataset, role and local prefix checks still apply.

The host test changed each index separately during preparation and
also brought the interface up early. All three attempts left routing
unarmed. A subsequent stable restore succeeded. This exercises host
and simulated SDK behavior. Physical driver restart timing remains open.

Host tests at `49bea10` change the dataset or extended PAN ID without a
callback and inject dataset read failures on either side of route
installation. They also exercise first detection during ND output and
rejection of previously queued advertisements. On isolated hardware,
repeat with a packet capture and measure worker latency under ND load.
Reading the dataset accesses NVS under the OpenThread lock. An A → B → A
transition entirely between observations can still escape detection.

For the post-install failure tests at `445af36`, inject loss of the
OpenThread lock or instance after lwIP applies a route. Cover both first
installation and refresh. The failed observation must invalidate the
sample's forwarding policy without changing the Ethernet link epoch.
The next locked pass must withdraw the manager and release its election
weight. Require three fresh seconds with a neighbor before forwarding.
Measure the interval from lwIP installation to invalidation on hardware.
Traffic during that interval is outside the host assertion.

At `96fac20`, inject a single failed active dataset read on leader
promotion. Confirm routing stays cancelled even when the next read would
succeed. In manual mode repeat during Backbone TMF polling and check that
the backbone service stops. Record timestamps and counters only, keeping
the dataset private.

## 3. Qualify two copies of the firmware

Keep a separate raw `lab status` log per board and build. After saving
the logs, verify the application ELF digest, target and UART wiring
offline. Substitute the actual build directories for OTA trials.

```sh
python3 tools/verify.py build-s3 --status-log private/leader.log
python3 tools/verify.py build-waveshare --status-log private/survivor.log
```

Use unprefixed serial lines. Each `app_elf_sha256` line must pair with
a following `host=` line. Mixed builds, missing pairs and mismatched UART
settings invalidate the comparison. Record the radio version separately.
These checks identify the build and cannot establish successful transit.

The role checks now share `main/eligibility.h`.
Permit an attached router or leader on the approved lab dataset. Preserve
the manual leader restriction. Keep forwarding closed while detached,
disabled, a child or on a changed dataset. Test role changes at startup
and during traffic, including a late callback from a previous session.

Use the verified 16 MB Waveshare profile for the second board.
Use a shared OMR /64 for stable-address tests and independent automatic
prefixes for renumbering tests. Record which configuration each run uses.

| Fault | Required evidence |
| --- | --- |
| Graceful withdrawal in either direction | Gateway changes, survivor carries probes, C6 address remains preferred with shared OMR |
| Ethernet loss on either board | Traffic resumes through the other gateway before the failed link returns |
| Power loss of the leader | Survivor maintains or regains attachment, C6 becomes reachable without manual repair |
| Original router returns | Both peers reappear, no repeated gateway oscillation, either working path is acceptable |
| Both routes expire | After the advertised lifetime, no stale gateway or forwarding policy remains |

Run continuous numbered probes with monotonic timestamps. Record lost
sequences, longest outage, first successful reply through the survivor,
role and partition changes, and 1,280-byte IPv6 results. Report cold-start
and steady-state trials separately. Keep raw captures and datasets private.

For the automatic prefix return trial, use the [loaded return
procedure](docs/renumbering.md#optional-loaded-power-return-with-independent-delivery-checks)
to compare Mac delivery, each Ethernet path and the sampled routes.
Keep its results separate from the passive return and the original cut.

For a sleepy peer that changes prefix on Ethernet loss, record its
parent's child address list and the survivor's EID cache around the
[first request to NEW](docs/renumbering.md#address-resolution-immediately-after-cable-loss).
A route advertisement and a preferred address can precede successful
resolution. Record any peer-originated traffic before retrying. Keep
the independent continuous probes running for the entire transition.

### Measure route expiry

Use an isolated Ethernet switch so that unplugging the router leaves the
Mac's own link up. Start with one publisher. Use the actual OMR **network**
and the Ethernet interface selected by the Mac. Keep samples and captures
private. On the same Mac, start the capture first, then the sampler in a
second terminal. The capture requires local packet-capture permissions.

```bash
mkdir -p private
tcpdump -p -i en0 -y EN10MB -s 0 -U -w private/expiry.pcap 'icmp6 and ip6[40] == 134'
```

```bash
python3 tools/route-expiry.py observe fd12:3456::/64 --interface en0 --seconds 3600 > private/routes.jsonl
```

The sampler requires an up, direct link-local route on the selected
interface with a stable link index. Losing that route invalidates the
observation. Its presence does not prove physical carrier. Retain every
indexed row starting at zero. The single-prefix report still reads
older unindexed logs, where an omitted row may be undetectable.

### Gateway path evidence

To investigate a failed peer lookup during an endurance run, record
the same indexed table on the wired Mac. Use the UTC timestamp from
the failed lookup, or omit `--at` for a summary of the whole file.

```bash
python3 tools/route-expiry.py continuity private/routes.jsonl --at "$LOOKUP_UTC"
```

The report assigns positive numbers to link-local gateways within this
file. Zero means on-link and an empty list means no matching usable
prefix row was observed. The bracket includes samples immediately before
and after the timestamp and any tied sample. A missing index, a gap over
three seconds or an event without both bounds invalidates the comparison.
The table can change between samples. It cannot establish which cached
host route the Mac selected, delivery to either peer or why a route
disappeared. Keep raw lookups and tables private.

On Darwin, after the indexed table has its first row, run a second
passive observer to catch kernel events between snapshots. Use a new
private destination for each run. The observer opens an IPv6 routing
socket for receipt only. It issues no lookups or probes and saves only
messages matching the selected Thread /64. Start it separately from
the sampler and leave both running through the fault.

```bash
python3 tools/route_events.py private/routes.jsonl private/events.jsonl --seconds 172800
python3 tools/route-expiry.py continuity private/routes.jsonl --events private/events.jsonl
python3 tools/route-expiry.py failure private/routes.jsonl "$RUN" --events private/events.jsonl
```

New snapshots include the Darwin interface index. Both observers must
agree on that index throughout. Earlier tables remain diagnostic with
`interface_index_verified=false`. An interface name alone cannot rule
out a replacement interface.

Use the last command only after a failed lookup. A two-second timeout
must fit after the current health sample or the previous peer's last
reply. The command reports messages
received within two seconds either side of detection. For host and
lookup messages, `same_destination` compares the destination to the
failed peer's earlier probes. A /64 reply cannot identify a particular
peer. Gateway numbers share the table's labels. A successful GET with
the expected scope, flags and gateway in both surrounding samples
and any sample tied with the event
counts toward `gets_matching_both_samples`. Each nearby GET includes
the Darwin route flags and `matching_both_samples`. A null match
means missing sample coverage, a lookup-only destination or an error.
GET reports a lookup. Inspect the error number before interpreting
add, delete or change messages.

The observer writes a heartbeat every ten seconds. Replay checks
sequence, wall and elapsed clocks, and rejects heartbeat gaps over
15 seconds. `ended` indicates a recorded normal stop. An incomplete
file covers only the recorded interval. Kernel buffers may lose
notifications and default-route responses outside the prefix are
filtered out. Receipt times cannot identify the requesting process,
prove uninterrupted availability or establish advertised lifetimes.

If the collector stopped and saved `failed-route.json`, cross-check the
interruption against the complete timeline prefix and both ping6 streams.

```bash
python3 tools/route-expiry.py failure private/routes.jsonl "$RUN"
python3 tools/soak_paths.py soak "$RUN" --progress
```

The first command expects the en0 collector layout and at least one
previous round. A failed S3 lookup leaves no wired output in that round.
A failed Waveshare lookup leaves only the S3 pair. The checker verifies
the two stable destinations in the sampled /64, the last scheduled slot
and all earlier wired pairs. It distinguishes a command timeout, a
nonzero exit and an unrecognized path. The timestamp records detection
of the failure. A two-second timeout may have begun before the bracket.
For a timeout, `timeout_window.samples` also covers the two seconds
before detection, including timestamp ties and both outer samples.
`complete=false` means there was no sample strictly before that window.
The collector records detection after the command returns, so this
window cannot establish the exact lookup start.
The count of earlier mesh losses comes from the timeline only.

The second command checks the completed intervals against the raw wired
and mesh replies, firmware identities and health records. For a run with
a recorded mesh loss, add `--diagnose-loss` alongside `--progress` and
retain the failed qualification result. A split interval has all requests
on one gateway and all replies on the other. A mixed interval has traffic
on both gateways in at least one direction. The output combines adjacent
intervals with identical counts. Bounds [2, 5] cover three intervals
and counts are per interval. Neither diagnostic can qualify a handoff or
an endurance run. Explicit ROM boot, reset and panic banners after the
first status poll invalidate the replay when present in the captured logs.

For mixed intervals, `split_pairs_per_interval` bounds how many wired
echoes used different gateways for the request and reply. If MP10
counts 25 requests and 40 replies out of 40 probes, exactly 15 pairs
must be split. If both directions count 20 on each gateway, anywhere
from 0 to 40 split pairs is possible in steps of two. The report sums
the bounds over all intervals in `split_pairs_total`. This assumes
isolated traffic with one count per direction in the same interval.
Forwarding counters alone cannot establish delivery or identify the
path of a particular probe. Check [ND activity](docs/health.md#neighbor-discovery-during-endurance)
separately when a gateway has no wired transit.

### Capture route advertisements

For a change between distinct prefixes, use the
[paired renumbering trial](docs/renumbering.md) to record both routes from
the same snapshots and follow the peer's preferred and deprecated addresses.

Use a host-side capture without port mirroring. The report accepts unicast
advertisements and assumes they were sent to this Mac. The `-p` flag avoids
requesting promiscuous mode. Replace the example prefix and duration.
Allow time for a fresh advertisement
from each publisher, then disconnect their Ethernet cables without issuing
`lab stop`. Keep the Mac awake and its clock stable. Continue past the
longest advertised Route Information lifetime plus at least ten seconds.
Stop the capture after sampling finishes. Check for dropped capture packets.
Use classic Ethernet pcap with direct ICMPv6 advertisements. Convert pcapng
to classic Ethernet pcap first if necessary.

```bash
python3 tools/route-expiry.py report private/routes.jsonl private/expiry.pcap
```

The sampler requires an IPv6 route table and an exact /64 on the selected
interface. It excludes down, reject, blackhole and host routes. A missing
IPv6 table or conflicting interface scope invalidates the sample.
The report checks each gateway sample against the most recent matching
/64 Route Information option from that advertiser at the sample time.
A later refresh cannot hide a stale route observed earlier in the run.
The router default lifetime and on-link prefix
lifetime do not set the OMR deadline. The report ignores default routes,
shows next-hop changes and brackets the final disappearance between samples.
Once a gateway matches a positive advertisement, each subsequent gateway
must have a matching advertisement by the time it appears. The last
nonempty sample must include a gateway with the latest expiry deadline.
Exit 0 means timing is consistent with expiry. Exit 1 flags a gateway
present beyond its deadline and tolerance, even if another gateway lacks
evidence. Exit 2 means the run cannot establish natural expiry. This
includes a route disappearing and returning, an explicit withdrawal even
if later refreshed, missing evidence or an early end.
The default tolerance is three seconds. A sample gap over three seconds
invalidates the trial. Treat a lossy capture as inconclusive regardless
of the exit code.

Repeat with both publishers. Check the host route, both routers' forwarding
counters and the peer separately. Restore the cables and confirm fresh
advertisements, route installation and successful probes. A route-table
measurement alone cannot establish recovery of the forwarding path.

### Check the guard against an isolated leader

With the other hosts stopped, start a lone leader and issue `lab auto`.
After the three-second qualification period, verify `ot br state` is
disabled, the host has no new route and the leader publishes no OMR.
Join a peer and check that the manager starts without a second command.
Compare partition IDs before starting traffic. During deliberate splits,
record the number of neighbors on each side. A nonempty neighbor table
does not establish that a particular destination is reachable.

### Separate prefix loss from carrier loss

Keep the Ethernet link and its favored on-link /64 fixed. Remove only the
favored Thread /64 and verify that transit stops while the Ethernet address
remains preferred. Restore the Thread /64 and verify forwarding without
new Ethernet DAD. Repeat with Ethernet disconnected and require fresh DAD.
The worker regression drops the address withdrawal callback during a
brief disconnect. The next successful apply checks the link generation,
releases the owned address and waits for fresh DAD even on the same
prefix. The lwIP test checks the tentative state and preserves a slot
reassigned to another address. For board timing, capture neighbor
solicitations and advertisements.

### Replay a shared-prefix Ethernet cable pull

Use the [four-board checklist](docs/four-board-failover-checklist.md)
after the endurance owner releases the bench. Capture one independent
Thread peer and two gateways sharing its OMR /64. Leave the host link up.
Keep the original console, Network Data, host route and switch records.
The cable timestamps must come from an independent carrier observation
on the tap clock. Record the maximum alignment and event timestamp error
in nanoseconds. A console poll alone does not timestamp a cable pull.

Start a full Ethernet tap before both positive /64 advertisements.
Collect one continuous numeric `ping6 --apple-time` train at 1 Hz.
Use a fresh capture per direction and payload size. Keep the tap running
through the ping summary and allow a tail for delayed replies. Check for
dropped frames. Use the host time zone, Unix nanoseconds and the actual
number of requests for offline replay.

```sh
python3 tools/cable_trial.py "$TAP" "$HOST" "$PEER" \
  --macs "$HOST_MAC" "$A_MAC" "$B_MAC" --routers "$A_LINK_LOCAL" "$B_LINK_LOCAL" \
  --ping "$PING_LOG" --zone "$ZONE" --count "$COUNT" --size "$SIZE" \
  --down-ns "$DOWN_NS" --up-ns "$UP_NS" --uncertainty-ns "$EDGE_ERROR_NS"
```

Here `old` is A, the router whose Ethernet was unplugged, and `new` is B.
Use 8 or 1,232 payload bytes. The following are minimum replay checks.

- Both gateways must advertise the prefix before the train. A must stay
  silent on Ethernet during the outage. B's advertisement must remain
  live through the last reply. A must advertise again after reconnect
  and keep its route live through that reply. Matching withdrawals,
  conflicting paths and ambiguous packet times invalidate the replay.
  Preserve the measured uncertainty even if it makes a run inconclusive.
- Require both the host and the tap to measure an RTT below one second
  for every reply credited as timely, including the survivor reply
  bracketed by the console polls. The 20 ms RTT comparison tolerance
  only matches observations. In each send phase, `host_late` and
  `tap_late` list sequences reaching one second on each clock, and
  `late` is their union. Carrier crossings and arrival order still
  use the tap timestamps.
- The first request and the six immediately before disconnect must
  complete in under a second through A on ingress. One additional probe
  may be in flight at disconnect if its reply is observed. It counts
  separately from requests sent during the outage.
- At least one request and reply via B must both occur inside the outage
  with RTT below one second. Review `first_survivor_after_down_ns` and
  `max_reply_gap_ns` alongside late and missing sequences by send phase.
  The first survivor receipt may itself be late.
- After A advertises again, finish with at least six consecutive replies
  in order, each under one second. The host can keep using B. Add
  `--require-return` to require a timely round trip via A among the final
  six replies after that advertisement. All earlier replies must arrive
  before that streak. Report asymmetric paths and losses even on success.

### Correlate cable loss with both consoles

The command above checks the wire alone. For a candidate run, use the
exclusive owner's bounded console exchange on both gateways. Preserve
the four-board preflight and keep the echo stream isolated. Start the
tap first. The example assumes `host` and `peer` are IPv6Address objects
and `build_root` points at the verified Backbone TMF fleet.

```python
from cable_console import collect

collect(new_private_path, ("mp10", "p4"), build_root, expected_report_sha256,
        host, peer, duration_s, exchange=exchange, ready=signal_probe_owner)
```

Supply complete command replies without prompts or command echoes.
Keep OpenThread's final `Done`. By default the collector uses only `lab status`,
`ot br state`, `lab health`, `lab boot`, `ot br omrconfig`, `ot br routeprf`
and `ot br rioprf`. It compares the displayed next-boot summary and live
route preferences at opening and closing. These readings cannot rule
out a temporary setting change between checks.

The readiness callback runs after the
opening checks and must return promptly. Arrange for the independent
probe owner to start after that signal. Leave at least 100 ms between
the opening health replies and the first request, and between the final
reply and closing health reads. Include startup and tail time in
`duration_s`. Console exchanges and gaps must each fit within three
seconds. Leave the tap running until the end. Preserve incomplete files.

Append all four options below to the wire replay command. Use board
names in the same order as the gateway MACs, A first and B second.

```sh
--polls "$POLL_LOG" --boards mp10 p4 --build-root "$BUILD_ROOT" --report-sha256 "$EXPECTED_REPORT_SHA256"
```

For a short, shared-prefix test on a survivor with
[active return tracing](#trace-replies-on-an-active-gateway), pass
`trace_return=True` to `collect` and add `--require-return-trace` to
the replay. Limit the uninterrupted ping train to 64 requests starting
at sequence zero and set `duration_s` to at most 85 seconds including
startup and tail. Allow time for the last poll and console exchanges
within the firmware's 90-second trace limit. The survivor must have
no existing trace. The collector arms `lab returntrace HOST PEER` on
B before signaling readiness and ends it before the closing polls.
Leave 100 ms of clearance on both sides of the train inside the trace.
If cleanup is unconfirmed, check the survivor console before another
trial. A missing acknowledgement invalidates the run even if cleanup
succeeds on retry.

Replay checks any recorded trace against the pinned survivor image,
the tap's echo identifier and payload, the two console clocks and
forwarding counters. Each entry in `missing_paths` records the request
phase, ingress and whether that ingress was disconnected. A null
`survivor_return_stage` means no trace was supplied. A traced
`not_seen` means B did not observe that reply, including when the
request went to an unplugged A. `output_accepted_locally` can include
packets waiting on neighbor resolution. Only the independent tap and
host log establish delivery. Use `--require-return` separately when
the test also requires a restored round trip via A.

With both consoles, inspect `console.recovery_relative_to_rio` for A.
The tap's first positive OMR advertisement after reconnect is time
zero. For `routes` and `manager` separately, the bounds run from the
start of the last inactive read to the end of the first active read,
expanded by 100 ms on each side for console clock error. Negative
offsets precede the advertisement. The order is `before_rio` or
`after_rio` only when the entire interval lies on that side.
Touching zero is `unresolved`. Investigate a gateway still reporting
inactive routes after it advertises. These samples cannot establish
the exact transition instant or rule out changes between reads.
Check the separate round-trip evidence for delivery.

When a route refresh shares the final reply timestamp and changes
the expiry deadline, replay rejects the ambiguous remaining lifetime.
This also applies to the power recovery checks.

On 24 December, `tests/cable_console.py --fleet` replayed 48 synthetic
trials per pinned fleet, covering all 12 ordered pairs, both payload
sizes and symmetric and asymmetric replies. With `ba5f243`, requests
10 and 11 went to disconnected A. B saw neither reply. Request 12
was the first to use B. B accepted 18 outputs on the symmetric path
and 28 when the last ten requests entered A and returned through B.
The same matrix passed on `d9e16f9` without active tracing. Separate
fixtures in `tests/cable_trial.py` varied the return stage of missing
sequence 15 for both payload sizes while holding the tap and ping
records fixed. These checks exercise replay only. A physical trial
still needs independent carrier, tap, console and host observations.

The combined check requires uninterrupted boot IDs, consistent uptime,
reset reason and boot restore records, stable router roles on channel 20,
and the same partition and prefixes. It compares forwarding counters with
tap paths and reports IP errors and denials. In this OpenThread build,
`stopped` means the border routing manager remains enabled but is not
running. A must report inactive routes and `stopped` on both sides of
a timely round trip through B during the outage. Keep the cable out long
enough to observe that interval. B must remain ready and running. A must
return to ready and running. A disabled manager fails replay.

Sampled console state cannot exclude a brief intervention between reads.
Keep independent switch timestamps and full console logs. Check board
identity, the shared dataset, capture drops, and final route and boot
settings separately. A changing OMR requires the
[renumbering trial](docs/renumbering.md).

### Distinguish loss of power from a reboot

Record at least 30 seconds of successful traffic before the fault and
continue through leader election and at least another minute of replies.
Use `python3 tools/watch-failover.py <C6-OMR> --count 300` on macOS.
The monitor checks for an up gateway route to the peer's /64 or an
exact host route, with a link-local next hop scoped to the selected
interface. It refuses a default route or discard route at launch.
During a trial, `route - missing` indicates a failed lookup and
`route - unusable` indicates an unsuitable or ambiguous route. The
route table alone cannot prove that a gateway forwarded the packet.

Repeat with `--payload 1232` to exercise the IPv6 minimum MTU. A nonzero
exit can mean missing replies or an incomplete trial. Check the summary.
The monitor reports the longest run of missing sequences, the next received
sequence after each run and the longest time between first arrivals of
distinct replies. A trailing gap has no observed recovery. The arrival
interval includes the normal probe interval. Use the route log and board
counters to identify the survivor, since replies can arrive out of order.

To observe two peers during an existing workload without adding probe
traffic, use the route-only mode on the same Mac.

```sh
python3 tools/watch-failover.py "$PEER_A" --observe-pair "$PEER_B" --interface "$IFACE" --count 121
```

This schedules one pair of local route lookups per second. The JSON
summary assigns gateway numbers in order of observation and omits
addresses. A null gateway denotes a failed or unusable lookup. A
nonzero exit indicates missing observations or a lookup problem.
`split_samples` counts pairs that selected different usable gateways.
The two reads are sequential and can straddle a route change. Changes
between observations can go undetected. Keep this diagnostic separate
from the ping capture and delivery results.

For a repeatable ping record, append `--capture private/trial-01` to the
live command. Each run requires a new directory. It contains the UTC
start time, peer, interface, probe count and payload size in `trial.json`,
monotonic route changes in `routes.log` and raw probe output in `ping.log`.
Keep these files private because they contain network addresses.
Run `python3 tools/watch-failover.py --replay private/trial-01` to recompute
the summary offline. An interrupted run may retain partial logs. Replay
rejects a missing, repeated or mismatched transmission count and checks
the received count against unique replies when that count is available.

To separate gateway loss from election latency, correlate the wired
request capture with the fault marker, gateway selection and the
survivor's timestamped promotion and recovery messages. Record the first
zero-based request sequence **sent** at or after each event. For example,
if the fault, handoff, promotion and end of election recovery begin at
sequences 35, 58, 92 and 97, replay with

```bash
python3 tools/watch-failover.py --replay private/trial-01 --windows 35 58 92 97
```

The summary groups probes by send sequence into baseline, gateway change,
intervening traffic, election and subsequent traffic. A reordered reply
stays in its original group. `late` counts first RTTs of at least 1,000 ms,
`untimed` counts replies without a usable first RTT and `max_rtt_ms`
uses only known first RTTs. The exit code still reflects probe loss.
Report delayed service even if every sequence returned.

For unattended analysis append `--require-timely` to the replay command.
It returns success only with a matching transmission and receive summary,
one timed reply per probe, every RTT below 1,000 ms and no duplicate
markers or extra reply sequences. This checks the entire capture, including
the baseline. A passing result alone cannot show that a fault occurred or
that a particular gateway was selected. Keep the observed phase markers
and independent route evidence.

Use these windows only when the events are independently observed in
that order. Events between the same two sends share a sequence. An
empty window says `no probes sent` and provides no latency sample. If the
events overlap, the trial ends before recovery, or clocks cannot be
aligned, retain the unsegmented report. Route polling timeouts do not
establish gateway loss, and the groups alone cannot establish causation.

Test a powered-off router and a freshly rebooted, idle router separately.
Earlier images answered neighbor discovery while idle. Current images
defer Ethernet startup until a lab command or a matching opt-in boot
profile requests it. Disable the profile for the idle trial.
Record the selected next hop and the idle board's denied counter before
intervening. If the route remains stuck, report how long it was observed
and when any intervention occurred. Do not count assisted recovery as an
unattended pass. For each run record which node actually becomes leader.

### Reproduce lost replies on the Thread return path

Run `tools/test-return-path.sh` with the pinned SDK. The Nexus simulation
forms three routers. Two publish the same on-mesh prefix and equal-preference
`fc00::/7` routes, as in the [MP10 trials](docs/mp10.md#silent-resets-with-experimental-mp10-firmware-december-22).
The survivor sends echo requests using a stand-in address for the wired
host. This isolates Thread routing from Ethernet gateway selection.

When the peer's selected border router loses power, the first four echo
replies fail. Each failure increments both the peer's direct retry expiry
counter and the failed neighbor's link failure count. On the fourth
failure the peer selects the survivor. Probe five succeeds at both 1 Hz
and 4 Hz. See `kFailedRouterTransmissions` in the pinned OpenThread
`src/core/thread/mesh_forwarder.hpp` and `UpdateNeighborLinkFailures`
in `mesh_forwarder.cpp`. Losing the other router causes no missed replies.
Withdrawing the selected external route and waiting until the peer selects
the survivor before shutdown also avoids misses in this simulation.

The [test](tests/return_path.cpp) records route choices and per-neighbor
failures in `build-ot-return/return.log`. It does not exercise the firmware's
stop sequence, Ethernet timers or the later leader election. On hardware,
repeat at both rates and capture the destination of failed transmissions
alongside the peer's router table. For planned shutdown, record when the
peer stops using the departing route relative to when forwarding stops.
A request to update Network Data alone does not confirm convergence.

### Test planned maintenance separately from sudden loss

Immediate power loss after requesting withdrawal still lost four replies
in Nexus. Lowering the departing router's external route preference to low
and waiting for the peer to select the medium route preserved both routes.
One probe before shutdown and five after succeeded. Peer confirmation
took 2 simulated milliseconds in this topology. Do not use this as a
delay on hardware.

There is a second failure mode. If the replacement fails while the
original router advertises low preference, the peer still selects the
failed medium route after four unacknowledged sends. The fifth reply
also fails without another direct retry expiry. Restoring equal preference
on the remaining router recovered the simulated path. Keep automatic
demotion out of the default firmware. Test recovery when the leader
disappears before designing any timed rollback. Keep `lab stop` immediate.

For a controlled bench trial, record both routers' short addresses,
partition, baseline preferences and boot settings. Start from known
automatic settings. Use `ot br routeprf low` on the departing router
while it can still forward. Observe the peer's `ot netdata show` until
the same two locators advertise low and medium for `fc00::/7`. This
only demonstrates Network Data propagation. Test Ethernet steering
separately with `ot br rioprf low`. Require the new host gateway,
continuous end-to-end replies and paired survivor request and reply
increments before proceeding. On timeout, role change or lost traffic,
abort the shutdown and restore the original preferences. Use
`ot br routeprf clear` and `ot br rioprf clear` only for settings known
to have been automatic. Verify recovery independently.

### Replay a cancelled demotion

Run `python3 tools/maintenance.py --cancelled TRIAL.json` against a
saved, isolated trial. The checker only reads evidence. Keep the
departing gateway online. The replay covers the case where the peer
missed the demotion and both directions later selected the survivor
at equal preference. Other recovery paths need separate evidence.

Use the ordinary maintenance fields from `python3 tools/maintenance.py
--help` and the [synthetic example](tests/maintenance.py) in
`cancellation()`. All times are integer milliseconds on one monotonic
clock. Add these two top-level fields.

- `automatic` must be `{"routeprf":true,"rioprf":true}`. Confirm the
  original settings independently. A medium readback alone cannot
  distinguish automatic preference from an explicit medium override.
- `commands` lists four completed commands on the departing board in
  strict time order. Each record has the form
  `{"board":"s3","command":"ot br routeprf low","start_ms":200,"done_ms":250,"result":"Done"}`.
  Record one `low` each for `routeprf` and `rioprf` after preflight and
  before `deadline_ms`. Record one `clear` each only after the timeout
  sample finishes. Either order within each pair is valid.

Add `peer_ms` and `gateway_ms` for the fresh peer lookup and wired
gateway observation in each sample. Both must precede or equal that
sample's completion time `at_ms`. Record the departing board's effective
`rioprf` and a `views` object keyed by both board names and `peer`.
Each view is `[Data Version, departing route preference]` from
`ot leaderdata` and the departing locator's `fc00::/7` entry in
`ot netdata show`. Use the full Data Version, an 8-bit number. Each
gateway update must advance by 1–127 modulo 256. The peer misses the
intermediate update, so the jump from its timeout version to its
recovered version must also advance by 1–127. For example, 255 → 0 → 1
passes, but 255 → 126 → 127 leaves the peer with an ambiguous jump of 128.
The stale peer must be a router. The leader can be either gateway or
another node outside the sample. All samples require stable roles,
locators and partition, no elections, denials or retry expiries, and
exactly two medium routes in the peer's view.

1. At preflight require agreement on medium preferences, one common
   version and both peer and host selecting the departing gateway.
2. Observe the peer and host at or after the deadline. Both routers
   must see the same newer version with the departing route low and
   its RIO low. The peer still has the original version and choice.
   The wired host may already have switched.
3. After both clears complete, sample both paths again. Require medium
   preferences and a new common version. Require the host and peer to
   select the survivor. Keep survivor request and reply counts unchanged
   through this observation.
4. Close at least two successive intervals with independent, matched
   echo probes. Each must add exactly one survivor request and reply.
   Repeat both lookups after each reply and require stable selection
   and version.

The result reports when the timeout was observed, when both clears
completed and when restored routing was sampled. It cannot establish
continuous service between observations or authenticate the log.
Start a new preflight for any later attempt. A cancellation replay
never authorizes shutdown.

### Replay peer retry evidence

Run `python3 tools/peer_retries.py private/trial.log` with sibling
`trial.peer` and `trial.ping` files. Use the survivor format below and
a macOS PING6 header. Timestamp each peer `ot counters mac` command
on the same clock within 10 ms after sampling the survivor. Preserve
the CLI echo, counter lines, Done and asynchronous MeshForwarder messages.
Use one probe per poll through the outage and first reply. The tool
checks packet length, reverse IPv6 endpoints, a consistent failed short
destination, direct retry deltas and a quiet baseline. It reports neither
IPv6 endpoint. Compare the next hop with the pre-fault locator records.
The tool does not determine who owned an address or prove sequence identity.

For a quiet direct link, add `--require-mac` to check the full peer MAC
capture. Each missed probe must coincide with one missing acknowledgment.
The first reply interval must contain an acknowledged frame and no new
ACK gap. The check rejects concurrent aborts, busy channels, CCA errors
or indirect retry expiries. Other successful traffic can share the window.
The counters alone cannot identify the failed frame.

### Separate gateway selection from survivor traffic

Run `python3 tools/handoff.py private/reset-s.log private/reset-w.log`
on the dual-router console monitor logs. This is a separate input from
`watch-failover.py` captures. Each file must cover one reset and use the
same monotonic clock for the reset marker and survivor status samples.
Use `s` for Espressif S3, `w` for Waveshare S3, `p` for P4 and `m` for MP10. Use only
two gateway labels per reset trial. Record elapsed seconds,
the Mac's selected gateway, the survivor's role, a routes-ready bit and
its cumulative echo counters. A short example follows.

```text
29.0 s router 1 requests=0 replies=0 denied=0
reset 30.8
31.9 s router 1 requests=0 replies=0 denied=0
32.9 w router 1 requests=1 replies=0 denied=0
33.9 w router 1 requests=2 replies=1 denied=0
```

The tool measures the first observed gateway change, request and reply
counter increments, and the largest polling gap through that reply.
Use a single probe stream. The counters can include unrelated traffic.
Keep the default strict replay for an idle survivor. When the survivor
already forwards replies for the outgoing gateway, run
`python3 tools/handoff.py --asymmetric LOG` separately. The log must show
reply-only growth before reset, then at least one unchanged counter poll
after reset on the old gateway following the last such increment.
The reported `pre_switch_return_replies` are excluded from recovery.
A request or denial before the switch still invalidates the run.
Use the Mac's ping log to establish delivery. These counters cannot
identify which probe triggered a reply.
The survivor must be a ready router or leader and keep its baseline role
through the first reply. Analyze a simultaneous role change separately.
Same-sample events have zero observed separation but may occur apart.
The `*_min_s` and `*_max_s` fields bound each interval using adjacent
polls, assuming events follow the reset marker and occur in order.
For reset-to-gateway and reset-to-reply, the observed delays also give
the upper bounds. In the example, the gateway changes between 1.1 and
2.1 seconds after the marker. The first request appears in that same
poll, so its delay from the change could be anywhere from 0 to 1 second.
Route lookup and console reads are sequential. These estimates depend on
poll timing. The reset marker precedes the USB reset command.
Keep recording for at least one more poll if the gateway change and
first reply appear together. An immediate return to the original gateway,
or an unready or ineligible survivor on that next poll, makes that single
observation ambiguous. Once two polls have shown the new gateway on a
ready router or leader, a later return or readiness loss is a separate
event. A file ending at the first reply can establish timing but cannot
show that the change held.

The analyzer checks later samples for unknown or third gateways, counter
resets, unmatched reply increments, non-increasing time and ready routes
reported while detached, disabled or a child. It rejects malformed,
prefixed or control-corrupted sample records and additional reset markers.
Use UTF-8 logs with LF or CRLF line endings. A bare carriage return is
ambiguous and invalid. Election notes and ping summaries do not extend
the measured intervals or polling gap. Later elections and probe loss require the separate ping
analysis above.

In ten saved S3 reset runs across firmware revisions the gateway change
appeared 4.0–27.3 s after the marker. The first request increment preceded
the first reply increment by 4.0–4.2 s in all ten. Each survivor counted
four requests before the first sample with a reply and no new denials.
The December 21 runs both measured 22.7 s to the gateway change, then
1.0 s to the first request. Their largest polling gaps were 1.7 and 1.8 s.
These counters advance before lwIP output. They cannot prove radio
delivery or establish which requests received replies.

For the next attended run, correlate the first five requests with
survivor `lab health` IP transmit success and failure deltas, the peer's
IP receive and transmit counters, and wired capture timestamps. Record
the peer's route to the Ethernet prefix. Keep the gateway change and the
later leader election separate when comparing changes.

### Replay a selected leader power cut through election

Repeat [both physical directions](README.md#physical-leader-power-loss-with-the-guards)
with the same shared OMR and a separate Thread echo peer. A is the
selected leader at the start. B is the surviving router. Map each MAC
and verify both roles and the peer's address before capture. Use the
power checks above to exclude USB back-power. Keep a synchronized tap
on the host's wired segment after checksum offload. Save full classic
Ethernet pcap without FCS, including both routers' advertisements.
Keep the two payload sizes in separate runs.

Start the tap first. Record the host stream with
`tools/watch-failover.py --capture` as above. Collect at least 30 seconds
of successful probes via A before cutting power to A and its radio.
Keep the Ethernet link to the Mac up. Record the physical power edge
on the tap clock. Bracket B's promotion from the start of its last
confirmed router poll to the end of its first confirmed leader poll.
Include clock uncertainty in those bounds. Continue for at least a
minute of successful replies after election and recovery, then finish
capture before restoring A. Check tap drops, console identity, partition
and the actual power state separately. An ambiguous power edge or a
capture gap makes attribution inconclusive.

Use Unix nanoseconds for all markers. Supply the numeric host and
peer addresses, host log time zone and actual ping count.

```bash
python3 tools/power_cut.py "$RUN/tap.pcap" "$HOST_IP" "$PEER" \
  --macs "$HOST_MAC" "$A_MAC" "$B_MAC" --count "$COUNT" --size "$SIZE" \
  --cut-ns "$CUT_NS" --promotion-start-ns "$LAST_ROUTER_START_NS" \
  --promotion-end-ns "$FIRST_LEADER_END_NS" --ping "$RUN/ping.log" \
  --zone "$ZONE" --require-windows > "$RUN/power-cut.json"
```

The replay requires contiguous 1 Hz requests starting at sequence zero.
It rejects a captured withdrawal for the peer's /64 or a more specific
route from A, any frame sourced by A at or after the cut, and a reply
to a request addressed to A after the cut. Pre-cut requests can return
through B. Late returns do not count as first recovery. With
`--require-windows`, host and tap must agree and the successful baseline
and final post-promotion send spans must reach 30 and 60 seconds.
Omitting the flag permits short diagnostics with six initial and six
final successful probes. Exit zero means the replay is consistent.
Inspect the losses even when replay succeeds.

- `path_changes` shows each change in wired request destination, including
  any return to A. `old` means A and `new` means B. The promotion bracket
  includes both endpoints. Requests inside it have uncertain ordering
  relative to the role change.
- `missing_pre_cut` lists unanswered requests sent before power loss.
  `late_pre_cut_replies` counts replies to those earlier sends that arrived
  after the cut. Add only the missing sequences to the post-cut loss total.
- `post_cut_loss_runs` counts consecutive missing replies by request
  destination. A missing reply via B does not identify where it was lost.
  `by_send_phase` separates the three intervals by request time.
- `first_b_after_cut_ns` uses the earliest receipt for a post-cut B request.
  `first_six_start` and `sustained_start` are sequence numbers for the
  first six successes and final uninterrupted success run.
  `sustained_after_cut_ns` uses the reply to that final run's first request.
  Reordered replies can arrive earlier. `max_reply_gap_ns` measures the
  largest arrival gap starting with the last reply before power loss.

### Derive the promotion interval from the surviving console

For an isolated direct takeover trial, the existing console owner can
record both roles before the fault and continue polling the survivor.
This option tests the guarded path with a shared OMR and uninterrupted
automatic route readiness. Use the manual markers above for diagnostics
when the partition ID stays the same, the hold never starts, forwarding
disarms or the survivor must detach and rejoin.

Add `tools` to the Python module path. Supply the actual board names
in departing, surviving order. The bounded `exchange(board, command)`
callback must return the complete reply without prompt or echo. Start
the tap first. Allow enough lead time to capture a positive multicast
/64 RIO from each identified gateway before starting the ping train.

```python
from power_survivor import collect

collect("private/cut/polls.jsonl", ("mp10", "p4"), exchange, duration_s=420)
```

This historical collection mode issues only `lab status` and `lab health`.
It does not verify the departing router's saved profile. For a new
candidate with `lab boot check`, use the following call instead. Pass
the clean qualification checkout as a Path and the independently
recorded report SHA-256 from the selected build. Run
`python3 tools/qualify_fleet.py --check` there first.

```python
from power_survivor import collect

collect("private/cut/polls.jsonl", ("mp10", "p4"), exchange, duration_s=420,
        builds=candidate_root, report_sha256=expected_report_sha256,
        ready=probes_ready.set)
```

Use a fresh unset event for `probes_ready` and a nonblocking callback.
Start the independent host probes only on that signal. Stop if the
collector exits early or stops polling. The callback never controls
power. The collector checks all four ELF digests against the report
and reads the two participating routers. It brackets A's read-only
`lab boot check` with two identical status snapshots, then requires a
ready leader and survivor sharing a partition, channel and routes.
Both must have boot IDs and B must report transport health. Keep the
bench quiet until the check finishes. A mismatch, incomplete reply or
unsupported firmware must stop the trial before power is removed.
The saved dynamic RIO preference is compared to its effective value
for a leader. Record the intended dynamic or fixed policy separately
with `lab boot`.

The helper creates a private file. Complete the probes and reply window
before the closing health poll. The helper does not initiate any power change. Keep the
separate power edge measurement and original console recordings. Ensure
that polling the leader before the cut does not introduce USB back-power.

Keep the host boot ID in every raw status reply. The checker uses the
retained ELF for each board to determine whether to expect a UART or P4
boot ID. The survivor must retain its ID through promotion even as its
role and partition change. The candidate collector reads the departing
board twice before the cut. Historical captures have one observation.
A new boot can be checked only on return.

```sh
python3 tools/power_cut.py "$RUN/tap.pcap" "$HOST_IP" "$PEER" \
  --macs "$HOST_MAC" "$A_MAC" "$B_MAC" --routers "$A_LINK_LOCAL" "$B_LINK_LOCAL" \
  --boards mp10 p4 --build-root "$BUILD_ROOT" --btmf --polls "$RUN/polls.jsonl" \
  --count "$COUNT" --size "$SIZE" --cut-ns "$CUT_NS" --ping "$RUN/ping.log" --zone "$ZONE"
```

For the candidate collector add `--report-sha256 "$EXPECTED_REPORT_SHA256"`
to both the cut and paired return replay commands. Require the resulting
`boot_profile_checked` flag in the cut result and verify the board order
and `candidate` entry. Neither the historical logs nor a saved status
excerpt can substitute for the new check. Guarded cuts require Spinel
counters on both survivor health polls and USB counters on P4.

The candidate collector checks the survivor's echo history format
against its ELF before calling `ready()`. During [offline replay](docs/health.md#check-retained-histories-across-recovery-and-endurance-polls)
the survivor must retain the same unmodified entries through election
and return. The rebooted host starts a separate history. The 8-byte and
1,232-byte forwarding probes do not themselves advance these local
32-byte echo counters.

Use unscoped link-local addresses. Omit `--btmf` for standard factory
builds. The `--routers` option can also accompany manual markers.
It checks the observed /64 lifetimes through the power cut and the
survivor's coverage through the final echo reply. A refresh cannot
repair a gap. Conflicting MACs, VLANs, a third advertiser for the /64,
a more specific route to the peer, an unexpired on-link prefix
advertised for the peer or an observed withdrawal invalidate
this strict trial. Advertisements alone cannot establish Mac route use.

Keep Neighbor Solicitations and Neighbor Advertisements in the capture.
`route_coverage.neighbor_advertisements` counts direct ICMPv6 type 136
frames targeting each gateway's link-local address. A zero count gives
no evidence about the Router flag. Replay rejects conflicting identities,
bad checksums, a cleared Router flag and solicited multicast replies.
When investigating a change, inspect the preceding NS for an unspecified
source, the gateway address as target and the corresponding solicited-node
destination. For that duplicate-address probe, an active gateway should
answer all nodes with Router and Override set and Solicited clear.
Correlate the tap with the Mac's route and lookup history. The presence
of a reply alone cannot establish what changed the Mac's routing table.

With `--polls`, omit both manual promotion times. The replay requires
the long probe windows, consistent host and tap reply hop limits,
matching firmware and transport, stable router IDs, and a change from
one shared initial partition to a new leader partition. It checks
survivor uptime and Thread role counters across the traffic. Verify
the peer's membership independently. The last post-cut router poll's
start and the first leader poll's completion bound the election. The
checker pads both ends by 100 ms and rejects an interval over five
seconds, a clock offset change over 100 ms, or any individual exchange
or inter-poll gap over three seconds. Verify synchronization separately.

The survivor must record one hold promotion and drain its queue by the
last poll. The role snapshot precedes the counter read, so the promotion
increment may already appear in the last router reply. Queue counters
must stay unchanged before that increment. Each enqueue or refusal
needs a distinct request sent to B between the padded election start
and the padded end of the poll reporting it. This check assumes no
unrelated echo traffic or old Ethernet backlog at promotion. It bounds
possible queue activity without identifying individual buffered probes.
Lifetime maximum reinjection waits must stay below 3,000 ms. Each rise
also needs a distinct request early enough to have waited that long by
the poll deadline, allowing one millisecond for tick rounding. A
synthetic replay with 500 ms available accepted a reported 501 ms and
rejected 502 ms and 2,999 ms. An unchanged maximum from a prior
election does not need a new request. A request can drop
before admission and an admitted packet can fail to reach the wire.
Review refusals, drops, IP errors and recovery time separately. A
successful replay can include packet loss.

### Verify the original leader's automatic return

Use the same isolated bench, synchronized clocks, two gateway identities,
wired host, Thread peer, VLAN and payload size as the guarded cut above.
Before the cut, verify that A has a matching saved automatic profile and
keep its read-only `lab boot` output. Record the actual power edges
independently. Verify the dataset, radio identities, effective preferences
and Ethernet cabling separately. Keep a continuous console log so that
any manual intervention or extra restart is visible. Do not change a
shared endurance run to collect this evidence.

1. Finish the cut capture and polls with A still off. Leave B and the
   peer running. Start a fresh capture on the same tap. Include B's
   positive /64 RIO before the first echo request.
2. Use the existing console owner and a fresh private path. Each
   `exchange(board, command)` returns an echo-free, prompt-free reply
   within three seconds. Reconnect A's identified console without
   resetting or powering it through serial. Do not run `lab auto`.

   ```python
   from return_routers import collect

   collect("private/cut/return.jsonl", ("mp10", "p4"), exchange, duration_s=420)
   ```

3. In parallel, after the initial B status and health reads, start
   another numeric timestamped 1 Hz ping6 stream at sequence zero.
   Allow at least 30 seconds of successful request times entirely via B.
   Restore A and its radio between probes. Record the synchronized
   power-on time in Unix nanoseconds. Continue until A advertises the
   same /64 and at least 60 seconds of consecutive successful sends
   follow that advertisement. Finish the probes and replies before the
   scheduled closing B health read. The collector then reads A's status
   and health and B's status. Retain the complete captures and check
   both taps for drops. Adjust the collection duration before starting
   if the bench needs a longer window.

Replay the original cut and the return together. Use the same board and
MAC order for both. Omit `--btmf` for standard factory firmware.

```sh
python3 tools/power_return.py "$RUN/tap.pcap" "$RUN/return.pcap" "$HOST_IP" "$PEER" \
  --macs "$HOST_MAC" "$A_MAC" "$B_MAC" --routers "$A_LINK_LOCAL" "$B_LINK_LOCAL" \
  --boards mp10 p4 --build-root "$BUILD_ROOT" --btmf --size "$SIZE" \
  --cut-count "$COUNT" --count "$RETURN_COUNT" --cut-ns "$CUT_NS" --return-ns "$RETURN_NS" \
  --cut-ping "$RUN/ping.log" --ping "$RUN/return-ping.log" --zone "$ZONE" \
  --cut-polls "$RUN/polls.jsonl" --polls "$RUN/return.jsonl" --require-round-trip
```

The return replay requires B to remain leader of its promoted partition.
A must report a power-on reset, an armed boot restore, compatible uptime
and a router role in that partition. A's locator can change. The checker
matches the original firmware and radio descriptions, compares B's
uptime and health across the two logs and bounds forwarding counts with
the observed traffic. Each answered request needs a Thread IP send on
its ingress gateway, including completions with an ACK error. Each
observed reply needs a successful Thread IP receive on its egress
gateway. B's traffic between captures cannot satisfy the second window.
These are aggregate lower bounds. No other echo workload may use
these routers.

On images with boot IDs, the return replay also requires a different
ID on A and the same ID on B across both captures, including the gap
between them. Check `returning_boot_id_checked` and
`survivor_boot_id_checked` in `console`. A false value indicates legacy
firmware without that evidence. A changed ID alone cannot establish
the cause or exact number of resets. Preserve the power measurements.

The first Ethernet frame sourced by A must also be possible on this
boot. From the start of A's health read, replay subtracts the 100 ms
clock allowance, the reported uptime and one second for rounding.
This is an exclusive lower bound because the firmware floors uptime
to whole seconds. The frame must also follow the measured power edge.
Link-layer traffic can precede routing readiness. Keep the complete
tap, including non-IPv6 frames. A request addressed to A through a stale
neighbor entry does not establish that A transmitted anything.

Both `recovery` and each matrix row report
`first_transmission_after_power_ns`, the interval from power restoration
to the first captured frame sourced by A. It is an observation on the
tap, not an estimate of the exact boot time.

`--require-round-trip` requires at least one matched request and reply
through A with the request sent strictly after A's first positive /64 RIO.
Omit it to diagnose continued service through B alone. A null
`first_returning_round_trip_sent_after_power_ns` means no such round trip
was observed. A cached route can direct requests to A earlier, and Thread
can select A for replies independently. In `recovery`,
`returning_before_or_at_first_positive` lists those request and reply
sequence numbers separately using each frame's timestamp. These frames
still count toward the traffic and console checks.

In both the return report and each matrix trial,
`first_returning_request_after_positive` records the first request sent
to A strictly after its advertisement. It contains the sequence number,
nanoseconds since the advertisement, reply path and round-trip time.
A null entry means no such request. A null reply means no matching reply
was captured. In the synthetic 24-trial matrix, the first request via A
came 20 seconds after its advertisement and returned through B. The first
complete A round trip began ten seconds later. A separate injected loss
kept the initial missing reply visible even after a complete A round trip.
These tap observations cannot establish when A admitted the request.
Inspect `recovery.paths`, `missing`, `max_reply_gap_ns`, denials and IP errors.
The checker permits measured losses between baseline and recovery.
The time between captures has no tap coverage. The two console snapshots
cannot establish continuous reachability or exclude unlogged commands.

For a trial with staggered port and TXT updates, the optional
[discovery edit replay](docs/srp.md#service-edit-during-a-guarded-leader-cut)
checks both gateways against multicast publishers, then checks a UDP
echo against the survivor's service counters on the same cut timeline.
This replay requires the candidate digest and also requires a returning
round trip. It does not change how ordinary ICMP trials are scored.

### Replay four-board power loss and return

Use this offline check for a campaign with one wired host, one separate
Thread echo peer, one Ethernet VLAN and a fixed identity for each board.
Repeat the guarded cut and automatic return above in each of the twelve
departing and surviving board orders. Collect the 8-byte and 1,232-byte
payloads in separate trials. Only the two selected gateways participate
in each trial. Keep the same independently qualified build for each board.

Create a private directory for each trial named
`DEPARTING-SURVIVING-SIZE`, for example `mp10-p4-1232`. Keep these six
original files together in each directory.

| Cut and election | Automatic return |
| --- | --- |
| `tap.pcap` | `return.pcap` |
| `ping.log` | `return-ping.log` |
| `polls.jsonl` | `return.jsonl` |

In the parent directory, save a private `matrix.json` object with the
following fields. Use numeric IPv6 addresses, colon-separated MACs,
integer counts and Unix nanoseconds on the synchronized clock.

| Field | Contents |
| --- | --- |
| `host`, `peer`, `host_mac` | Wired address, Thread echo address and wired MAC |
| `zone` | Time zone of both ping logs, for example `America/Los_Angeles` |
| `gateways` | Object keyed by `s3`, `waveshare`, `mp10`, `p4`. Each entry has `mac` and unscoped link-local `router` |
| `trials` | Array of 24 objects, each with `departing`, `surviving`, `size`, `cut_count`, `count`, `cut_ns` and `return_ns`. Use `count` for the return train |

```sh
python3 tools/power_matrix.py "$POWER_DIRECTORY" --build-root "$BUILD_ROOT" \
  --report-sha256 "$EXPECTED_REPORT_SHA256"
```

The checker replays raw evidence, requires each leader's pre-cut profile
check and a round trip through that board after its first returning
advertisement. The full trial spans, including the gaps between taps,
must be disjoint. A successful replay can report `lossless=false`.
Review each direction's missing replies, longest reply gaps, route
coverage, denials, queue refusals and IP errors. Zero missing echoes
does not rule out those errors. Retain independent power, clock, tap
drop and peer identity evidence. The interval between captures remains
unobserved.

For a simulation with retained images, run
`python3 tests/power_matrix.py --fleet "$BUILD_ROOT" --report-sha256 "$EXPECTED_REPORT_SHA256"`.
The fixture deliberately loses 26 replies during each cut.

### Interpret the election counters

The surviving router logs `election_event at_ms=3070 event=promotion` when
it enters the hold and wakes the routing worker. A router or a new child ID
can qualify on the first worker pass. Previously attached children
alone qualify after 1.5 seconds from promotion, even if a router
briefly reappears during that interval. The `neighbor_seen` event records
that qualification even if the favored OMR is still missing and `grace_ended` means it left the grace
period without qualifying. A link or session reset can interrupt the
pair. These timestamps are milliseconds since router boot. Use their
difference for the observed wait and timestamp the console capture on
the probe host to correlate it with the gateway log. Confirm recovery
with replies, since a neighbor alone does not prove delivery.

Take `lab stats` on the surviving router before the fault, just after
the gateway changes and again after election. Compare the `election`
line within a single boot. `promotions` counts entries into the hold
window. `enqueued` counts accepted copies. `full` and `no_memory` count
requests refused before enqueueing. When the queue drains and traffic
settles, the increase in `enqueued` should equal the sum of increases in
`reinjected`, `expired` and `cancelled`. The counters are sampled separately.

Save each adjacent pair of complete, unprefixed `election` lines in a
private file in capture order. Compare each pair offline with
`python3 tools/election-delta.py private/fault-to-handoff.log`. Use a
second file for handoff through election. The tool rejects decreases
(including counter wrap) and requires exactly two readings. Verify
board identity and boot continuity separately, since increasing counts
alone cannot establish either. A successful comparison only means
the counters could be read. Check refusals, expirations, cancellations
and outstanding packets before drawing conclusions.

When a different Ethernet or Thread /64 is installed during a hold,
the next enqueue or release cancels any packets buffered for the old
prefix pair. The new requests can use all four slots. Returning to
the original pair does not revive the old batch. During a temporary
gap in Network Data, the same pair can still recover within the
original three-second deadline if no other pair was installed and
the session stayed valid. A route callback failure or Ethernet
disconnect invalidates the session separately. If an Ethernet
replacement is still tentative, transit stays closed during duplicate
address detection. A successful check preserves any remaining election
window. A duplicate cancels the hold before the ten-second retry.

The worker must observe a usable neighbor and both prefixes together.
If the neighbor disappears while Network Data returns, the 1.5-second
debounce can keep routes installed while the queue stays closed. The
TCP/IP callback cancels the hold at or after five seconds from promotion,
even if the worker sampled recovery just before that deadline. Each
packet still expires independently after three seconds in the queue.

`reinjected` counts packets returned to lwIP for fresh checks. A prefix
or link change can still prevent delivery. `max_wait_ms` is the largest
queue residence time among reinjected packets since boot. It excludes
radio delivery and address resolution. Match these readings against
the gateway log, query restart messages and end-to-end RTTs. A loss
before the surviving router sees a request cannot be attributed to
its election queue from the missing sequence alone.

### Isolate leader election from initial gateway loss

Start two routers on the same OMR and confirm the peer is a Thread router.
Check both publishers and record the selected Ethernet gateway. Reset the
selected leader and leave it idle. Record the first loss separately from
the later partition change. Track gateway, role, route readiness, echo
counters and peer replies through the election. Check whether the peer
reattaches as a child. Keep the same destination and source selection.
A stable gateway alone does not show continuous forwarding.

On an established partition, sample an empty neighbor table briefly and
then continuously. The first observation starts a 1.5 s timer. Sustained
absence must withdraw routing. An Ethernet flap must close transit and
run fresh address checks without restarting Thread qualification while
the partition stays healthy. For an automatic address conflict, check
`lab status` for a duplicate warning and a DAD retry after 10 s. Verify
that a borrowed address is never removed.

For an established router promoted directly to leader, verify that:

- Promotion wakes the worker immediately. With only children retained
  from promotion, wait 1.5 s before treating them as recovery evidence.
  A router or a new child ID may satisfy this check sooner. Test both
  orders of neighbor and OMR recovery. A missing OMR must close transit
  without discarding the pending batch before the election deadline.
  The three-second per-packet expiry still applies.

- Losing neighbors for less than five seconds during promotion does not
  restart the routing manager. A lone fresh leader must still stay silent.
- With no neighbors after the grace period, the manager withdraws. A
  second partition change, detach, link loss or changed identity must
  not extend the grace period.
  The host regression changes partition again 500 ms into a five-second
  hold. The worker cancels the batch and qualifies the restored neighbor
  for three seconds. Neither the new qualification nor the original
  deadline releases held packets or triggers a stale retry.
  A separate forwarding test disconnects and reinstalls the same
  prefixes during the first queued output. The next queued request is
  cancelled and fresh traffic crosses the new session.
- During the first five seconds, restart pending OpenThread address
  queries only after a neighbor returns. Allow at most two attempts,
  spaced by at least 750 ms. Verify the entire pending set belongs to
  the current OMR. Preserve cached and snooped mappings.
  Return a neighbor 4.1 seconds after promotion and verify the worker
  wakes for the second attempt before the five-second deadline.
- Check that at most four Ethernet echo requests wait for a neighbor.
  Confirm that the next packet is dropped when full. Changed forwarding
  sessions, loss of eligibility and expiry must discard queued traffic.
  Check for one hop decrement per delivered request and no duplicates.
- Inspect the actual round-trip times during election. A reply delayed
  by a probe interval or more is a service interruption even if all
  sequences eventually arrive. Use the timestamped macOS ping6 output
  to distinguish reordering, delayed replies and missing packets.
- Record every missed sequence. Repeat in both directions and with real
  power removal before declaring the election interruption eliminated.

## Check both router identities

Keep the clean qualification directory and the matching build directories
on the same host. Before each fault, save one raw `lab status` followed
by one `lab boot` from each attached router in separate private files.
Use plain output without timestamps or prompt prefixes. For the default
S3 and Waveshare images, run

```bash
python3 tools/pair_preflight.py "$QUALIFICATION_DIR" --profile factory \
  --s3 private/s3-before.txt --waveshare private/waveshare-before.txt
```

Select the same profile for both boards. The tool also accepts `--c3`
as either UART board. It checks the fourteen log hashes against the
trusted report and verifies each local sdkconfig and application image
against its recorded hash. It checks the embedded ELF digest and the
captured ELF digest, target and UART wiring against that board's build.
The S3 boards share UART settings, so the ELF identity matters.
Current router and leader status includes `thread_router rloc16=HHHH partition=N`
from the same locked snapshot as the role. Preflight rejects different
partitions, duplicate or invalid router locators and mixed legacy/current
records. Both captures must include the identity when their verified
images contain the router status field. Only two verified older images
can omit it. Such replays report `router_identity_checked=false`.
Keep the raw locator mapping private. The checker looks for the builds
beside the standard `build-qualification-*` directory. Specify
`--build-root PATH` if they are stored elsewhere.
A channel mismatch, two leaders, a missing radio version or an ambiguous
capture stops the check. The JSON includes a hash of the reported radio
version. Retain the actual version in the private capture.

The boot preference describes the next boot. Record the current startup
mode separately. A matching channel cannot establish a shared partition,
common dataset or reachability. Check those before the fault and retain
independent probes. The tool reads local files only and cannot establish
capture freshness or radio responsiveness.

## Review a planned withdrawal with continuous probes

Run `python3 tools/planned_handoff.py private/trial.log` with a sibling
`trial.ping` from macOS `ping6 --apple-time`. Record one poll per probe
as `seconds gateway requests replies denied` using cumulative survivor
counters. Insert `seconds steer departing` when lowering preferences
and `seconds withdraw departing` when stopping the old gateway. Omit
the steering event for immediate withdrawal. Use the same monotonic
clock and gateway labels as the reset replay, without a reset marker.

The two staged MP10/P4 trials each ended the pre-withdrawal window
with ten consecutive intervals of one survivor request and one reply,
without a new denial. Both immediate controls switched after withdrawal
and missed sequence 12. Poll timestamps are completion times. The
gateway observation and counters are not simultaneous. This replay
cannot prove which peer route a particular packet took.

For staged trials, `counter_streak` identifies the first four
consecutive survivor polls with one new request, one new reply and
no new denial in each intervening interval. It records the fourth
poll's zero-based index and the time from steering and to withdrawal.
A break counts once when an established streak ends. A trial without
a qualifying streak has null timing fields. Intervals spanning the
gateway switch or withdrawal do not count.

On 24 December a replay of the 12 earlier physical staged trials
found six first completions at poll 14 and six at poll 15. They
occurred 5.994–7.005 s after steering (median 6.486 s) and
8.885–9.941 s before withdrawal (median 9.433 s). No streak broke
before withdrawal. These were single-peer trials. Extra probes can
break the pattern in a dual-peer run. Poll completion times cannot
justify shortening the live guard window.

### Check all four boards in both directions

Use the directed sequence MP10 → P4 → Waveshare → S3 → MP10 →
Waveshare → P4 → S3 → Waveshare → MP10 → S3 → P4 → MP10.
Each survivor becomes the departing gateway of the next trial. This
covers all twelve directions once. Keep all four on Thread throughout.
Use the first board outside the current pair in the order S3, Waveshare,
MP10, P4 as the independent echo peer. Resolve its current preferred
OMR address again after each rotation. Leave Ethernet forwarding off
on both boards outside the pair.

Confirm all four roles, distinct locators, the common partition, both
ready routes and exactly two medium-preference external publishers.
Check the host's scoped gateway. If needed, raise the initial gateway's
RIO preference temporarily and clear that override after the trial.
Start with three full-size probes and require all three replies.
For the immediate control send 24 probes at 1 Hz and request `lab stop`
at the eight-second poll after checking the survivor. Preserve the
actual event time and record post-withdrawal gateway and counters.
Restore the initial routing pair after the rotation and verify fresh
end-to-end traffic.

For the staged comparison send 36 probes at 1 Hz. At the eight-second
poll lower both the departing gateway's Thread route preference and
its Ethernet RIO preference. At 22 seconds recheck all identities,
both ready routes, the independent peer's address and the two external
publishers (low and medium). Require the last four gateway polls to
select the survivor and three consecutive deltas of one request, one
reply and zero denials. Require timely replies for probes 18 through
21. Stop the departing gateway only if these checks finish before
25 seconds while traffic continues. Otherwise abort the trial. Clear
both overrides even on failure. Each poll samples several values in
sequence. These guards do not establish a direct peer route lookup.

The collector checks that each primary ping log read preserves all
bytes seen in earlier reads, including when the process exits. At each
live decision it compares the span from the first inferred send to the
latest event against monotonic time since launch, allowing 5 ms for
clock skew. A rewritten stream or an event beyond that bound aborts
the trial. A mismatch found only after withdrawal invalidates the run
and triggers restoration.

Replay each mode separately in one report with
`python3 tools/handoff_matrix.py private/trials/*.log`. Include only
paired trial logs and sibling ping files. The report counts repeated
trials, lists unobserved directions and separates late replies from loss.
Read `switch_timing` separately for lossless trials and trials with
loss. Times start at steering or, in immediate mode, the withdrawal
marker. For serial polling, the lower bound is the record preceding
the last old-gateway poll (or launch). Each poll reads the route before
reading counters, so the old poll can finish after the route changes.
The upper bound is completion of the first survivor poll. Keep negative
lower bounds. The one-second comparison uses one probe period and cannot
identify the gateway used by a specific probe.

#### Historical timeout replay

At 1 Hz, a timeout warning is provisional. If a reply follows, its RTT
must include at least one second plus the elapsed time from warning
to reply, including across midnight. Replay rejects duplicate warnings,
warnings for an already answered sequence and contradictory timestamps.
`warned_missing` and `warned_late` list the affected sequences in each
trial and count them in the matrix. These are subsets of losses and
late replies. Do not add them to those totals.

On 24 December, offline replay of 28 saved physical lab trials covered
all twelve directed gateway pairs in each mode. The table includes
repeats and different train lengths. Gaps measure time between replies
on the host, including the probe interval.

| Withdrawal | Timely trials | Replies | Warnings still missing | Warnings later answered | Longest gap |
| --- | ---: | ---: | ---: | ---: | ---: |
| Immediate | 5/14 | 355/364 | 9 | 0 | 2.071970 s |
| Staged | 14/14 | 532/532 | 0 | 0 | 1.025697 s |

All nine missing probes had warnings. Seven were sequence 9 and two
were sequence 12. No observed RTT reached a second. The host logs
do not establish the return gateway or qualify a new firmware image.

#### Survivor counter replay

On 25 December a second replay counted survivor traffic only after
both withdrawal and the host gateway change. In each saved trial
`survivor_windows.after_switch_and_withdrawal` starts at the later
of the first poll after withdrawal and the first poll showing the
survivor as gateway. It excludes the interval crossing that boundary.
With no subsequent poll the result is null. A paired interval has
exactly one additional request, one additional reply and no denials.
The matrix report sums these windows under `after_switch_and_withdrawal`
for each mode, directed pair and mapped peer. Check `observed_trials`
and `missing_trials` before comparing counts. With no observed windows
the report leaves all five counts null.

| Same 28 physical trials | Intervals | Paired | Requests | Replies | Denied |
| --- | ---: | ---: | ---: | ---: | ---: |
| Immediate | 212 | 205 | 209 | 209 | 0 |
| Staged | 202 | 157 | 160 | 160 | 0 |

In the eight trials with P4 surviving, 115 of 128 intervals were
paired. P4 counted 115 requests, 115 replies and zero denials in
those windows. Across the entire probe trains the host received
108/110 immediate and 158/158 staged replies in this subset.
Counter increments establish historical activity on the survivor.
They cannot associate a specific request with a reply or prove
that both packets took the same path.

Rotation replay checks the first eight polls against the live counter
limits. At least seven of sequences 0 through 7 must have inferred
arrival times by the first marker, allowing 5 ms of clock skew. Using
the first inferred send as time zero ignores process startup delay.
Passing this check cannot establish what the collector had already read.

Check each survivor's counters with `tools/planned_handoff.py` since
a host gateway change alone does not establish a working return path.

For a rotation with stable addresses, save the three full-size
`ping6 --apple-time -n` probes in a sibling `.large` file. Use the
same time and numeric output options for the smaller probes. Run
`python3 tools/handoff_matrix.py --preflight private/trials/*.log`.
Each preflight must return three distinct replies. Reconstruct send
times from the reply timestamps and RTTs. Relative to sequence zero,
the next two sends must fall within 500 ms of one and two seconds
respectively. A fresh final reply alone cannot validate the train.
Both logs must agree on their IPv6 endpoints, reply sizes and summary
statistics.
The wired host and Thread peer must use distinct /64 prefixes, each
with a nonzero interface identifier and a ULA or global unicast address.
A same-subnet exchange cannot demonstrate forwarding between links.
The first small reply must arrive within five seconds of the last
large reply. The checker subtracts each RTT from its arrival time to
detect overlapping sends. A timeout without a reply supplies only an
upper bound on the send time. These time-of-day logs allow midnight
rollover and cannot establish the date.

This mode expects one wired source and one distinct, stable address
per independent peer selected by the rotation rule. Keep separate
sessions apart, especially after renumbering. Verify address ownership
from the original board logs. Check `missing` in each mode for omitted
directions. The report summarizes the supplied evidence even if some
trials are missing or lost packets. The `preflight_1232` figures
describe traffic before withdrawal. The `loss_by_first_new_poll`
table groups smaller probes by the zero-based index of the first poll
showing the survivor, excluding event markers. Its sequence numbers
are also zero-based. Neither index gives a packet's gateway.

### Repeat each direction with the other echo peer

Use `python3 tools/handoff_rotation.py plan` to print the gateway order
and the two eligible echo peers for each row. Run the full sequence
with the first column of peers, restore the initial pair and repeat
with the alternate column. Do this for both immediate and staged
withdrawal. The two passes give 24 distinct triples per mode. Each
board serves as the echo peer six times per mode. Use separate stems
for each pass. Select the peer explicitly in the runner. A runner
that always selects the first eligible board cannot run the alternate
pass. Keep the same preflight and withdrawal guards in both passes.

The exclusive console owner can run one pass with
[`handoff_trial.py`](tools/handoff_trial.py). It has no serial port defaults.
Import it with `tools` on the Python path. Never start a rotation during
an endurance run or while another process owns a console.
Check that no admission, peer or drop trace is outstanding on any
console before the rotation. These commands have no ownership token. The
collector can issue an end command to clean up a lost arm reply.

For a Backbone TMF candidate, first run `tools/qualify_fleet.py --check`
in its clean checkout. Set `candidate_root` to that checkout. Take
`expected_report_sha256` from the independently retained qualification
record for the intended release. For example, the [December 23 report](ROADMAP.md#discovery-and-matter-qualification-on-december-23)
identifies candidate `1c03f05`. Computing the expected digest from the
directory being tested would also accept a different checkout. The
collector matches the report, each local ELF and each running image
before changing preferences. It repeats the check on each pass and
rechecks the report and artifacts after restoration. The default factory
mode omits both `btmf` and `report_sha256` and cannot qualify a candidate.

```python
from handoff_trial import MacHost, run

report = run(new_private_directory, "staged", alternate=True,
             exchange=exchange, preflight=verify_lab,
             host=MacHost(interface, next_hops), builds=candidate_root,
             btmf=True, report_sha256=expected_report_sha256)
```

For an uninterrupted sequence of all 48 trials, call
`handoff_trial.run_all` with the same arguments except `mode` and
`alternate`. Keep the reservation throughout. The driver runs the two
immediate passes and then the two staged passes. It repeats owner
preflight and checks all four identities before each pass. Each uses
its own directory, restores the initial pair and retains its individual
capture files. A failure stops the sequence. On completion,
`matrix.json` summarizes both modes, including any late or missing
replies. Coverage of all combinations alone does not imply lossless
failover. For offline rehearsal use
`python3 tests/handoff_trial.py --fleet "$BUILD_ROOT"` with the four
Backbone TMF build directories and their qualification report. The
test uses the local report digest for simulation only. It generates the
console, clock, route and ping observations locally.

#### Radio health across a handoff campaign

The console owner must support `lab health` for every board. In each
pass, the collector samples all four boards before changing preferences
and again after restoring MP10 and P4 and checking both wired targets.
Health reads sit between the status polls used to verify each peer.
They stay outside the timed ping loops. A failed trial still runs the
existing restoration sequence, skipping the additional closing health
reads so they cannot hide the original failure.

The private `before` and `after` directories hold one `.health` file
per board alongside the peer transcripts. Each includes the host
monotonic read window in nanoseconds, the verified firmware digest
and the six system and OpenThread lines. Keep the files together.
The `transit sw radio swmp` runner entry requires these captures on
replay. Older single-pass reports have null `radio_health` when no
health records were collected.

For current images the private excerpts retain the host boot ID after
each router identity. The collector checks it at every status read.
Campaign replay checks it around each health sample and across passes,
including a restart that leaves the same addresses and firmware in
place. The public `radio_health` entry reports `boot_id_checked` for
each board without publishing the ID.

The collector checks the opening echo history fields against each
retained ELF before changing preferences. Campaign replay repeats
that comparison across all eight health reads per board. Check
`echo_history_samples` for eight on images with both sequence fields
and zero on older images. Empty rings count as observations. A
decreasing counter or a change in the retained portion of a ring
invalidates continuity. Arrivals that overwrite a full ring leave
no overlap to compare. The handoff traffic uses 8 and 1,232 payload
bytes, so these local 32-byte counters cannot measure handoff loss.
For a standalone `handoff_rotation.py review`, pass
`--build-root "$BUILD_ROOT" --btmf` to bind the health records to
the local Backbone TMF images. Omit `--btmf` for factory images.
Without a build root the standalone report sets `echo_image_checked`
to false. Use campaign replay for qualification report verification.

For each board, `radio_health.mac_errors` gives the change in
`mac_unknown` and `mac_sec` across the whole campaign, including idle
gaps. Use `pass_mac_errors` for the four before-to-after intervals
in campaign order and `gap_mac_errors` for the three intervals between
passes. A missing reading or a counter decrease leaves the affected
intervals and the overall total null. A measured zero remains zero.
These counters include background traffic and cannot identify which
probe, if any, encountered a radio error.

Replay the four passes independently of the saved matrix with the
same local firmware artifacts. For the candidate use the same independently
recorded digest as the collector. Require the resulting `candidate` entry
to match the selected commit, report digest and four application digests.
Omitting the digest permits historical analysis without this attribution.
Omit both options when replaying factory trials.

```sh
python3 tools/handoff_rotation.py campaign private/campaign --build-root "$BUILD_ROOT" \
    --btmf --report-sha256 "$EXPECTED_REPORT_SHA256"
```

The replay checks the pair of board states surrounding each pass and
the gaps between passes. Each board contributes eight samples and seven
intervals. Uptime must advance consistently with the read windows,
allowing for whole-second truncation. The common window must cover the
observed ping span. A reset, topology change, Spinel fault or P4 USB
reopen invalidates continuity. A fault detected at the next opening
sample stops the campaign before another withdrawal. Check
`rcp_intervals_observed` on each host and `usb_intervals_observed` on
P4. Zero coverage on older firmware leaves those faults unobserved.
IP error increases during a deliberate withdrawal appear separately
in `ip_errors`. Use the ping records to assess actual loss. These
samples cannot locate a fault within a particular handoff.

Supply the four unscoped link-local gateway addresses in `next_hops`
keyed by `s`, `w`, `m`, `p`. The owner must hold all four consoles and
verify board identities against the installed builds, the shared active
dataset and automatic route and RIO preferences before `verify_lab()`
returns `True`. Keep that lock through recovery. The bounded
`exchange(label, command)` must return complete echo-free text without
a prompt, preserve OT's final `Done` and raise on transport errors.
Capture board replies privately. Twelve console reads and both host
route lookups must fit the staged decision window. A late decision aborts.
The collector checks that the primary ping is still running and the
window is still open after flushing the withdrawal marker, immediately
before dispatch. A marker in a partial log records intent. Check the
command times, console acknowledgement and wire evidence to establish
whether withdrawal occurred. Synthetic tests delayed the flush until
second 9 in immediate mode or second 25 in staged mode, or ended the
ping during the write. All four cases cancelled the stop.

#### Probe both independent peers before staged withdrawal

The primary 36-probe stream continues throughout the staged trial.
Require the survivor at primary poll 13, then check the host route to
the other independent peer. Start a second `ping6` at second 14, within
half a second of its slot. Save four 8-byte echoes at 1 Hz in
`session-xy.other`. This process must exit successfully by poll 18.
Its wired source must match the primary stream, its target must match
the remaining board and each reply must arrive in under one second
and before the inferred send of primary sequence 18.

Between polls 13 and 18 require exactly nine additional requests and
nine replies on the survivor. This includes five primary intervals
and four secondary probes. A poll straddling a packet can cause a
conservative abort. The original primary guard at polls 18–21 still
requires one additional request and reply per interval. At second 22
verify all four route views and both host routes. Read back both
`ot br routeprf` and `ot br rioprf` on each active gateway. Require
low on the departing gateway and medium on the survivor. The four
extra reads share the existing deadline at second 25. Check the
primary train from sequence 18 through at least 21 and through the
latest observed sequence if later. A new timeout, gap or RTT of one
second or more during readback cancels withdrawal. No extra wait is
required for a probe still in flight. Stale low
Network Data alone can outlive a cleared override. A failed check
cancels the withdrawal. Immediate
trials keep their original single stream.

Check the secondary stream's own one-second cadence within 500 ms
of each expected offset from its first send. At poll 18 the collector
requires process exit and saves the completed bytes. Both the elapsed
time from launch and the offset from the first primary send must allow
the final secondary reply, with 5 ms of clock tolerance. The bytes must
still match before withdrawal and after primary collection.

The full campaign reports 96 `secondary_replies` separately from the
1,440 primary probes. Survivor counters include both streams and cannot
identify which peer used which path. Current staged rotations with
radio health evidence require the secondary files and peer map on
replay. Use the historical matrix for older single-stream observations.

#### Verify both peers after staged withdrawal

Before starting another trial, require the last two primary replies
to arrive in under one second each. After the primary stream ends,
send three 1,232-byte echo payloads at 1 Hz to the second peer.
Start within ten seconds of the last primary packet. Require three
replies under one second each. The second peer's wired source and
Thread address must match its earlier probes.

The collector checks all four identities and verifies that only the
survivor is forwarding on the expected prefixes around the new train.
Check the host gateway before and after. Use fresh survivor counters
because a primary reply can arrive after the final timed poll.
Require exactly three more requests and replies with no new denials.
Retain `session-xy.after` and `session-xy.after.json` privately. The
JSON array contains the peer label, initial gateway, initial counters,
final gateway and final counters. Each counter array lists requests,
replies and denials. A failed check ends the rotation and invokes the
usual restoration procedure. Preserve incomplete trials for diagnosis.

The campaign and tap reports count 72 `post_stop_replies` across the
24 staged trials. Both the host and tap must independently show
round trips under one second. In a synthetic replay with a 999 ms
host reading, a 999,999,999 ns tap measurement passed. Measurements
of 1,000,000,000 ns and 1,001,000,000 ns failed despite being within
the host comparison tolerance. This samples recovery at the end of each primary
stream. It cannot determine whether the secondary peer experienced a
shorter outage around withdrawal.

Before steering or stopping the departing gateway, the collector checks
all eight initial poll slots and a fresh survivor status. It rejects
counter resets, implausible growth and new denials. Both the initial
and staged decisions match the running ping stream to the large probes
using the same source, peer and five-second timing checks as replay.
The first restored wired source remains mandatory across all four
passes of `run_all`.

Each Mac lookup must return the peer's /64 or its exact cached host
route, with `UP` and `GATEWAY`, a known link-local hop scoped to the
configured Ethernet interface and no `REJECT` or `BLACKHOLE`. A default
route via the expected router is insufficient. A cached host entry
alone cannot prove the prefix route still exists.

The collector expects MP10 on automatic OMR, P4 on the shared custom
low-preference /64 and each spare on either setting. It programs the
shared /64 on each idle spare before arming routing and reads it back
again after startup. Each of the four Network Data views must show
both gateways advertising that /64 with low preference and the
expected external routes. The runner records local
withdrawal receipts in `withdrawals.txt`, rechecks the initial pair and
OMR policies, and requires three fresh 1,280-byte replies from S3 in
`restored.large` and three from Waveshare in `restored-w.large`. Use
one wired source on the installed Ethernet /64 throughout the pass.
A failed return leaves any needed spare forwarding.
A recovery that finds active spares first verifies MP10 and P4
publication. The collector temporarily lowers both the Thread route
and Ethernet RIO preferences of every active spare. All four Network
Data views must show the returning pair at medium preference and the
spares at low preference. This matters when both spares are active
because a target can prefer its own external route.

Before each spare stops, the collector sends three full-size probes
to the other S3 board. Each reply must arrive in under one second.
The returning pair must account for all three requests and replies
with no new denials, no spare counter movement and a stable host
gateway. Immediately before stopping the spare, the collector rechecks
that gateway and separately looks up the spare's own Thread address.
Both destinations must use MP10 or P4. They may use different gateways.
This proves availability of the pair. In the synthetic asymmetric
recovery test MP10 carried all three requests and P4 all three replies
in both windows. Both spares could retire. Use the independent taps
to determine whether a particular gateway carried both directions.
A cached host route via a spare can persist for just one destination.
The collector allows less than six seconds from launching
the overlap probes through both final route lookups. This budgets three
one-second slots and three seconds for the decision. A late check leaves
the spare active. Verify console timing on the bench before depending
on automated retirement. The private files `overlap-s.large` and `overlap-s.json`
record the probe and counter window before retiring S3. The `overlap-w`
files serve the same purpose for Waveshare. Inspect partial captures
on failure. The runner attempts to clear temporary preferences even
on failure and retries a failed clear once. An unresolved override
prevents another recovery withdrawal. A successful recovery after an
interrupted trial still leaves the pass incomplete.

A missing preference-clear acknowledgement prevents a successful
restoration marker. Inspect partial sessions before retrying with a
fresh directory. The runner checks the installed ELF digests against
factory builds under the repository root. Set `builds` to a different
build root or `btmf=True` for the multicast profile. It writes private
console excerpts in `before/` and `after/` and emits `peers.json` only
after the build and address checks agree across both snapshots. Replay `runner.txt` with the
`session` stem. Synthetic tests cover all 48 trials across the four
passes, plus interrupted withdrawal and failed recovery. Physical
qualification of this collector is still pending.

Record the runner output in order. For each trial save one line such
as `m->p peer s arming` followed by the outcome in this format.

```text
mp final p ['24 packets transmitted, 23 packets received, 4.2% packet loss']
```

Before making changes and again after both restoration trains, the
collector reads `ot br routeprf` and `ot br rioprf` on MP10 and P4.
Both getters must return medium on both gateways. A medium readback
cannot distinguish automatic policy from a manual medium override.
Keep the separate check for known automatic settings. During rollback,
repeat the RIO readback with the local Thread route checks. Before
retiring a spare, verify both preferences on every active gateway.
Only the spares may report low. These console reads count against the
existing decision deadline when they follow an overlap probe.

The retained `f4210d7` fleet passed 48 simulated handoffs and four
restorations. Injected high opening preferences stopped collection
before any change. Injected low preferences after both successful
probe trains prevented `restored True` even when published routes
still showed medium. These checks run in the collector. A historical
transcript alone cannot recover the original getter values.

The current collector adds `transit sw` before the final topology.
Replay then requires a peer map and both restoration captures. Each
private `restored.jsonl` row contains the peer label, Ethernet /64,
initial gateway, initial counters, final gateway and final counters.
Counter arrays list MP10 then P4, each with requests, replies and
denials. Keep other transit quiet through both trains. For each peer,
the host must select the same gateway at both observations and that
gateway must count all three requests. Replies can return via either
gateway. Require three in total, zero new denials and no counter
changes between trains. Counters measure admission. Only a tap can
establish the path taken by each packet.

Use this command in a current immediate first-peer session directory.
The explicit flag requires the evidence even if the marker is absent.
Historical reviews without either return an empty `restored_transit`.

```sh
python3 /path/to/tools/handoff_rotation.py review immediate runner.txt session --peer-map peers.json --transit
```

After the last trial, record the observed topology as a list of four
tuples containing label, Thread role and routing enabled flag. The
last line is `restored True` only if the runner verified the return
to MP10 and P4. With radio health evidence, the four recorded roles
must agree with the closing samples, including the leader identity.
Keep the separate post-restore ping and board captures.
The transcript alone does not establish successful restoration.

For example, use the following commands for the original peer order.
The last argument is the stem of the files before `-mp.log`,
`-mp.large`, `-mp.ping` and the corresponding suffixes for other pairs.

```sh
python3 tools/handoff_rotation.py review immediate private/trials/run1.txt private/trials/r1
python3 tools/handoff_rotation.py review staged private/trials/staged1.txt private/trials/t1
```

For new trials add `--peer-map private/peers.json` and, for the second
pass, `--alternate`. The [peer snapshots](docs/handoff-peers.md) bind
the targets to observations from all four consoles. Keep this file
private. To list gaps across both passes, use
`python3 tools/handoff_matrix.py --preflight --peer-map private/peers.json private/trials/*.log`
with captures from one stable address session. Inspect
`peer_coverage.missing` separately for each mode. A key such as
`m->p@w` means MP10 departed, P4 survived and Waveshare was the peer.
Without a map the rotation review checks the historical first-peer
rule and reports `runner_labels`. Those labels cannot establish address
ownership independently.

Review checks the sequence, marker positions, poll schedule, preflight
and small echo summaries, and survivor counters. It allows delayed polls
at the eight-second event and a backlog during the staged guard. The
small sends with replies must fall within half a second of their
nominal offset from probe zero. The runner starts its clock before
launching ping. A relative arrival time can therefore rule out a late
guard reply but cannot establish exact alignment. The capture order
check assumes one rotation shorter than a day. A successful replay
can include lost replies. Review the counts, missing sequences and
counter windows before drawing conclusions about delivery.

### Identify the gateway for each probe

On the next rotation, use an independent Ethernet tap on the Mac link.
Capture both directions after checksum offload. Save a full classic
Ethernet pcap without FCS, starting before sequence zero and continuing
through the reply window after the last probe. Check capture drops and
clock synchronization separately. Isolate one numeric ping6 stream per
capture. Keep the three-probe preflight separate. Use the actual gateway
Ethernet MACs, not Thread identifiers. Keep arguments and captures private.

```sh
python3 tools/handoff_wire.py private/rotation.pcap "$HOST_IP" "$PEER_IP" \
  --macs "$HOST_MAC" "$DEPARTING_MAC" "$SURVIVOR_MAC" --count 24 \
  --ping private/rotation.ping --zone America/Los_Angeles
```

Use 36 requests for staged withdrawal. The default payload is 8 bytes.
Use `--size 1232` for a separate full-size trial. Requests must start
at zero and arrive 0.9–1.1 seconds apart. The replay checks checksums,
identifier, sequence continuity, matching payload and a single VLAN stack.
With `--ping`, each reply's IPv6 hop limit must also match the host log,
including in diagnostic replay with missing requests.
Add `--withdraw-ns` only for an independently synchronized Unix nanosecond
marker on the tap clock. This marks requests sent before withdrawal and
replies that crossed it. An event tied with a packet is ambiguous.

For each sequence, inspect the request destination and reply source.
`old->new` is a request to the departing gateway answered through the
survivor. A missing reply is grouped by the request gateway. Inspect
sequence 9 and adjacent requests in immediate trials. `sustained` means
requests switched once from old to new and the last two requests and
their replies used the new gateway. Earlier loss or late replies can
coexist with that result. Exit zero means the capture could be analyzed.

With `--ping`, the numeric macOS `--apple-time` log must have at least
one reply and agree on endpoints, probe count and every missing sequence.
The comparison allows up to 100 ms difference in each arrival time and
20 ms in each RTT. The same clock alignment applies across midnight.
An interim timeout more than 120 ms before its observed request fails
replay. A request missing from the tap has no measured send time.
The host time zone defaults to UTC. Verify dates separately because the
host log contains only time of day. Without this log, a missing reply
means only that the tap did not see it. A request to the survivor without
a reply still needs Thread evidence to locate the failure.

### Replay synchronized captures for all 48 handoffs

For a full campaign, collect **one combined pcap per trial**. Use the
Mac link and Ethernet format above. Start early enough to see a live
positive /64 RIO from the departing router and all three 1,232-byte
preflight probes. Include the 24 or 36 small requests, the reply
window and the departing router's zero-lifetime RIO. For staged trials
include the four small exchanges with the other peer and its three
full-size exchanges after the primary stream ends on the same VLAN.
Replay requires the survivor MAC in both directions for those probes.
End before
re-enabling that router. Exclude other ping streams between those
endpoints. Verify tap clock synchronization with the controller and
check capture drops independently.

Under a private tap directory mirror the campaign's `immediate-first`,
`immediate-alternate`, `staged-first` and `staged-alternate` directories.
Match each `session-xy.log` with `session-xy.pcap`, where x departs
and y survives. Also save one `restored.pcap` per directory. Use the
independent tap to capture both post-pass trains after MP10 and P4
resume forwarding. Include the three 1,232-byte requests to the
reference S3 followed by three to Waveshare and all six replies on
the same VLAN. Exclude unrelated echoes to either peer. Finish before
the next pass. The runner does not start the tap.

Compare `restored_transit` with the console replay. All three requests
per peer must use the recorded gateway. Replies may return through
either gateway if the counts match both routers. For older captures
missing these four files, use the console replay alone and leave
independent restoration verification open.

Save `inventory.json` at the tap root with the wired
host MAC and the actual Ethernet MAC and link-local address for each
router. The example uses synthetic addresses.

```json
{
  "host": "02:00:00:00:00:01",
  "routers": {
    "s": {"mac": "02:00:00:00:00:0a", "link_local": "fe80::a"},
    "w": {"mac": "02:00:00:00:00:0b", "link_local": "fe80::b"},
    "m": {"mac": "02:00:00:00:00:0c", "link_local": "fe80::c"},
    "p": {"mac": "02:00:00:00:00:0d", "link_local": "fe80::d"}
  }
}
```

```sh
python3 tools/handoff_taps.py private/campaign private/taps \
  --build-root "$BUILD_ROOT" --zone America/Los_Angeles
```

Use the controller's time zone. For a selected Backbone TMF candidate,
add `--btmf --report-sha256 "$EXPECTED_REPORT_SHA256"` with the same
independently retained digest as the console replay. Check the returned
`candidate` against that selection. The digest binds the console records
to the four local images. The tap still depends on the independent port
inventory and synchronized clocks. Legacy unpinned replay omits `candidate`.

To exercise both checks offline with synthetic captures and retained
Backbone TMF images, run the following command.

```sh
python3 tests/handoff_taps.py --fleet "$BUILD_ROOT" --report-sha256 "$EXPECTED_REPORT_SHA256"
```
Each pass needs twelve ordered local acknowledgements in `withdrawals.txt`.
The runner saves Unix nanoseconds in `session-xy.stop` at small ping
launch, just before issuing the stop command and after handling the
acknowledgement (`launch_ns`, `command_ns`, `ack_ns`). Preserve these
private files. Replay checks monotonic log timing, the absolute launch
date, packet order and elapsed board uptime. Older campaigns without
timestamps remain unsuitable for synchronized replay.

Use `withdrawal_counts` for totals by mode. Missing replies are grouped
by request path and send time relative to the zero-lifetime advertisement.
`old_replies_after` counts replies leaving through the departing router
after that advertisement. A reply crossing the advertisement can also
appear in that count. Do not add the two counts together.

Inspect `command_to_ra_ns` and signed `ra_minus_ack_ns` for each event.
A negative offset means the tap saw withdrawal before the controller
finished processing the acknowledgement. A zero-lifetime advertisement
alone cannot establish when macOS removed the route. For staged trials,
`guard_on_survivor` requires sequences 18–21 to complete through the
survivor in both directions before the stop command. `final_on_survivor`
requires the last two requests to follow the observed withdrawal and
use the survivor in both directions. For staged events both flags also
require each host and tap RTT below one second, independent of the clock
comparison tolerance. Check loss counts separately even when the
command succeeds.

#### Timely replies after the stop acknowledgement

For each primary train, `survivor_window` includes sends strictly after
both the observed zero-lifetime advertisement and the stop acknowledgement
plus the existing 100 ms clock margin. A late reply to an earlier send
cannot start recovery. Both Ethernet directions must use the survivor
and both host and tap RTTs must be under one second, including in immediate mode.
`exceptions` lists every sequence in the window that fails this test.
`first_timely_seq` can precede a later interruption. `final_streak` counts
consecutive qualifying probes at the end of the train. For a nonempty
streak, `final_start_seq` identifies its first request and
`final_first_reply_after_ra_ns` times that request's reply from the
withdrawal advertisement.

`uninterrupted_after_stop` counts trains with at least two eligible
sends and no exceptions. In a synthetic replay with four retained
builds, all 48 handoffs finished on the survivor. Only the 24 staged
trials were uninterrupted after stop. Each immediate trial still used
the departing path for sequence 9, then delivered sequences 10–23 on
the survivor. This distinguishes a successful ending from continuous
delivery. The window does not cover the later restoration trains.

The final S3 and Waveshare restoration trains must each deliver three
full-size replies under one second on both host and tap. A synthetic
999 ms host record paired with 999,999,999 ns on the tap passed. The
same host record paired with 1,000,000,000 ns failed. This deadline
also applies to the collector before it records successful restoration.

#### Two-peer host baseline before a handoff

On 25 December the four USB identities matched the inventory. Without
opening a console, the Mac used the same two S3 destinations as the
completed baseline soak. Route lookups before and after each group
selected MP10 on `en0`. The Mac received 48 of 48 replies in the complete
run. A preliminary three-probe stream was excluded because the collection
wrapper had requested full-size preflight validation for an 8-byte payload.
No gateway was stopped and no route settings changed.

| ICMP payload | Sequential median / max (ms) | Concurrent median / max (ms) | Median matched increase (ms) |
| --- | ---: | ---: | ---: |
| 8 bytes | 41.652 / 43.293 | 46.777 / 57.662 | 5.109 |
| 1232 bytes | 475.101 / 493.505 | 632.359 / 747.795 | 150.184 |

Match concurrent RTT minus sequential RTT by peer, sequence, payload
and run half. Nine of 12 differences were positive at each size. The
shortest inferred overlap was 36.968 ms for small probes and 469.120 ms
for full-size probes. The apparent later send had the higher RTT in all
12 concurrent pairs, but the inferred send times differed by only
0.005–6.114 ms. Timestamp uncertainty could reverse the ordering.
These observations cannot locate the delay or identify either
forwarding path. Keep the per-packet deadlines and measure both
launch orders during the next staged handoff.

A second 48-probe run inserted a 16 ms delay between launching the
small trains and 50 ms between the full-size trains. Both S3 boards
again answered every request. All route checks still selected MP10.
The estimated send gaps were 22.731–26.995 ms and 67.051–68.072 ms
respectively, with no inferred order reversals. The later full-size
request took longer in six of six pairs (median difference 179.289 ms).
The later small request took longer in five of six (2.225 ms). Against
the sequential controls from this run, the median matched differences
were +120.533 ms for full-size packets and +0.601 ms for small packets.
The longest reply took 681.945 ms. These two short runs do not establish
an optimal interval or reproduce either earlier endurance loss.

For replay, keep private `STEP-s3.txt` and `STEP-waveshare.txt` files for
each step. Use `ping6 --apple-time -n -B en0 -s SIZE -c 3` with the
verified lab peer. Check the expected active gateway and OMR before
and after each group. Stop on a route mismatch. Run steps 0–3 in order
with S3 first, then repeat in reverse as steps 4–7 with Waveshare first.

| Steps | Size | Launch |
| --- | ---: | --- |
| 0, 7 | 8 | Sequential |
| 1, 6 | 1232 | Sequential |
| 2, 5 | 1232 | Together |
| 3, 4 | 8 | Together |

Run `python3 tools/paired_echo.py "$RUN"` on the complete set. Replay
requires one source and two distinct peers on the same Thread /64.
Each sequence in a concurrent pair must overlap using the host reply
time minus RTT as the send estimate. The logs contain time of day only.
Keep the run under two minutes and retain route and identity checks
separately. The replay cannot authenticate board labels or dates.

#### Direct Ethernet controls on MP10 and P4

On 25 December both gateway link-local addresses answered on `en0`.
Repeating the eight steps above with those destinations returned all 48
replies. The 12 full-size RTTs per gateway had medians of 2.960 ms for
MP10 and 1.041 ms for P4, with maxima of 3.175 and 1.551 ms. These
commands ended at the Ethernet interfaces. The direct and routed runs
were separate. Do not subtract them to estimate radio latency.

The two Thread destinations still selected MP10. macOS rejected the
per-socket `ping6 -g` request for P4 with a permission error. No host
route was changed. Direct replies establish neither P4 transit nor an
independent Thread return path.

#### Verify steering and simultaneous peer paths on the tap

`staged_low_rio_before_overlap` counts staged trials where the
departing gateway advertised a positive low-preference RIO for the
primary peer's /64 after the steering marker and strictly before
both primary sequence 14 and the first secondary request. Require
continuous low coverage through the stop command. A conflicting
preference at the same timestamp, a gap at refresh or a return to
medium during the overlap forfeits this evidence. The tap establishes
transmission. The controller's route checks establish its choice.

`staged_overlap_on_survivor` counts trials with all four secondary
echoes and primary sequences 14–18 through the survivor in both
directions, each below one second. The primary slots cover the four
concurrent sends and the next primary send. Polls 13 and 18 can
straddle individual packets. Check their separate nine-request and
nine-reply delta without assigning particular packets to a counter.

The scheduled trains can alternate even when both use the survivor.
`concurrent_secondary_seqs` lists secondary exchanges that were in
flight with at least one primary exchange in slots 14–18 on the same
Ethernet tap. Both exchanges must use the survivor in both directions
and finish in under one second on the host and tap. Their request-to-reply
intervals must overlap for positive time. Touching endpoints do not
count. Each secondary contributes at most once to the campaign total
`concurrent_secondary_replies`. This diagnostic does not change the
scheduled path requirement or prove overlap on the radio.

`stale_forwarding` lists primary sequences with a successful reply
using the departing gateway in either direction when the request
started more than 100 ms after stop acknowledgement. The summary
counts these sequences. Inspect any nonzero result before accepting
a run. Unanswered old-bound requests and replies already in flight
remain separate withdrawal diagnostics. The synthetic immediate
fixture intentionally retains the old path for sequence 9, which
triggers this warning in all 24 immediate trials.

### Follow a missing reply across the four boards

When all four selected images support admission, peer and drop traces,
the collector opens them together after the MTU preflight. It closes
them after the last small ping, before any post-stop MTU traffic. Keep
the armed and end lines in the following private files for each edge.

| Suffix | Board | Observation |
| --- | --- | --- |
| `.admit` | Survivor | Echo requests admitted after any queue hold |
| `.return` | Survivor with active return tracing | Primary replies seen on Thread, admitted and submitted to Ethernet |
| `.peer` | Primary independent peer | Requests seen and local reply output results |
| `.second` | Other independent peer, staged only | The same observations for all four secondary probes |
| `.drop` | Departing gateway | Primary replies rejected while forwarding was disabled |

The original withdrawal checks still run during the small ping train.
Tracing adds no console reads during that window. It does add setup
time before the first ping. The five-second preflight limit still
applies. If arming fails, the collector attempts to release every trace
it may have opened. An explicit refusal leaves that board's previous
trace alone. A lost acknowledgement invalidates the trial even when
cleanup succeeds. If neither close attempt confirms release, the runner
records `trace cleanup unconfirmed` with the board and command and
reports `restored False` even if route and transit checks pass. A refusal
on retry cannot distinguish a lost reply from an unresolved close.
Confirm ownership and closure before another pass.

Use a normal SLAAC address for each independent peer. The collector
rejects addresses with a Thread locator interface identifier
(`0000:00ff:fe00:xxxx`) even on the OMR prefix. OpenThread can answer
those echo requests before they reach the lwIP peer trace.

With a build root, replay checks coverage against the selected images.
Mixed fleets can retain survivor-only evidence. Historical images
without admission support have zero combined coverage. For a fully
instrumented campaign expect 48 `path_trials` and 48 `return_trials`.
When the fleet supports the combined traces, the collector checks
each survivor ELF for the active return marker. On capable survivors
it arms that trace inside the admission window and releases it first
on that board. Replay requires the corresponding `.return` file only
on those edges. A survivor can receive replies to requests sent via
the departing gateway. Check the tap before assigning ingress.
Compare `peer_outputs`
with host receipts and inspect each event's `missing_paths`. A peer
output means local acceptance only. A null `survivor_admitted` means
the tap saw the request addressed to the departing gateway. A false
`departing_rejected` means the drop trace had no matching rejection.
Do not infer that a particular router transmitted the reply from that
absence. A rejected sequence can also be in the peer output count.

The synthetic test in `tests/handoff_taps.py` holds the tap and host
log fixed with sequence 24 missing after withdrawal. Six different
console records distinguish an unconfirmed survivor admission, an
admitted request unseen at the peer, peer input without output, local
output failure, local acceptance with no recorded rejection, and local
acceptance followed by rejection at the departing gateway. These are
controlled observations. They cannot retrospectively classify a loss
from an earlier campaign without the traces.

### Trace requests admitted by the survivor

The four-board collector automates this step when the survivor's verified
ELF contains the admission trace format. Do not arm it manually for a
collector run. It arms after the large preflight, rechecks route selection
and closes after the primary ping process exits, before the post-stop MTU
train. A missing acknowledgement, trace conflict or failed cleanup fails
the pass. The existing live withdrawal guards still apply. The trace
becomes available only after the decision.

Keep each private `session-xy.admit` alongside its ping files. With a
build root, rotation replay requires a trace exactly where the selected
survivor supports one. Immediate trials leave Y idle. Staged trials
require all four Y sequences, independently of X. Both use eight-byte
payloads. Synchronized tap replay checks each identifier against its
own stream and matches each admission bit to a survivor-bound request.
It reports `admission_trials`, `admitted_primary` and `admitted_secondary`.
The first count measures trace coverage. A legacy fleet can have zero
coverage even when all requests succeeded. A missing primary reply may
have an admission bit or be listed under `unconfirmed`. Check both
before drawing conclusions about loss.

New clean fleet qualifications check for the format in each ELF and
flash binary. Older pinned releases retain their original requirements.
The synthetic campaign in `tests/handoff_taps.py` starts survivor
ingress at sequence 10, exercising 960 primary admissions across
48 handoffs and 96 secondary admissions across 24 staged handoffs.
Those counts describe that fixture, not expected physical switch times.

For a separate manual trial on a survivor with automatic routing ready, run
`lab admittrace HOST X Y` after preflight. HOST is the remote wired
source. X and Y must be distinct remote Thread peers. Check for
`admit_trace=armed` before the first request. Isolate one ICMPv6 echo
stream per peer with sequence numbers 0–63, one identifier and a
constant 8 or 1,232 byte payload per stream. The streams may share
an identifier and use different payload lengths. Wait through the
last reply and any promotion queue drain. Run `lab admittrace end`
within 90 seconds, including on abort. Always close a failed trace
before arming another. Keep the two output lines private.

Bit i of x or y marks admission of request i by the ordinary wired
echo policy. Held packets count only upon successful re-entry through
that policy. A cancelled hold adds no bit. The observer runs before
lwIP output and cannot prove transmission or receipt. No packet or
route is changed by a trace. A pending queue prevents arming and
invalidates an ending trace. Discard traces with conflicts, including
duplicates, malformed admitted echoes, identity changes, expiry,
endpoint takeover or loss of the pinned forwarding path.

For a single-stream withdrawal, put the measured peer in X and keep
Y idle. Supply both output lines without prompts or command echoes to
`tools/handoff_wire.py --admit-trace FILE` with the normal tap arguments.
The file must cover the request train. Keep independent evidence of
the trial window because elapsed time alone cannot align the clocks.
The comparison reports admitted sequences and requests addressed to
the survivor with no matching admission as `unconfirmed`. It rejects a
bit for the old gateway, incomplete request coverage, an active second
stream, or a downstream observation for an unconfirmed request.
An unconfirmed request may have been lost before admission. Do not
use this observation to authorize a shutdown.

The 1 Hz Nexus tests exercise both peers through the survivor's actual
lwIP input hook. They compare the 18-second masks with the host send
schedule and modeled gateway choice, independently of reply arrival.
The synthetic Ethernet tests separately check tap, peer and rejected
reply evidence. Neither test is a physical admission recording.

### Trace replies on an active gateway

Use `lab returntrace HOST PEER` on an automatic gateway that already
has both routes. Isolate one wired host and one remote Thread echo
target. Begin after preflight, confirm `return_trace=armed` and send
a single 8 or 1,232-byte payload train with sequences 0–63. Finish
within 90 seconds. Always run `lab returntrace end` before reusing
the console, including on error. Keep both lines private. On a
synchronized tap replay use `--return-trace FILE --return-router new`
with `tools/handoff_wire.py`. Use `old` only when that gateway stays
active and there is no withdrawal. Supply all requests on the tap.

Each bit represents one sequence. For a missing reply, read these
observations in order.

| Evidence | Interpretation |
| --- | --- |
| Absent from `seen` | No matching reply observed at this gateway. It could have used the other path. |
| Seen, absent from `admitted` | Arrived from Thread but did not pass local forwarding policy. |
| Admitted, no output bit | No direct Ethernet submission observed after admission. |
| `failed` | The first Ethernet IPv6 output call returned an error. |
| `accepted` | That call succeeded. It may have queued the packet pending neighbor resolution. |

Verify Ethernet emission and host receipt independently. Queued
neighbor retries do not count as additional submissions. The trace
continues through temporary route loss in the same session. A changed
prefix pair, link epoch, stop, local takeover of either endpoint,
conflicting stream or expired window invalidates it. An empty trace
does not establish that the chosen gateway was on the return path.

### Trace replies rejected on the departing gateway

For a separate manual trial after preflight, while automatic forwarding is ready, run
`lab droptrace HOST PEER` on the departing router. Use the wired source
and the Thread echo target. Isolate one 8 or 1,232-byte ping stream
with sequences 0–63. Check for `drop_trace=armed`, perform exactly
one `lab stop` during the stream, and wait through the last reply
window. Run `lab droptrace end` before rearming routing, including on
a failed trial. Retain both output lines privately, without prompts or
command echoes, and pass the file to `handoff_wire.py --drop-trace`
alongside `--withdraw-router` and the normal tap arguments.

Bit i of `rejected` records a matching, checksum-valid Thread echo
reply observed at the disabled forwarding check. The trace learns the
identifier from the first rejected reply so the request may have used
either ingress. The reader requires each marked request on the tap,
no corresponding reply and, if supplied, local output acceptance in
the independent peer trace. A repeated sequence, inconsistent stream
or extra disable invalidates the trace. An empty mask identifies no
stream and cannot exclude loss elsewhere.

`first_seq` names the first matching rejection, which may be out of
order. `first_us` measures from the local stop timestamp just before
disabling forwarding. Do not align it directly with the Ethernet clock.
In the four-board runner the survivor trace opens before ping launch
and closes after the departing trace. The stop lies between command
and acknowledgement. Replay therefore rejects a first delay that
would place the rejection before its request even with the latest stop,
or past the enclosing trace even with the earliest stop. Allow 100 ms
of clock uncertainty at each bound. A standalone trace lacks these
cross-checks.
The simulated lwIP clock advances in milliseconds. Nexus independently
measures the same interval in microseconds.

### Correlate the independent Thread peer

For a separate manual trial after the large preflight and before the first measured probe, run
`lab trace HOST PEER` on the independent echo **peer**, with the wired
source and the peer's own preferred Thread IPv6 address. Check for
`peer_trace=armed`. This requires forwarding off. A former automatic
gateway can participate after `lab stop`. Keep the peer attached with
the same address and isolate a single stream of 1–64 probes starting at
sequence zero. Do not include a preflight, another ping or a route change
on this peer inside the trace window.

After the final reply window, run `lab trace end` even if the trial failed.
This restores the original Thread output callback. Save just its
`peer_trace=end` line privately and add `--peer-trace private/rotation.peer`
to the tap replay. The three hexadecimal masks use bit i for sequence i.
The checker matches the identifier and payload size and rejects conflicting
records, including repeated sequences. Retain the original commands,
addresses and time window to establish trial identity separately. ICMP
identifiers can repeat.

| Missing reply stage | Evidence at the independent peer |
| --- | --- |
| `not_seen` | No matching input observed during the trace |
| `arrived_no_output` | Request reached the local lwIP input hook before checksum validation, with no matching reply output |
| `output_error` | The Thread netif rejected the reply locally |
| `output_accepted_locally` | The Thread netif accepted the reply. Check the return path and tap coverage |

A local success cannot prove over-the-air delivery or which gateway
forwarded the reply. Compare `peer_trace.missing_by_stage` with each
probe's Ethernet destination. If the tap missed an interior request,
use `--diagnose-gaps --ping private/rotation.ping` separately. The gap
must also lack a reply in both logs. Its ingress and time stay unknown.
Diagnostic mode excludes those gaps from stage totals, reports them
under `ambiguous_requests` with a peer trace, and never asserts a
sustained switch. Strict replay still requires every request.

### Check withdrawal output

Save the departing automatic gateway's `lab stop` result. The command
disables forwarding immediately. During a running manager's stop,
`withdrawal_ra=sent cleanup=ok` records a locally accepted router
advertisement to all nodes with a zero-lifetime route for the favored
OMR /64 and no positive-lifetime route options, plus successful local
cleanup. The firmware snapshots the prefix before stopping the manager.
A failed prefix lookup cannot establish withdrawal. If the manager
reports an empty favored prefix, any valid zero-lifetime route counts
locally. This fallback cannot establish withdrawal of a specific OMR.
`none` supplies no withdrawal evidence. A missing, queued or failed
advertisement or failed cleanup needs investigation before disconnecting.
Check the actual OMR prefix and lifetime in the Ethernet capture and
verify both host and peer routes. The local result cannot establish
reception or convergence. Save it before rearming automatic routing.

### Delayed advertisements during recovery

At `d3412e7`, the candidate checks positive Route Information Options
again at local dispatch if forwarding was ready when the packet was
queued. Withdrawal and reinstallation of the same route, or a change
away and back to the original prefix, retires the queued advertisement.
An automatic stop packet arriving after forwarding has resumed is
discarded too. The host test deliberately delays callbacks beyond the
normal lwIP FIFO order. It does not establish that the boards have
exhibited that ordering.

During explicit or automatic manager shutdown a positive RIO anywhere
in the advertisement prevents the entire packet from being sent. This
includes a positive default route or an extra option after a valid
withdrawal. In that mixed case the zero lifetime is also lost. Check
for `withdrawal_ra=missing` on explicit stop and verify the cached
route separately. A zero-only withdrawal for a previous prefix remains
eligible for output even when it cannot prove the favored OMR was
withdrawn.

A second host regression queues a startup advertisement during
Ethernet duplicate address detection (DAD), then installs a different
OMR before dispatch. Previously both multicast and unicast packets
could advertise the old prefix. The worker now distinguishes startup
positives from ordinary ND. At dispatch, a positive can cross the first
installation only if every live RIO is a valid /64 for the installed
Thread prefix. A withdrawal and reinstall retires the packet even
when the prefix returns unchanged. Tests also cover a matching live
route alongside a zero lifetime for an old prefix. An unrelated live
option drops the entire advertisement, including any withdrawals.
A concurrent installation between the epoch and readiness reads can
also conservatively discard a matching packet.

This guard still allows immediate startup advertisements while
forwarding is unavailable and the route epoch has not changed. It
cannot detect two different candidate prefixes before either has
been installed. OpenThread can advertise before Ethernet address validation
finishes. The pinned manager advances its send count before platform
output and may wait 165–195 seconds between steady-state attempts.
On an isolated link capture the first advertisement, DAD completion,
first successful probe, induced duplicate and recovery. Record which
positive and zero lifetimes reach the host. Include the period when
the manager is running but forwarding is unavailable.

### Locate the withdrawal in the echo capture

After the separate preflight, start the tap early enough to observe a
positive Route Information Option (RIO) from the departing gateway for
the peer's OMR /64. Begin the 1 Hz stream while this route is still
live. Keep capturing through the final reply window. End the capture
before rearming the departing router. Add the following option to the
[per-probe replay](#identify-the-gateway-for-each-probe).

```sh
--withdraw-router "$DEPARTING_LINK_LOCAL"
```

Use the unscoped Ethernet link-local address from the departing gateway.
The reader checks the earlier positive and first zero lifetime for the
same prefix, gateway MAC, link-local address and VLAN stack. It requires
the last positive advertisement strictly before request zero to have
a lifetime extending past that request. A refresh during the probe
stream cannot fill a gap at launch. Conflicting lifetimes at the same
timestamp invalidate the record. The reader requires
direct ICMPv6 advertisements to all nodes with hop limit 255 and valid
checksums. A later positive advertisement of this prefix invalidates the
trial. A more-specific route covering the peer (/65 through /128) must
expire or be withdrawn by the /64 withdrawal. A later positive lifetime
for such a route also invalidates the trial. This check covers only the
departing router's advertisements observed on the tap. If also supplying `--withdraw-ns`, use the synchronized start of
the stop command, strictly before the zero RIO. Omit the marker if the
two clocks cannot be aligned.

In `withdrawal_ra`, `observed_ns` is relative to the first request.
`command_to_ra_ns` and `requests_between` are null without the command
marker. Inspect `old_requests_after` and `old_replies_after` independently.
`replies_crossing` lists requests sent before the RA with replies seen
after it. `missing_old_after` and `missing_new_after` group missing replies
by ingress for requests sent after the RA. `first_new_after_ns` is the
delay until the first observed survivor request after the RA, even if
steering had switched the host earlier. These lists exclude unobserved
requests in gap diagnostics. The tap cannot establish when the host
processed the RA or explain the loss of a specific packet.

### Reproduce loss on either leg in Nexus

Run `tools/test-return-path.sh --radio-only` with the pinned SDK, then
`python3 tests/stop_path.py build-ot-radio --sweep --timing`. The short
run includes seed 4, which loses sequence 9 on either leg depending on
the simulated host choice. The sweep uses seeds 1 through 100 for each
condition and preserves per-probe observations in the build directory.

Two border routing managers share a fixed custom OMR. A third Thread
router answers 24 echoes at 1 Hz. Separate lwIP instances model gateway
forwarding. The test disables the departing gateway's forwarding policy
and manager while leaving both radios attached. It checks the actual
return gateway as well as the peer's route lookup. The two can differ.
Host gateway selection is a test input. Host route caching, the RTOS
and real radio queues are outside the experiment.

| Gateway selected for sequence 9 | Time from stop to request | Missing replies out of 100 |
| --- | ---: | ---: |
| Departing | 0 ms | 100 before peer receipt |
| Survivor | 0 ms | 8 after peer receipt |
| Survivor | 1 ms | 2 after peer receipt |
| Survivor | 2 ms | 1 after peer receipt |
| Survivor | 5, 10, 20, 50 or 100 ms | 0 at each offset |
| Survivor after staged demotion | 0 ms | 0 |

The staged control lowered both preferences at sequence 1, required a
low-preference RIO and a changed peer lookup before using the survivor
at sequence 6, then stopped the old gateway at sequence 9. Every other
probe returned in all 1,000 runs. The observed offsets do not establish
a safe delay on hardware. Use the physical checks above.

### Two-peer return selection under load

The [four-node sweep](docs/health.md#four-node-forwarding-load-and-mesh-latency)
uses a shared OMR with both gateways attached. At the start of round 3
(zero-based), move wired ingress from B to A. Keep the old return path
through all four wired probes in that round. Seven seconds into the
round, raise A from low to medium. After ten more seconds confirm that
both peers see both routes at medium, then lower B to low. Sample both
return lookups every 100 ms from promotion through the next round
boundary. In round 7 reverse the procedure and restore B.

On 24 December, 800 simulations covered 1,600 changes including 400
without wired traffic. In every sample through the ten-second wait
both peers still selected the original gateway. Both selected the
replacement at the first sample 100 ms after demotion and kept it
through the end of the round.

In the 600 loaded simulations, send a 1,280-byte IPv6 echo request
to one peer 100 ms after demotion and the other peer 1,100 ms after
demotion. Reverse the order on restoration. All 2,400 replies exited
through the new gateway with matching payloads and valid checksums.
The maximum simulated round trip was 184 ms on the outward change
and 187 ms on restoration. Both routers remained online throughout.
Keep both gateways forwarding until independent peer replies confirm
the new path on hardware.

### Silent loss with two wired return paths

After the radio-only suite, run
`python3 tests/mesh_cut.py build-ot-radio --sweep`. The
[timed Nexus experiment](tests/mesh_cut.hpp) starts with A at medium
and leader B at low external route preference. Both router peers
return traffic through A, including requests entering through B.
Power off A without withdrawal. Keep B low or change it immediately
to medium or high. Start wired traffic through B immediately or
after five seconds of silence. Alternate peers every 500 ms for
60 seconds using 1,280-byte IPv6 echoes. Check sequence, addresses,
payload, checksum and actual lwIP egress within each slot.

Each row covers 100 seeds in both peer orders on 24 December 2026.
Times start at the first wired request through B after the cut.
The last column measures when both peers have replied at least once.

| B preference | Silence | Requests reaching peers | Replies through B | Both replied (ms) |
| --- | ---: | ---: | ---: | ---: |
| Low | 0 s | 22,832 | 0 | Never in window |
| Low | 5 s | 22,829 | 0 | Never in window |
| Medium | 0 s | 24,000 | 22,400 | 4,649–4,672 |
| Medium | 5 s | 24,000 | 22,400 | 4,646–4,670 |
| High | 0 s | 24,000 | 24,000 | 646–690 |
| High | 5 s | 24,000 | 24,000 | 648–677 |

At low preference every request that reached a peer still selected
A for the reply. At medium each peer selected A for four requests,
then B for all 56 remaining requests. The five-second wait did not
replace those four attempts. At high both peers selected B from the
first request. The model assumes immediate fault knowledge, a fixed
OMR and explicit wired ingress. It omits host route detection and
false promotions while A is healthy. High preference is an experimental
control. No firmware or boot preference changed.

All 1,200 trials powered A back on with identical active dataset TLVs.
The first sample of stable router attachment occurred 100–22,900 ms
after power returned. Require three seconds of stability on B's
partition with a bidirectional neighbor link. Restart A's border
manager and wait 60 seconds. Verify the favored OMR and LAN address
before restoring the retained lwIP adapter's routes. Return B to low,
wait 30 seconds and verify both peers through both ingress paths
with replies exiting A. The attachment range excludes those waits
and does not measure time to restored forwarding on hardware.

### Detecting silent loss with two timed mesh probes

Run `python3 tests/mesh_monitor.py build-ot-radio --sweep` after the
radio-only suite. The [monitor experiment](tests/mesh_cut.hpp) uses
the same four Thread routers and explicit wired ingress through B.
Confirm a warm 32-byte echo from B to A’s mesh-local EID. At time
zero, start 24 full-size wired probes at 500 ms intervals, alternating
peers. In parallel start one mesh ping at 0, 1.5, 3 and 4.5 seconds.
Each ping has a one-second timeout. Read its completed statistics at
the next 1.5-second boundary. Two consecutive misses raise B’s Thread
external route preference from low to high. A success clears the
streak and returns B to low. The observation control records the
same pings and leaves B low.

On 24 December 2026 each case ran 100 seeds in both peer orders.
For the healthy fault controls, temporarily disable only A’s local
ICMP echo responder. A continues forwarding the peers’ replies.

| A state | Mesh outcomes | B high interval | Wired replies within 500 ms | Replies via B within 500 ms |
| --- | --- | --- | ---: | ---: |
| Off, observation only | Four misses | Never | 0/4,800 | 0 |
| Off, detection enabled | Four misses | 3 s through end of probing | 3,600/4,800 | 3,600 |
| Healthy | Four replies | Never | 4,800/4,800 | 0 |
| Healthy, suppress first and third | Miss, reply, miss, reply | Never | 4,800/4,800 | 0 |
| Healthy, suppress first two | Miss, miss, reply, reply | 3–4.5 s | 4,800/4,800 | 600 |

With detection enabled after a cut, each peer missed its first three
replies. Both had replied by 3,649–3,672 ms from the cut, or 649–672 ms
from promotion. Every later probe succeeded. All 400 power cycles
passed the same dataset and forwarding restoration checks as above.

Keep each request’s original sequence, peer and send time through
reboot. In the observation control 665 requests missed the 500 ms
deadline at the peer. Of those, 56 reached it later. Nine replies
from the overall 4,800 probes exited B after A was powered back on
at 12 seconds, with a maximum RTT of 4,002 ms. They count as late
even when the addresses, checksum and full payload match. Reinstall
the receive callback as soon as A powers up. In seed 62 with X first,
sequence 27 reached A 1,232 ms after power returned. Its lwIP adapter
rejected that reply while routes were withdrawn. Sequence 28 exited
B with an RTT of 2,262 ms.

Two isolated echo losses did not move the return path. Two consecutive
losses caused a false promotion in every corresponding healthy run.
Require independent evidence of lost forwarding before treating this
signal as a power failure. This simulation starts probing exactly at
the cut and fixes wired ingress. It does not measure Ethernet gateway
selection, change RIO preferences or enable a firmware failover policy.

### Checking both peers before changing the return route

Run `python3 tests/mesh_witness.py build-ot-radio --sweep` after the
radio-only suite. These [Nexus controls](tests/mesh_cut.hpp) compare
two decisions on the preceding 12-second wired probe schedule.
In both, B must accept the wired request for Thread forwarding.
A rejection at B or a timely reply resets that peer’s loss streak.
A simulated observer sees validated lwIP egress through either gateway
and scores each sequence at 500 ms. B alone cannot observe the replies
that exit A.

* **Host feedback** requires two consecutive misses from B to A and
  three consecutive missed wired replies per peer. A fresh mesh reply
  from A reverses the promotion.
* **Host feedback plus peer checks** also requires B to receive a
  full-size mesh-local echo from each peer. B probes X and Y at 2.0
  and 2.5 seconds, then again at 5.0 and 5.5 seconds. Each decision
  uses its own identifiers at 3 or 6 seconds. If A still replies,
  require six consecutive wired misses per peer before promotion.
  Hold a promotion through the experiment. Replies via B cannot
  establish that A has recovered.

Each cell below covers 200 trials on 24 December 2026, with 100 seeds
and both wired peer orders. High preference applies only to B’s Thread
external route. The final column counts timely replies with peer checks.

| Fault | B high with host feedback | B high with peer checks | Timely replies with peer checks |
| --- | --- | --- | ---: |
| A loses power | From 3 s | From 3 s | 3,600/4,800 |
| A suppresses first two local echoes | Never | Never | 4,800/4,800 |
| Same, X also silent | Never | Never | 2,400/4,800 |
| Same, X and Y silent | 3–4.5 s | Never | 0/4,800 |
| A withdraws lwIP routes but answers mesh pings | Never | From 6 s | 2,400/4,800 |
| A withdraws lwIP routes and suppresses all four echoes | From 3 s | From 3 s | 3,600/4,800 |
| B rejects wired ingress, A suppresses first two echoes | Never | Never | 0/4,800 |

After power loss, both peers replied by 3,648–3,678 ms with the extra
checks and 3,649–3,672 ms without them. For the two lwIP outages,
keep A powered and advertising a medium Thread route. Confirm each
rejection at A before promotion. With peer checks, both peers replied
by 6,648–6,676 ms when A answered mesh pings and 3,650–3,679 ms when
it did not. Every probe after promotion succeeded in those outage
cases. All 2,800 runs restored the original preferences and verified
both peers through each ingress path.

These results assume immediate host feedback and known B ingress.
A mesh-local reply can traverse another router. It cannot identify
a fault unique to the host, the OMR path or Ethernet after lwIP egress.
The simulated adapter withdrawal leaves stale route advertisements by
construction. The experiment neither measures host gateway selection
nor establishes an automatic rollback rule. No live policy changed.

### Retrying incomplete peer checks after power loss

After the radio-only build run
`python3 tests/mesh_retry.py build-ot-radio --sweep`. On 24 December
the [paired simulation](tests/mesh_retry.py) cut power to A and dropped
ACK-requested data frames from X at B between 2 and 2.5 seconds.
The impairment covers other traffic on that radio link too. Only Y's
mesh check reached B by the first decision at three seconds. Each
schedule used the same 100 seeds and two wired peer orders. Replay
matched the first six wired probes, frame drop count and both initial
monitor decisions before comparing outcomes.

The wired observer kept sending every 500 ms for 12 seconds via B.
Each decision still required a fresh pair of full-size replies in
one 1.5-second window and the preceding loss checks. The original
schedule stopped checking at six seconds. The heartbeat control
continued probing A without any more peer checks. The other three
schedules continued both. The faster schedules used extra windows
only until promotion. Times below are relative to each window start.

| Schedule after 3 s | Promotions | Both peers replied on time | Timely wired replies | Time to both replies (ms) |
| --- | ---: | ---: | ---: | ---: |
| Original | 1/200 | 1/200 | 10/4,800 | 8,664 |
| Heartbeats only after 6 s | 1/200 | 1/200 | 10/4,800 | 8,657 |
| Every 3 s at +500 and +1,000 ms | 184/200 | 167/200 | 1,006/4,800 | 8,824–9,677 |
| Every 1.5 s at +500 and +1,000 ms | 179/200 | 157/200 | 721/4,800 | 8,180–11,330 |
| Every 1.5 s at +0 and +500 ms | 189/200 | 177/200 | 1,260/4,800 | 6,919–11,746 |

The earlier pair gave the most two-peer recoveries in this sweep.
Eleven trials never promoted B. Twelve promoted it without timely
replies from both peers before the observation ended. A decision at
12 seconds leaves no subsequent wired slot. Late traffic during
restoration cannot count toward these results. All 1,000 trials
restored A's dataset and verified forwarding through both gateways.
This experiment keeps host ingress fixed and impairs X only. It
does not qualify a firmware policy or measure a physical power cut.

#### Peer order and spacing during retries

Run `python3 tests/mesh_retry.py build-ot-radio --spacing --sweep`.
The 24 December simulation repeated the earlier schedule with both
wired orders. Of its 23 misses, 11 never promoted, five promoted at
12 seconds and seven promoted earlier without two timely receipts.
All seven also lacked a complete peer pair at the last check. Late
arrivals stay outside their original 500 ms slots. The fixture now
measures elapsed microseconds and rounds up for late reports. In
seed 86, X first with 250 ms spacing, sequence 24 reached the peer
just beyond 500 ms. The original millisecond clock hid that overrun.

After the first incomplete pair at three seconds, each retry still
requires two fresh full-size replies in the same 1.5-second window.
The fixed order starts with the impaired peer. The opposite order
checks whichever peer is **not** the current wired target. Delays
shift both checks relative to the wired sends, keeping the wired
schedule and decision deadline fixed. Checks after promotion follow
the original cadence. Each cell counts trials with timely replies
from both peers within 12 seconds out of 200 matched cuts.

| Retry order and delay | X impaired, seeds 1–100 | X impaired, seeds 101–200 | Y impaired, seeds 101–200 |
| --- | ---: | ---: | ---: |
| Fixed, 0 ms | 177 | 174 | 178 |
| Fixed, 125 ms | 177 | — | — |
| Fixed, 250 ms | 184 | 175 | 176 |
| Fixed, 375 ms | 173 | — | — |
| Opposite, 0 ms | 185 | 185 | 179 |
| Opposite, 250 ms | 180 | 185 | 173 |

The first 1,200 trials compared six choices. The next 1,600 tested
four choices on fresh seeds with the fault on each peer separately.
On those seeds, opposite order without delay recovered 17 additional
X cases and lost six previously successful cases. For Y it recovered
17 and lost 16. Timely wired replies rose from 1,254 to 1,326 for X
and from 1,265 to 1,283 for Y out of 4,800 each. All 2,800 trials
restored forwarding. Gains depended on which peer was impaired.
No hardware setting or automatic promotion rule changed.

#### Full-size delivery after promotion

After the radio-only build run these [Nexus tests](tests/mesh_retry.py).

```sh
python3 tests/mesh_retry.py build-ot-radio --followup --sweep
python3 tests/mesh_retry.py build-ot-radio --confirm --sweep
```

On 24 December the survivor tried the opposite peer order above in
400 matched cuts using seeds 201–300, both wired orders and separate
X and Y impairments. The first six wired probes carried 1,232 bytes.
The first pair of mesh checks remained incomplete at three seconds.
Every decision required two fresh 1,232-byte mesh replies in the same
window, missed heartbeats and corroborating host losses. All trials
kept the 500 ms wired cadence. A stayed off for six additional seconds
after the 12-second decision window, with 12 full-size wired probes
and no new promotion in that period.

The normal schedule continued mesh peer checks after promotion. The
quiet schedule stopped those checks on promotion. Both used full-size
wired payloads throughout and matched all measured observations up to
promotion. The adaptive schedule followed the quiet rule and used
eight-byte wired payloads only from second three until promotion.
All three schedules matched through second three. Every wired probe
after promotion immediately returned to the full payload size.

| Schedule | Both peers by 12 s | Last four slots before 12 s all timely | All 12 follow-up slots timely |
| --- | ---: | ---: | ---: |
| Normal | 356/400 | 294/400 | 376/400 |
| Quiet | 358/400 | 296/400 | 383/400 |
| Adaptive | 400/400 | 400/400 | 400/400 |

The adaptive schedule reached both peers in 5,151–6,676 ms. All
9,726 full-size wired probes from promotion through second 18 returned
within their slots. A separate confirmation on seeds 301–400 reached
both peers by 6,686 ms in all 400 trials with all 9,714 post-promotion
probes on time. Late replies cannot satisfy an earlier slot, and the
replay checks each response against its original sequence and size.
All runs checked restored forwarding through both gateways. These
measurements end at lwIP output. The separate receipt experiment
below checks delivery at the simulated LAN host.

In a separate control, the 12 quiet runs still unpromoted at second
12 continued checking until promotion or second 18. Nine promoted,
seven completed the final four slots and three never promoted. None
of these later decisions counts toward the original deadline.

This result concerns a controllable diagnostic workload. Smaller probes
reduce both airtime and queued traffic while the old return path is
unavailable. The comparison does not isolate those effects or establish
recovery under sustained full-size application traffic. Host ingress
is fixed in simulation. No live policy changed.

#### Sustained full-size traffic and LAN receipts

Run `python3 tests/mesh_retry.py build-ot-radio --lan --sweep`.
On 24 December the [radio simulation](tests/mesh_cut.hpp) used seeds
401–500, both wired orders and separate X and Y impairments. It held
the 500 ms wired schedule for 18 seconds. Each matched set had the
same first six wired outcomes, radio fault and initial decisions.
The survivor stopped peer checks on promotion in all three cases.

The two full-size cases used 1,232-byte wired payloads throughout.
The priority case changed only the survivor's mesh checks after the
first incomplete pair. Received requests carried DSCP 32 and high
OpenThread priority. Echo replies used DSCP 0 and normal priority.
Both callbacks check the ICMP code and 1,232-byte payload length.
An offline control substituting eight-byte checks failed that length
check. The adaptive comparison used small wired probes only while
waiting for promotion after second three.

The fixture passed forwarded replies into the simulated Ethernet
interface. It matched gateway emission and host receipt by sequence,
echo ID, source and original request time. It checked frame size,
gateway and destination at emission. The receiver counted a control
reply at exactly 500,000 microseconds and excluded a dropped reply and
one arriving at 500,001 microseconds. Wired ingress remained fixed.

| Schedule | Promotions | Both peers by 12 s | Final four before 12 s | All 12 follow-up replies | Timely LAN replies |
| --- | ---: | ---: | ---: | ---: | ---: |
| Full size | 389/400 | 371/400 | 317/400 | 385/400 | 7,324/14,400 |
| Full size with priority checks | 396/400 | 377/400 | 365/400 | 391/400 | 7,999/14,400 |
| Adaptive | 400/400 | 400/400 | 400/400 | 400/400 | 9,699/14,400 |

The last column includes the outage before promotion. The adaptive
schedule delivered every full-size probe after promotion. With X
impaired, priority checks gained 16 two-peer successes and lost ten.
With Y impaired they gained nine and lost nine. That left 23
full-load trials without timely replies from
both peers by second 12. These results do not establish an automatic
hardware policy or physical LAN delivery.

Of the 23 priority misses, four never promoted B, 14 promoted at
12 seconds with no remaining slot before the deadline, and five
promoted earlier without timely replies from both peers. All 14
deadline promotions delivered every follow-up reply.

#### Host fallback during full-size traffic

After the radio-only build, run the [host tests](tests/mesh_retry.py).

```sh
python3 tests/mesh_retry.py build-ot-radio --host --sweep
python3 tests/mesh_retry.py build-ot-radio --host-confirm --sweep
```

The [LAN model](tests/mesh_ingress.hpp) observes each gateway's
medium-preference, 1,800-second route information option for the
Thread prefix. Both routes must remain valid throughout the 18-second
observation. Nexus does not implement host selection between these
routes. The model starts on A and supplies a fixed time at which the
host treats A as unreachable. This time is an input, independent of
the route advertisements and the Thread route preference.

The host sends 36 full-size probes over the simulated LAN. Requests
directed to unpowered A cannot count as B's traffic. Once B is
selected, a receive hook at B checks the packet and arrival time
before passing it to lwIP. The other nodes consume their copies
without forwarding. Only accepted requests can contribute to the
two streaks of three missing replies required for promotion. The
100 ms control delays delivery on the inbound link, keeping the
same 500 ms deadline measured from the host send.

On 24 December, each schedule used 400 cuts across seeds 501–600,
two wired peer orders and either peer impaired. Every wired payload
was 1,232 bytes. The survivor used normal priority checks in opposite
order and stopped peer checks on promotion.

| Host switches to B | Promotions | Both peers by 12 s | All 12 follow-up replies | Timely LAN replies |
| --- | ---: | ---: | ---: | ---: |
| Immediately | 385 | 362 | 378 | 7,283/14,400 |
| After 1 s | 400 | 400 | 400 | 8,475/14,400 |
| After 3 s | 400 | 400 | 400 | 9,600/14,400 |
| After 6 s | 400 | 398 | 398 | 6,446/14,400 |
| Never | 0 | 0 | 0 | 0/14,400 |
| Immediately with 100 ms inbound delay | 372 | 356 | 369 | 6,963/14,400 |

On separate seeds 601–700, immediate fallback reached both peers
by second 12 in 370/400 cuts. In 330, every slot from promotion
through second 18 succeeded. One-second fallback reached both in
399/400 but delivered without interruption from promotion in only
48. All 400 delivered the final 12 probes. With three-second fallback,
all 400 promoted at second six and delivered sequences 17–40 without
a miss. The host received none of the first 12 replies in that case.

The first six requests in the three-second control go to unpowered
A. Their absence from Thread changes radio load during the simulated
fault. This is neither lossless failover nor a recommendation to delay
host switching. Measure host neighbor detection and the actual first
hop independently on hardware before attributing the result to timing.

#### One full-size probe per second

Run `python3 tests/mesh_retry.py build-ot-radio --cadence --sweep` after
the radio build. Seeds 701–800 cover both starting peers and both fade
directions. The host sends 18 full-size probes alternating between two
peers, one probe per second total. Phase is the first send offset from
power loss. Idle half-seconds preserve the miss counts and the 1.5 s
decision clock. Each reply still has a 500 ms deadline at the LAN host.
The simulator checks both route lifetimes, elapsed send times, survivor
admission and eventual restoration. Fallback is a supplied host decision.

Each row covers 400 simulated cuts. Continuous means every probe sent
from the earliest eligible decision (9 s for 3 s fallback, 12 s for
6 s fallback) until second 18 arrived on time. Final pair counts runs
with receipts for both sequences 21 and 22.

| Fallback | Phase | Promoted by 12 s | Continuous | Final pair |
| --- | --- | ---: | ---: | ---: |
| 3 s | 0 | 400 | 277 | 400 |
| 3 s | 500 ms | 399 | 148 | 399 |
| 6 s | 0 | 296 | 250 | 294 |
| 6 s | 500 ms | 263 | 221 | 260 |
| 6 s + 1 µs | 0 | 0 | — | 0 |
| 6 s + 1 µs | 500 ms | 263 | 221 | 260 |

With 3 s fallback and zero offset every promotion occurred at 9 s.
At 500 ms offset, 275 promoted at 9 s, 105 at 10.5 s and 19 at 12 s.
Seed 704 with X first and Y impaired missed all three decisions. The
survivor had at least three admitted misses per peer but fresh checks
returned from X alone, then Y alone, then neither. Combining rounds
would falsely qualify that trial. At zero offset the same case had
both replies at 9 s.

Moving fallback one microsecond past 6 s excludes the zero-offset
send at 6 s, leaving five admitted probes before the last decision.
At 500 ms offset the first admitted probe still leaves at 6.5 s and
all 400 paired outcomes matched. Immediate admission to a single peer
also produced zero promotions in 400 controls. The six-miss threshold
is necessary but fresh checks can still fail. These power cuts used
simulated radio traffic, distinct from the physical small-packet
planned withdrawals.

#### One missing request after host fallback

The 2,800 simulated cuts above also passed with survivor admission
tracing enabled. Both peer bitmaps matched the expected sequences
across 50,400 scheduled requests, including 38,000 admissions. These
counts include the single-peer control.

Run `python3 tests/mesh_retry.py build-ot-radio --gap --sweep` after
the radio build. At 3 s the simulated host selects the survivor. Drop
one request between selection and admission, keeping the 18 sends and
the 1.5 s decision clock fixed. For each case, compare resetting that
peer's streak on the empty slot with counting consecutive misses only
among admitted requests. Neither rule credits the missing request.
Both still require fresh replies from both peers in the same check.

Each row covers 100 matched pairs (seeds 801–825, both orders and
fade directions). Columns show reset / retain. The final pair requires
both sequences 21 and 22 at the LAN host within 500 ms each.

| Lost sequence | First send offset | Earliest eligible (s) | Promoted by 12 s | Final pair |
| --- | --- | --- | --- | --- |
| 10 | 0 | 12 / 10.5 | 92 / 95 | 91 / 95 |
| 10 | 500 ms | 12 / 10.5 | 85 / 99 | 85 / 99 |
| 11 | 0 | 13.5 / 10.5 | 0 / 100 | 0 / 99 |
| 11 | 500 ms | 13.5 / 12 | 0 / 93 | 0 / 91 |

After losing sequence 11, resetting leaves only two further visits
to that peer before the final decision. Retaining the streak recovered
the final pair in 208 additional runs across the four cases, with no
paired regressions. Every trial simulated a power cut.
These results cannot establish how often a healthy gateway would be
replaced. The simulator knows the send schedule and host receipts.
The survivor alone cannot infer both from its admission bitmap.
No firmware policy changed.

#### Can a forwarding gateway look offline?

Run `python3 tests/mesh_healthy.py build-ot-radio --sweep`. In this
Nexus control both gateways stay powered. The simulated host chooses
B from the start. B admits 17 of 18 full-size requests, with sequence
11 lost before admission. A remains preferred and emits every admitted
reply through sequence 13. Suppress two heartbeat replies at 6 and
7.5 s, and drop A's replies 7–10 on the LAN after emission. In the
longer burst also drop replies 12 and 13. Replay both rules on seeds
801–825 in both peer orders. Mesh observations and gateway output match
across the four arms through the 9 s decision.

| LAN drops | Streak on missing ingress | B promoted at 9 s | Replies emitted by A / B | Host receipts |
| --- | --- | ---: | ---: | ---: |
| 7–10 | Reset | 0/50 | 850 / 0 | 650 |
| 7–10 | Retain | 0/50 | 850 / 0 | 650 |
| 7–10, 12–13 | Reset | 0/50 | 850 / 0 | 550 |
| 7–10, 12–13 | Retain | 50/50 | 400 / 450 | 550 |

When receipts resumed before the decision, each peer's success
cleared its streak. With the longer burst, retention moved all nine
remaining replies per run to B without improving host delivery.
The two missing heartbeats and six missing host receipts were genuine
losses in this simulation, yet A was still forwarding. This is a
counterexample to inferring gateway failure from those observations.
It gives no field failure rate or physical failover timing.

The same sweep also runs `healthy-outage`. Keep A powered, withdraw
its local forwarding immediately before sequence 7 and restore it
before 14. Allow the LAN to deliver every emitted reply. For each
streak rule, 50 runs produced 300 timestamped rejections at A. All
six affected replies per run reached A but never left it. In the
longer LAN loss case those same replies left A and never arrived at
the host. Across the 100 matched pairs, gateway arrival times through
9 s, host receipt timestamps and monitor decisions were identical.
Only the gateway observations separated these two causes of loss.
The physical P4 to MP10 timeout in round 2762 was a mesh probe,
outside the scope of this wired-host comparison.

The `healthy-stop` arm repeats that forwarding outage using the
firmware's intentional stop and invalidation functions. It leaves
the simulated Thread publication and radio in place. Open A's drop
trace for the first peer, stop before sequence 7, read the trace
while forwarding is disabled and restart local forwarding before 14.
Both peer orders and both streak rules across the same 25 seeds
produced 100 traces. The handoff reader decoded exactly sequences
7, 9 and 13 in each. Sequence 11 never reached B. The other three
rejections belonged to the unmonitored peer. Each first delay agreed
with the independent Nexus timestamp to the simulated millisecond.
Host receipts and promotion decisions matched the route withdrawal
controls. This validates single-peer rejection attribution during a
planned stop. An active gateway cannot close this trace successfully,
so this test supplies no automatic detector for an unexpected outage.

In each of the other three arms, A also runs the
[active return trace](#trace-replies-on-an-active-gateway) for the
first peer from sequence 5 until just before 14. Across 300 simulated
windows of nine seconds each, A saw sequences 5, 7, 9 and 13. In the
100 route outages only sequence 5 passed policy and reached Ethernet
output. In the 200 LAN loss controls all four were accepted locally.
The reader matched these masks to the independent Nexus observations.
No gateway had to stop to collect them. This distinguishes a local
policy rejection from a missing reply after local acceptance in these
controls. It does not establish why a physical host missed a reply.

#### Changing peer check timing at 1 Hz

Run these paired simulations after the radio build.

```sh
python3 tests/mesh_retry.py build-ot-radio --stagger --sweep
python3 tests/mesh_retry.py build-ot-radio --gated --sweep
python3 tests/mesh_retry_replay.py build-ot-radio
```

Seeds 801–825 use both peer orders and both fade directions. Each
comparison checks identical events through the first impaired pair.
The original retries at 0 and 500 ms in each subsequent 1.5 s round.
The staggered variant moves those full-size checks to 250 and 750 ms,
including checks on ticks without wired traffic. The gated variant
keeps the original times but retries only if each peer already has
two admitted misses at the start of the round. At one probe per
second alternating peers, each can add at most one miss in a round.
All three schedules still require three misses per peer and two
fresh replies in the same round. The deadline remains 12 seconds.

Each cell shows promotions by the deadline and continuous delivery
from the earliest eligible decision, out of 100 cuts per row.

| Fallback | First probe | Original | Staggered | Gated |
| --- | --- | ---: | ---: | ---: |
| 3 s | 0 | 100 / 69 | 97 / 62 | 100 / 55 |
| 3 s | 500 ms | 100 / 41 | 99 / 10 | 100 / 28 |
| 6 s | 0 | 78 / 58 | 54 / 45 | 91 / 78 |
| 6 s | 500 ms | 74 / 57 | 61 / 49 | 58 / 42 |

At 6 s fallback the gated schedule sent 200 pairs per 100 cuts
instead of 700. With zero offset it gained 19 promotions and lost
six relative to the original. At 500 ms offset it gained one and
lost 17. Staggering reduced continuous delivery in every row. Keep
the original as the comparison baseline. Neither alternative improved
both phases consistently.

All schedules rejected single-peer promotion and the five-probe
zero-offset case at 6 s plus 1 µs. At 500 ms offset the full observed
traces matched the 6 s case. Replay rejects late or offline traffic
for unadmitted sequences and missing, repeated, mistimed or misdirected
staggered checks. These are simulator controls only.

### Testing the recovering gateway before moving ordinary replies

After the radio-only suite run
`python3 tests/mesh_restore.py build-ot-radio --sweep`. The
[failback experiment](tests/mesh_restore.hpp) starts with the combined
forwarding and mesh outage above. Confirm B’s promotion and finish
the 12-second probe sequence. Restore A’s lwIP routes. In Nexus only,
give the LAN host a second address on the same wired /64. A publishes
a temporary /128 external route for this address. Both peers selected
A for the test address and B for the ordinary address at the first
100 ms sample in every run.

For nine two-second rounds send four 1,280-byte IPv6 probes, alternating
peers every 500 ms. The first pair uses the ordinary address and enters
B. The second pair uses the test address and enters A. Validate actual
return selection, lwIP output and receipt by the simulated LAN host.
Inject losses on Ethernet after lwIP accepts the reply. A answers a
mesh ping in every round. Compare two decisions under identical loads.

* **Eager** lowers B at the end of the first round on mesh success.
* **Verified** lowers B after both test replies arrive in each of two
  consecutive rounds. If either pair is incomplete while A is primary,
  raise B again at the end of that round and restart confirmation.

On 24 December 2026 each row covered 100 seeds and both peer orders
per policy. Each policy sent 3,600 ordinary probes per row. Times
start after the 100 ms route setup and end when both ordinary replies
arrive in the first round of the final uninterrupted run via A.

| Ethernet replies dropped | Ordinary losses, eager | Ordinary losses, verified | Both via A, eager (ms) | Both via A, verified (ms) |
| --- | ---: | ---: | ---: | ---: |
| None | 0 | 0 | 2,650–2,690 | 4,648–4,676 |
| A for first 6 s | 800 | 0 | 6,648–6,676 | 10,650–10,681 |
| A for peer X only, first 6 s | 400 | 0 | 6,648–6,676 | 10,650–10,681 |
| Both gateways for first 6 s | 1,200 | 1,200 | 6,648–6,676 | 10,650–10,681 |
| A from 4 s until 10 s | 1,200 | 400 | 10,651–10,670 | 14,648–14,681 |
| A to ordinary address only, first 10 s | 1,600 | 400 | 10,651–10,670 | 10,650–10,673 |

All 3,600 test replies arrived in the address-specific fault case.
Checking ordinary receipts after the switch detected the failure and
limited losses to one round per trial. Both policies lost every reply
during the shared outage. The simulated observer has immediate host
feedback and the experiment supplies the ingress gateway. The timing
does not include host gateway discovery or physical reattachment.

All 2,400 runs removed the /128, checked its absence on all four
routers after 30 seconds, removed the test address and reconfirmed
ordinary forwarding via both ingress paths with B back at low.
The temporary advertisement and preference changes are confined to
the simulation.

### Counting delayed receipts at the failback decision

The physical collector records wired pairs every 30 seconds. Use
`python3 tools/soak_deadlines.py soak DIR --rounds N` on an existing
capture to count replies strictly later than 500, 1,000, 1,500 and
2,000 ms. Omit `--rounds` for all closed intervals. The diagnostic
validates the entire closed prefix, including any corroborated mesh
losses, before selecting the first N rounds. It checks the per-peer
and payload RTT summaries against the soak report. It cannot turn
a run with lost probes into a pass.

| Physical capture | Rounds | Payload | Replies | Over 500 ms | Over 1,000 ms | Maximum RTT (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 22 December | 1,160 | 8 | 2,320 | 2 | 2 | 1,034.992 |
| 22 December | 1,160 | 1,232 | 2,320 | 7 | 6 | 1,384.996 |
| 23 December | 2,910 | 8 | 5,820 | 0 | 0 | 66.047 |
| 23 December | 2,910 | 1,232 | 5,820 | 38 | 3 | 1,472.874 |

For the 23 December capture, 14 full-size replies to S3 probes and
24 to Waveshare probes exceeded 500 ms. The different physical traffic
schedule precludes inferring a rollback count from these observations.

Run `python3 tests/mesh_deadlines.py build-ot-radio --sweep` after the
radio-only suite. Both simulated policies decide at two-second round
boundaries. The original rule freezes each result after 500 ms.
The alternative also credits matching replies from the current round
that have arrived by its end. The four slots therefore have 2,000,
1,500, 1,000 and 500 ms available respectively. Neither rule changes
the send schedule. Sequence numbers keep late arrivals separate even
when another probe to the same peer is outstanding.

In the first round back on A, delay one Ethernet reply after lwIP
output to reproduce a chosen total RTT. These are synthetic delays.
The physical timestamps cannot identify where a packet waited.
Each row below covers 100 seeds in both peer orders per policy on
24 December 2026. Counts are rollbacks to B.

| Affected request | RTT (ms) | Frozen after 500 ms | Count through decision |
| --- | ---: | ---: | ---: |
| First ordinary | 1,472.874 | 200 | 0 |
| Second ordinary | 1,372.626 | 200 | 0 |
| First test address | 1,077.251 | 200 | 200 |
| Second ordinary | Dropped | 200 | 200 |

The first ordinary reply arrived after the second in the reordered
case. For the second ordinary request, both rules accepted 499,999
and 500,000 µs. Only the round rule accepted 500,001, 1,499,999 and
1,500,000 µs. Both rejected 1,500,001 µs for that decision. In a
separate control the first test reply arrived at 2,100 ms, after
the same slot in the next round had sent a request whose reply was
dropped. Neither rule credited that stale reply. Both required two
new complete test rounds before trying A again. All 4,400 runs
restored the route preferences and removed the temporary address
and route. No firmware timing changed.

#### Multiple replies near the same decision

The physical replay also counts pairs by ICMP sequence position
in `pairs_later_than_ms`, even when receipt order differs. In the
first 1,160 rounds of 22 December, three pairs had only the first
reply exceed 500 ms and six had only the second exceed it. For the
first 2,980 rounds of 23 December the counts were 17 and 21, all
with 1,232-byte payloads. None of the 8,280 pairs across both
captures had two replies over 500 ms. Each physical pair probed
one peer. The simulated round alternates between two peers.

The same `mesh_deadlines.py --sweep` experiment adds overlapping
faults on the simulated LAN. The scorer checks the sequence and
RTT of every affected reply, the two per-peer masks at 500 ms,
the four arrivals at the decision, and all nine routing decisions.
The policies must see identical evidence up to the first affected
decision. Each row covers 100 seeds in both peer orders per policy
on 24 December 2026. All 1,600 additional trials verified route
cleanup and ordinary forwarding after restoration. Times below
are relative to the start of that round.

| Synthetic arrivals or loss | Rollbacks at 500 ms | Rollbacks at decision |
| --- | ---: | ---: |
| Second ordinary at 1,250 ms, first at 1,472.874 ms | 200 | 0 |
| Second ordinary at 1,872.626 ms, same peer's test reply lost | 200 | 200 |
| Both ordinary and first test replies at 2,000 ms | 200 | 0 |
| First test reply moved to 2,000.001 ms, next matching probe lost | 200 | 200 |

In the mixed case the decision counted both ordinary replies but
still reverted to B because the test address failed. In the last
case neither policy credited the previous round's late reply to the
new probe. Both stayed on B for three rounds before returning to A.
These cases stress the decision logic. They do not establish that
simultaneous delays occurred on the bench.

### Paired full-size probes through recovery

The [two-peer baseline](#two-peer-host-baseline-before-a-handoff)
motivated a radio-only Nexus comparison with two three-packet trains
per phase. Run after building the radio-only stop-path target.

```sh
python3 -B tests/paired_mtu.py build-ot-radio --sweep
```

For each of 100 seeds, reverse the two peers' launch order and compare
5 ms, 68 ms and 3 s offsets. The first two place corresponding requests
in flight together. At 3 s the second train follows the first. Each
probe carries a 1280-byte IPv6 datagram. The harness chooses the wired
ingress, checks the peer's route at send and receipt, verifies the
returning gateway, checksum and payload, and requires lwIP output
within one second. It omits hardware transports and Mac route selection.

Start with both directions through A. Switch ingress to B while both
routes are medium. Then compare three actions at the same simulated
times. The first two lower A's Thread route and Ethernet RIO, wait
10 seconds and confirm both peers select B. One disables A's forwarding
and border routing, checks the withdrawal and starts the next train
100 ms after the stop. The other keeps A online at low preference.
The third leaves both preferences unchanged. Clear overrides and
re-enable A if necessary. After 60 seconds check both routes at medium
and send through A. Finally lower B's Thread route for 10 seconds,
test both directions through A and restore equal preferences.

| Action | Replies after restoring equal preferences | Replies after lowering B |
| --- | --- | --- |
| Lower A, stop and restart | 3600 via B | 3600 via A |
| Lower A, then roll back without stopping | 3600 via B | 3600 via A |
| Keep equal until the final check | 3600 via A | 3600 via A |

All 64,800 probes across 1,800 simulated runs passed. In the stop case
the maximum RTT during the survivor-only phase was 355.152 ms at
5 ms spacing and 347.232 ms at 68 ms spacing. Median increases over
the matched sequential controls were 142.552 ms and 88.784 ms.

A second replay checked the simulated IPv6 packets for each of the
64,800 requests and replies. For each sequence, compare the ingress
and return gateway, payload, addresses, send time and RTT with the
trial record. Run `python3 -B tests/paired_mtu_wire.py build-ot-radio`
for the negative controls. Across both peer orders and three offsets,
six synthetic mixed-return controls passed and 60 altered traces failed.
Swapping the two return gateways while preserving aggregate counts
was detected. These traces are generated by Nexus, separate from the
independent hardware taps required for physical acceptance.

In this topology the earlier preference change alone was sufficient
to retain B as the return gateway. A successful request through A
after restoration cannot establish bidirectional recovery. On the
bench, record each peer's return gateway separately using the tap and
counter windows. Preserve the original preferences after the trial.
The result makes no prediction about other topologies or later times.

### Matched stop and rollback controls

After the radio-only suite, run
`python3 tests/stop_controls.py build-ot-radio --sweep`. Each pair
matches the first nine probes and changes the action at sequence 9.
Across seeds 1–100 the simulation lost the following sequence 9 replies
for 56-byte datagrams. All other probes arrived, including every
1,280-byte datagram in the second sweep.

| First wired probe via survivor | Stop old gateway | Keep both forwarding |
| --- | ---: | ---: |
| 9, equal preference | 8 | 0 |
| 6, equal preference | 62 | 0 |
| 6, confirmed demotion | 0 | 0 after rollback |

Switching early populated the survivor's address cache before the stop.
Short requests then reached the peer in 0–2 ms versus 0–7 ms with a
simultaneous switch. These observations do not isolate the cache's effect.
In all 62 early losses the peer selected the departing gateway and the
reply reached it after forwarding stopped. Three successful probes via
the survivor therefore cannot establish return-path readiness. With
confirmed demotion, both lookup and reply used the survivor from sequence
6 through 9, including when we restored equal preference at 9.

Separately, run `python3 tests/demotion_controls.py build-ot-radio --sweep`
and repeat with `build-ot-return`. This Thread-only echo comparison
isolates the peer for five seconds and restores connectivity 100 ms
after the decision. It models sudden power loss without a wired path.
Both configurations produced the same counts over 100 seeds each.
Keeping both gateways up or rolling back delivered all 1,200 replies
per condition. Cutting power at equal preference lost four replies per
seed. Cutting after an unconfirmed demotion lost 353 replies, including
four in 74 seeds. Ten peers never observed low preference within 12 s.
Keep both paths available when confirmation times out. Neither simulation
establishes a safe hardware timeout.

#### Losing the alternate after cancellation

The [reverse comparison](tests/cancel_loss.py) starts with the peer
selecting the alternate after it learned the leader's low preference.
Isolate the peer for five seconds while the leader restores medium
preference. Both gateways agree on the new version before radio contact
resumes. Leave the peer free to exchange control traffic for the interval
below, then keep both gateways or power off the alternate. The leader
sends 12 echoes at 1 Hz using an address shared by both gateways.

Run `python3 tests/cancel_loss.py build-ot-radio --sweep` and repeat
with `build-ot-return`. On 24 December the radio-only and TREL-enabled
Nexus builds gave identical results over 100 matched seeds per interval.
Each row reports one configuration. All keep controls delivered 1,200
replies per interval. All peers still selected the alternate immediately
before the cut, including those that had learned the cancellation.

| Quiet interval | Peers with current Network Data | Missing replies after cut out of 1,200 | Misses per cut |
| ---: | ---: | ---: | ---: |
| 0 ms | 0 | 692 | 4–10 |
| 100 ms | 0 | 691 | 3–10 |
| 1 s | 6 | 633 | 3–10 |
| 5 s | 46 | 452 | 3–10 |
| 12 s | 98 | 400 | 4 |

Each cut produced four direct MAC retry expiries. Count missing echo
IDs independently. The peer can continue selecting an unreachable
medium route while its live alternative still appears low. Even when
both routes appear medium, clearing preferences does not force the
peer back to the leader. Keep both paths active during cancellation
and measure the peer's selected route and actual reply gateway before
any subsequent planned withdrawal. This simulation exercises Thread
route choice with a shared destination. It omits wired forwarding,
the firmware stop sequence and physical radio conditions.

The separate [four-board runner test](tests/handoff_trial.py) gives
Waveshare alone a stale view of MP10 while the S3 probes and P4 counters
pass the staged guard. The topology check cancels the handoff before
any stop, clears both overrides and completes both restoration probes.
This fault is injected into simulated console output.

#### Steering the alternate after cancellation

The same `cancel_loss.py --sweep` runs a second comparison. Halfway
through the five-second isolation, both gateways must agree that both
routes have returned to medium. Then the alternate advertises low
preference. Verify the new preferences on both gateways before restoring
radio contact. At the end of each quiet interval, count a peer as
confirmed only when its Network Data shows the leader at medium and
the alternate at low and its route lookup selects the leader.

Both Nexus configurations gave the following counts per 100 matched
seeds on 24 December. The last column compares each steered cut with
the equal-preference cut for the same seed. Each cut has 12 echoes.

| Quiet interval | Confirmed before cut | Missing at equal preference | Missing after steering | Seeds with fewer / same / more misses |
| ---: | ---: | ---: | ---: | ---: |
| 0 ms | 0 | 692 | 644 | 39 / 48 / 13 |
| 100 ms | 1 | 691 | 643 | 43 / 41 / 16 |
| 1 s | 7 | 633 | 553 | 48 / 36 / 16 |
| 5 s | 52 | 452 | 204 | 80 / 7 / 13 |
| 12 s | 97 | 400 | 5 | 100 / 0 / 0 |

All confirmed peers delivered every reply through the leader with
zero direct retry expiries. All five misses after 12 seconds came from
the three unconfirmed cuts. A fixed delay therefore leaves a risk even
in this topology. Steering also generates a second Network Data update,
which can change the timing of recovery when the peer is still stale.
The experiment does not isolate preference from that extra traffic.
For the physical campaign retain the independent wired probes, router
counters and all four route views before any planned stop. No firmware
preference or bench timer changed.

#### When a second peer reconnects late

Run `python3 tests/paired_return.py build-ot-radio --sweep` and repeat
with `build-ot-return`. The [four-node Nexus experiment](tests/paired_return.hpp)
adds a second router peer to the cancellation and steering sequence.
Both peers can talk directly to both gateways. The radio allowlists
exclude a direct link between peers. Both peers initially select the
alternate and miss the updates while isolated. Restore radio contact
for both together or delay the second peer by eight seconds.

In each matched seed, probe the first peer once per second or leave
both quiet before the decision. Record both route lookups and Network
Data versions, then either keep both gateways online or cut power to
the alternate. Send 12 echoes per peer at 1 Hz, staggering the peers
by 500 ms. Check the ID, endpoints, return gateway and timing for each
reply. Both configurations produced these counts per 100 seeds on
24 December. All controls with both gateways online delivered every
post-decision reply.

| Radio contact before decision, first / second | Peers with fresh routes, both quiet, first / second | Fresh routes while probing first, first / second | First peer fresh with four timely survivor replies | Of those, second peer stale |
| --- | ---: | ---: | ---: | ---: |
| 5 s / 5 s | 40 / 40 | 40 / 40 | 3 | 0 |
| 12 s / 12 s | 88 / 87 | 84 / 84 | 59 | 0 |
| 12 s / 4 s | 88 / 40 | 90 / 39 | 58 | 47 |

In all 47 delayed cases with four timely survivor replies and a stale
second peer, the first peer delivered 12/12 after the cut. The second
peer lost 315 of 564 replies in aggregate, including three runs with
no reply. Both peers delivered every reply in the other 11 qualifying
cases. In seed 14 both peers recorded four direct retry expiries, yet
one delivered 12/12 and the other 0/12. Use per-peer echo IDs for loss
counts. The retry counters include other direct transmissions.

These forced cuts test what can go wrong if a decision relies on one
peer. The physical staged runner already checks all four route views.
Keep that check even after sustained survivor traffic. The simulation
uses a shared Thread echo destination and omits the wired host, RIO
selection and firmware stop sequence.

#### Retrying after the delayed peer returns

The same paired sweep also cancels the first attempt in every delayed
run, including seeds where both peers had already recovered. It checks
the initial route selections, versions and probe streak against the
forced-cut control. Keep the alternate online, restore its medium
preference and sample every 100 ms for up to 30 seconds. Require a new
common version and medium routes on both gateways and both peers.
This establishes the baseline for a new trial.

Send three new 1,232-byte echo payloads per peer and verify equal
preferences again. Demote the alternate and send 14 new 8-byte probes
per peer at 1 Hz with a half-second offset. Each peer needs four
consecutive replies through the leader in its final four slots, a
current version and a route lookup selecting the leader. Check the
medium and low preferences across all four routers before cutting
power. The experiment uses a 500 ms observation slot per probe. A
separate control omits the final send to the second peer and checks
that the alternate stays online and both routes return to medium.

On 24 December, both radio-only and TREL-enabled Nexus builds observed
the restored baseline at the first 100 ms poll in all 100 seeds each.
Per configuration the guarded cuts delivered 2,400/2,400 replies,
including all 564 second-peer replies from the 47 cases that previously
lost 315. Leaving the alternate on also delivered all replies. Omitting
the last send cancelled all 100 cuts. The retry adds time, new Network
Data and traffic, so this comparison cannot isolate their individual
effects or establish a hardware deadline.

Separately, the [host runner regression](tests/handoff_trial.py) starts
a new staged pass on the same simulated fleet after the lagging
Waveshare cancellation. It carries forward nonzero P4 counters and
checks that the cancelled pass retains empty withdrawal receipts.
The new pass completed all 12 withdrawals and 432 small replies before
restoring MP10 and P4. These tests do not enable automatic hardware
retries. Keep failed passes separate and repeat physical preflight.

### Full-size probes and shutdown during a reply

The same sweep also sends 1,280-byte IPv6 datagrams with 1,232 bytes
of echo payload. The test checks every payload byte after reassembly
and reports peer receipt and return timing for sequence 9. In 100 seeds,
the full-size request through the survivor reached the peer 12–26 ms
after immediate stop. The short request reached it in 0–7 ms. Full-size
requests delivered through the survivor lost no replies at this offset.
Sending to the disabled gateway lost sequence 9 at both sizes on every
seed. Full-size probes alone would have missed the short return-path
failure.

In a second experiment, the survivor accepts sequence 9 while both
gateways still forward. The simulation checks for peer receipt every
millisecond and stops the departing router after request reassembly,
before either gateway receives the reply. Without steering, all 100
peer lookups selected the departing gateway. All 100 replies arrived
via the survivor 22–40 ms after peer receipt. With staged demotion,
the peer selected the survivor and the replies took 9–23 ms. An
observed lookup alone cannot identify the eventual return gateway.

With `python3 tests/stop_path.py build-ot-radio --sweep --offsets`,
stop forwarding 0–50 ms after accepting the full-size request in 5 ms
steps. Across 100 seeds per offset and path, all 83 losses in 3,300
trials occurred during the reply. The departing gateway rejected the
reply 80–5,080 µs after stopping. Results at the other offsets were clean.

| Stop after acceptance | Departing ingress | Survivor ingress | Staged |
| --- | ---: | ---: | ---: |
| 25 ms | 10 | 5 | 0 |
| 30 ms | 23 | 15 | 0 |
| 35 ms | 7 | 19 | 0 |
| 40 ms | 0 | 4 | 0 |

The tap report groups requests sent before withdrawal with no observed
reply under `withdrawal_ra.unanswered_before` by ingress. A reply
observed after withdrawal on either gateway excludes the request.
The [gateway trace](#trace-replies-rejected-on-the-departing-gateway)
can test that explanation independently on a future physical run.

Run `python3 tests/stop_wire.py build-ot-radio --sweep` for the 30 ms
case. In each of 300 simulated runs, both firmware traces matched the
captured output over all 24 full-size requests. The table follows
sequence 9 alone. Each row uses the same seeds 1–100.

| Sequence 9 request path | Reply via departing | Reply via survivor | Rejected at departing |
| --- | ---: | ---: | ---: |
| Departing | 36 | 41 | 23 |
| Survivor without steering | 16 | 69 | 15 |
| Survivor after staged demotion | 0 | 100 | 0 |

In 16 runs a survivor-bound request still returned over the departing
gateway. All 38 missing replies had a matching rejection on the
departing gateway and no observation on the survivor. These observations
require the two gateway traces and a complete simulated Ethernet tap.

Run `python3 tests/stop_wire.py build-ot-radio` after the radio-only
build. The test wraps the simulated IPv6 packets in synthetic Ethernet
headers and passes them to the tap reader without adjusting timestamps.
For seed 4 with a 1 ms lead, it detects the withdrawal before the
unanswered survivor request. In both in-flight tests the reply to
sequence 9 crosses the withdrawal. A request tied with the withdrawal
cannot establish ordering. A zero-duration echo is also rejected.
These controls exercise the evidence reader. They do not identify
the cause of a lost reply on hardware.

### Compare counter timing

Use `counter_timing` to compare the first increases after steering or
immediate withdrawal. A positive `request_minus_reply_s` means the
survivor first counted replies. Inspect `before_marker` for unrelated
traffic and check the intervals around each first increase. A same-poll
result leaves the packet order unknown. The bounds treat poll completion
as the sample time. They do not include serial query latency or identify
individual packets. Keep the paired-delta guard even after both counters
have increased once.

## Automatic routing during simulated leader loss

Run `tools/test-weight-recovery.sh` and repeat with `--board-timers`.
Both commands include the [automatic routing manager trial](tests/manager_loss.cpp).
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

The [lwIP test](tests/weight_wire.c) passes the complete IPv6 request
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

The [paired timing sweep](tests/manager_sweep.py) runs automatically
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

Follow the [physical replacement-leader procedure](docs/replacement-leader.md)
to verify fixed ingress and actual return paths. A CLI completion or
a change of gateway on Ethernet cannot establish CoAP acknowledgment
timing.

### Survivor Network ID timeout

On 24 December, both forms of `tools/test-weight-recovery.sh` ran a
Nexus comparison with the stock notifier. [The permanent loss
test](tests/manager_timeout.py) changes only B's local Network ID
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

[The temporary isolation test](tests/manager_isolation.py) keeps A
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
in one simulated millisecond. [The guard](tests/manager_isolation.hpp)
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

On 24 December the [Nexus transit test](tests/manager_transit.py)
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

On 24 December the [Nexus return test](tests/manager_return.py) kept
B active throughout the 45-second isolation and reunion. As above, A
used B's prefix on return and only B used a 30-second Network ID timeout.
The [harness](tests/manager_return.hpp) paused A in the child role and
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

The [host retry test](tests/manager_retry.py) starts from the checked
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

The [withdrawal comparison](tests/manager_withdraw.py) uses the same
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

[The payload comparison](tests/withdraw_payload.py) repeats immediate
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

[The transmit comparison](tests/withdraw_tx.py) repeats the adaptive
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

[The matched wait experiment](tests/withdraw_wait.py) starts with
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

The [runner](tests/withdraw_wait.py) compares the same primary IDs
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

The [four-node simulation](tests/withdraw_four.py) creates another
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

The [second isolation test](tests/manager_second.py) continues the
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
[harness](tests/manager_second.hpp) checks matching observations up to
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

The [local observer](tests/manager_silence.hpp) has no access to the
radio cut schedule, A's role or the peer's observations. Starting in
the preceding handoff, it samples B every 100 ms. Tracking requires
B to be a leader with its routing manager disabled and no children.
Losing eligibility, changing partition or seeing the counter decrease
resets the baseline. The first increase in the MAC data frame counter
after a long enough quiet interval triggers at most one simulated
Thread interface cycle. The passive control only logs that decision.
The [comparison](tests/manager_silence.py) replays the counter changes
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

On 24 December the [paired experiment](tests/manager_contact.py) repeated
four gaps with seeds 1–100 for both profiles. At withdrawal B uses its own
Network Data to identify the unique other publisher of the shared OMR and
checks its medium ULA route. B remembers the direct neighbor's extended
address locally, without logging it. In the passive controls, from reunion
through 500 ms after the silence trigger, the pinned neighbor's frame
counters advanced on a continuous usable link in just two runs, both at
119 s. A new locator, lost neighbor or counter decrease resets the baseline.

A [separate Nexus executable](tests/manager_contact.cmake) observes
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

On 24 December, [the same Nexus comparison](tests/manager_contact.py)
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

On 24 December, [the Nexus replay](tests/manager_scan.py) compared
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
routes. The [initial advertisement gate](main/infra.c) now requests
one nonblocking worker sample per manager lifetime when the previous
on-link prefix was missing and both favored /64s are available. That
attempt still refuses the advertisement. Only a subsequent evaluation
can approve it after the usual checks. Host tests exercised both roles,
missing prefixes, changed partition, a full queue and tentative address
handling. All four Backbone TMF profiles built and verified locally.
Actual recovery time on these builds remains unmeasured.

### Pausing a returning gateway in the child role

A separate no-traffic comparison applies
[`lab_role_allowed`](main/eligibility.h) every simulated millisecond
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

On 24 December the [renumbering sweep](tests/manager_renumber.py)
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

The [experimental hold](tests/manager_renumber.hpp) uses the firmware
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
Ethernet reachability. The [physical procedure](docs/renumbering.md)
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

The [optional timing regression](tests/manager_own_timing.py) repeats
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

On 24 December, [the paired sweep](tests/manager_renumber.py) counted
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

The [lwIP queue](main/forward.c) cancels its remaining batch at the
absolute deadline before admitting the next probe. With the five-second
limit and a five-second delay, ten packets aged out during admission
and fifteen were cancelled at the deadline. All 125 subsequent requests
reached the peer and received timely replies. With the three-second
limit, fifteen packets were cancelled and none aged out earlier.
A separate [burst check](tests/weight_wire_checks.c) filled all four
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

On 24 December, [the timing sweep](tests/relay_timing.py) compared the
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

On 24 December, [the stream experiment](tests/relay_stream.py) used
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

The same [stream sweep](tests/relay_stream.py) also runs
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
[the handoff collector](tools/handoff_trial.py) compares the opening
health samples across attempts. In a synthetic retry, changing only
P4's boot ID stopped the comparison before steering or withdrawal.
An independent pass with a new baseline completed all 12 withdrawals.
That fresh pass makes no claim about continuity with the cancelled
attempt. Require boot IDs for evidence of same-boot recovery.

### Fragmented replies during reverse handoff

On 24 December, [the paired stream sweep](tests/relay_stream.py) repeated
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
[paired Nexus runs](tests/relay_duration.py) kept the first handoff at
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
See [delayed advertisements](#delayed-advertisements-during-recovery)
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
Use [local timing](docs/health.md#local-advertisement-and-route-timing)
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

The 24 December [first RIO sweep](tests/first_rio.py) now runs 28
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

## Unattended development queue

Work on `failover/return-path-recovery`. Keep simulation, retained bench
evidence and live tests distinct. For each item record the observed route,
role, lost replies and retry deltas. Add a negative control and keep
passing assertions for the existing cases.

1. Leader-loss control implemented in Nexus. With the replacement as
   leader, restoring medium preference locally after five misses left
   the peer selecting the dead router for 124 additional samples. Both
   nodes became leaders of different partitions for two no-route samples.
   Probe 132 received the first reply after the survivor rejoined as a
   child with a new locator. This is a simulated 1 Hz run. It does not
   demonstrate recovery of the firmware's router-only forwarding policy.
   The survivor promoted to router 226.793 simulated seconds after loss.
   At promotion the peer still selected the child locator. One millisecond
   later the peer had no route. After another millisecond it selected
   the router locator. Probe 228 succeeded without an additional retry
   expiry. A 1 Hz ping alone would have missed that gap. Next compare
   this timing with the firmware's router qualification and forwarding.

   The matched radio-only Nexus control raised the survivor's local
   leader weight from 65 to 66 immediately before the cut. It became
   leader at 128.754 s. Restoring its local setting to 65 left the new
   partition weight at 66. The peer joined as a child at 130.070 s,
   but the medium route first appeared locally at 167.273 s.
   The peer selected it 3 ms later. The first reply came on probe 169
   after 124 stale selections and 39 no-route samples following the
   five initial misses. Both runs counted seven peer retry expiries.
   These deterministic results isolate the weight setting. The probes
   terminate on a Thread node and the fixture publishes routes directly.
   Neither the 132 nor 169 result establishes wired recovery time.

   Run `tools/test-weight-recovery.sh` with the pinned SDK to repeat the
   radio-only comparison with the default deterministic seed. At election,
   calling `otBorderRouterRegister()` returned success but produced the same
   timings as the stock run. The notifier was still waiting for the
   previous Server Data transaction. Its destination is the Leader ALOC,
   so the experiment records which leader held that role at submission.

   A separate Nexus target builds a modified copy of the notifier under
   the build directory. On becoming leader of a different partition the
   selected gateway cancels its pending Network Data request from the
   old election. The medium route appeared at 128.754 s and the peer
   selected it at 130.070 s. Two no-route samples and eight further misses
   with a selected route preceded the first reply on probe 140. Probe
   numbers start at one at the instant of loss. The reduction from 169
   to 140 is 29 seconds under this traffic pattern. The equal-weight
   control remained unchanged. The SDK and firmware do not include
   this experimental cancellation. Cancellation cannot recall packets
   already sent or queued.

   The remaining delay involved an address query started before the
   peer rejoined. Repeat with `tools/test-weight-recovery.sh --board-timers`
   to set the Nexus query timeout and initial retry delay to the board
   settings (3 s and 15 s). The standard Nexus values are 6 s and 4 s.
   Both use a 120 s maximum. These are simulations in both configurations.

   | Intervention | Nexus first reply, ID and arrival | Board timers first reply, ID and arrival |
   | --- | --- | --- |
   | Stock | 169 at 168.002 s | 169 at 168.002 s |
   | Public registration call at election | 169 at 168.002 s | 169 at 168.002 s |
   | Cancel outstanding notification | 140 at 139.001 s | 148 at 147.005 s |
   | Cancel and restart the pending address query | 130 at 130.157 s | 130 at 130.157 s |

   The last trial calls the firmware's `lab_restart_queries` once at
   130.154 s after verifying the peer has rejoined, selected the route
   and is the sole pending target. This models a poll 1.4 seconds after
   election. It does not run the firmware eligibility checks. Queued probes
   130 and 131 both returned within 5 ms of that call. Per-ID timestamps
   distinguish those delayed replies from fresh requests. The harness
   checks six consecutive replies without duplicates. All four variants
   recorded seven peer direct retry expiries, which include control traffic.

   Four additional variants use actual OpenThread state callbacks and
   the firmware neighbor, partition and resolver retry checks. The
   gateway qualifies for three seconds on the lab network before the
   cut. Its dataset bytes and extended PAN ID survive election. A queued
   wake and 100 ms polls detect the returning child at 130.154 s. The
   fixture assumes a working LAN and uses the local OMR entry visible
   in Thread Network Data as a substitute for a routing manager.
   A manager can favor a prefix before it appears in Network Data.

   | Query eligibility | Attempts | Nexus first arrival | Board timers first arrival |
   | --- | ---: | ---: | ---: |
   | Stock notifier, OMR visible after deadline | 0 | 168.002 s | 168.002 s |
   | Experimental notifier, first eligible poll | 1 | 130.157 s | 130.157 s |
   | Experimental notifier, delayed until election + 4.9 s | 1 | 133.661 s | 134.001 s |
   | Experimental notifier, delayed until election + 5 s | 0 | 139.001 s | 147.005 s |

   The deadline is exclusive. With 4.9 s of delay, Nexus retained probe
   130 while the board timers allowed the queued packets to expire and
   probe 135 was the first to return. These probes enter OpenThread
   directly. Withholding permission to retry does not model a lost cable
   or establish wired packet retention. The bench still needs a wired
   trial of the actual eligibility window. A separate lwIP run held probes
   130 and 131 for 1,154 and 154 ms and received both replies at 130.156 s
   without a query restart. See the [automatic routing trial](#automatic-routing-during-simulated-leader-loss)
   for a comparison without direct prefix publication.

2. In the four-node Nexus relay test, the peer used the same MAC hop
   before and after switching border routers. All four direct retry
   expiries occurred at the relay. The peer counted zero. Replies resumed
   on probe six at 1 Hz and probe eight at 4 Hz. Losing the alternate
   router cost no replies. In the direct topology ten idle seconds did
   not prevent four lost probes. In the asymmetric simulation,
   restore one direction at probe three and both directions at probe
   five. Restoring relay-to-router data first delivered 7/10 replies,
   including probes three and four despite missing acknowledgments.
   Restoring the opposite direction first delivered 5/10. Both cases
   lost probe five and switched to the alternate for probes six and
   seven. Restoring both directions at probe three delivered 8/10.
   Record relay counters alongside peer counters on indirect paths.
3. The delayed demotion Nexus regression isolates a peer for five
   seconds while the leader publishes low preference. Both gateways
   see the update. The peer still selects the original route at medium
   preference. Powering down that leader at timeout loses four replies
   and causes four retry expiries. Probe five succeeds. Restoring medium
   preference and retaining both gateways delivers 12/12 with zero
   expiries. The first reply arrives at the original gateway and the
   rest arrive at the alternate. The simulation uses a shared echo
   destination and does not execute the firmware stop sequence. The
   [offline cancellation replay](#replay-a-cancelled-demotion) checks
   ordered clears and fresh forwarding evidence for all 12 directed
   pairs with synthetic inputs. Physical cancellation remains open.
4. The offline `python3 tools/maintenance.py TRIAL.json` checker now
   tests steering evidence for all twelve directed pairs across S3,
   Waveshare, MP10 and P4. See `--help` and `tests/maintenance.py` for
   the sample schema. It checks observed peer choice, both route
   preferences, host gateway, stable identities and matched probe
   intervals. A pass cannot predict subsequent leader loss or authorize
   live shutdown. It requires quiet counters between preflight and
   steering confirmation. For continuous probes use the replay below.
5. In the [paired SRP measurements](docs/srp.md#nexus-measurements)
   on 23 December, a silent cut added a median 136.9 simulated seconds
   before replacement selection versus planned withdrawal. This held
   for 100 paired seeds each with TREL enabled and radio only. The
   client remained leader throughout. On the bench record old server
   removal, new selection, registration and fresh browse separately.
   A slow first browse alone cannot identify which stage stalled.
   The [lease comparison](docs/srp.md#shorter-renewal-intervals-during-silent-loss)
   repeated silent loss at three points in the renewal cycle. The stock
   client recovered sooner with a 60 s lease in all 100 pairs at each of
   two timings but only 36 of 100 at the third. At a 315 s cut, the old
   endpoint remained for at least 90 s after outbound quality first
   reached zero. Keep the standard grant on the bench. Record time since
   the previous renewal when comparing trials with different cut times.
6. Use the [matched simulations](#matched-stop-and-rollback-controls)
   to guide supervised bench comparisons of immediate stop, unchanged
   equal preference and rollback before proposing firmware changes.

Run `tools/test-return-path.sh` for Nexus changes, the corresponding
Python tests for replay changes, then `tools/test.sh` before checkpointing.
Use the pinned SDK bundle with `tools/lab-env.sh`. Keep private traces
and generated outputs out of commits. The current S3 image contains
the new identity line. A fresh qualification of the final candidate is
needed before paired hardware preflight.
