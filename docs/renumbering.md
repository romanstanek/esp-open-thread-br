# Physical OMR renumbering and route expiry

Use this procedure to test a change between two automatically selected
off-mesh-routable (OMR) /64s. A previous [dual-router trial](../README.md#dual-border-router-failover)
returned three replies from a deprecated address. The open questions are when
the new preferred address becomes reachable, when the old address and route
disappear, and whether stale forwarding continues. Record these separately.

## Prepare an isolated bench

Use an idle bench outside any soak. Connect a Mac and two OpenBR routers to
an isolated switch. Leave the Mac connected throughout. Use a third device
as a Thread echo peer with Ethernet forwarding off. Start with an already
commissioned lab partition, verified private backups and known automatic OMR
settings on both routers. Leave saved boot profiles, datasets, RIO and
external route preferences unchanged. Do not add static routes or flush caches.

Follow the [automatic route test](../README.md#automatic-route-test) to
attach all three devices and run `lab auto` on both gateways. On **each
gateway** save timestamped console output privately before the fault, at
each transition, and after recovery.

```text
lab boot
lab status
lab health
ot br omrconfig
ot br omrprefix local
ot br omrprefix favored
ot br onlinkprefix favored
ot br rioprf
ot br routeprf
ot netdata show
```

Require matching partition, distinct router locators, verified ELF identities,
healthy radios and `routes ready` on both. Both OMR configurations must be
automatic. Choose A as the router whose **local** OMR is currently favored
on both. Set OLD to A's local prefix and NEW to B's distinct local prefix.
If there is no unique match, stop and document the topology. Identical
local prefixes only exercise stable-address handoff. Check that no other
router publishes either prefix.

On the peer save `ot state`, `ot partitionid`, `ot netdata show` and
`ot ipaddr -v`. On the patched C6 also save `ot ip print` to check lwIP's
copy. Identify a preferred peer address under OLD. Never substitute a
gateway's own address, a locator or a mesh-local address.

## Capture both routes on the Mac

Use an interactive Bash shell at the repository root with capture permission. Use a new private
directory per trial. Choose the actual Ethernet interface, and enter network
addresses with /64 and no host bits. The example duration is one hour.
Allow enough time for discovery, the full peer deprecation period and at
least ten seconds beyond the last finite OLD Route Information Option (RIO)
deadline. Repeat with a longer duration if any transition remains unobserved.

```bash
umask 077
mkdir -p private
RUN=$(mktemp -d private/renumber.XXXXXX) || exit 1
read -r -p 'Ethernet interface: ' IFACE
read -r -p 'OLD /64: ' OLD
read -r -p 'NEW /64: ' NEW
read -r -p 'Preferred peer address under OLD: ' OLD_PEER
SPAN=3600
mark() { printf '%s %s\n' "$(date -u +%s)" "$1" >> "$RUN/events.txt"; }
ifconfig "$IFACE" > "$RUN/before.ifconfig"
route -n get -inet6 "$OLD_PEER" > "$RUN/before.route"
tcpdump -p -i "$IFACE" -y EN10MB -s 0 -U -w "$RUN/lan.pcap" \
  'icmp6 and (ip6[40] == 134 or ip6[40] == 128 or ip6[40] == 129)' \
  2> "$RUN/capture.log" &
CAP_PID=$!
```

Confirm `capture.log` shows the capture is listening. Use classic Ethernet
pcap on the Mac's own untagged interface. The filter assumes direct ICMPv6.
For [wire replay](#replay-wired-echoes), also start an independent Ethernet
tap on the Mac's link before the first ping. Keep the Mac awake and its
clock stable. In the **same shell**, start the
paired sampler. It uses one route-table snapshot for both prefixes. The
second file must not already exist.

```bash
caffeinate -i python3 tools/route-expiry.py observe "$OLD" \
  --also "$NEW" "$RUN/new.jsonl" --interface "$IFACE" --seconds "$SPAN" \
  > "$RUN/old.jsonl" 2> "$RUN/observe.log" &
OBS_PID=$!
mark baseline
ping6 --apple-time -n -B "$IFACE" -c 5 -s 1232 "$OLD_PEER" > "$RUN/before.ping" 2>&1
tcpdump -nn -tt -vv -r "$RUN/lan.pcap" 'icmp6 and ip6[40] == 134' > "$RUN/baseline.ra"
```

Before proceeding, check both JSONL files are growing and inspect the private files. Require five replies, a
matching explicit OLD route on the wired interface, and fresh positive OLD
RIOs from every observed OLD gateway **after sampling began**. Wait and
repeat the offline tcpdump read if necessary. Record whether NEW is already
present. Preserve the Mac's selected source address from each PING6 header.

## Exercise the transition

```bash
ping6 --apple-time -n -B "$IFACE" -i 1 -s 8 "$OLD_PEER" > "$RUN/old.ping" 2>&1 &
OLD_PID=$!
```

1. Start the OLD probe above. Confirm steady replies and increasing gateway
   counters. Run `mark withdraw-A` immediately before issuing `lab stop` on A
   with its Ethernet cable still attached. Record the console completion
   time with `mark stopped-A`. Keep B and the peer running. This is a
   connected withdrawal trial.
2. Poll the gateway and peer commands above during the change, including
   `lab stats` on both gateways. Timestamp observations on the Mac. Record
   the last OLD publisher, first favored NEW prefix, first NEW RIO and
   explicit route, and the peer's old deprecated and new preferred address
   states. Confirm B reports NEW in `routes ready`. Record Ethernet prefix
   and source changes independently. A reply via a retained old source can
   differ from a fresh socket's result.
3. As soon as the peer shows a preferred NEW address, run the second block.
   Read the actual address from the peer. Keep sampling until the old
   address is absent and the old route is gone. Repeat the peer checks
   through removal. If OLD remains advertised, record its publisher and
   lifetime. A refreshed route has a new deadline.

```bash
read -r -p 'Preferred peer address under NEW: ' NEW_PEER
mark new-preferred
ifconfig "$IFACE" > "$RUN/new.ifconfig"
route -n get -inet6 "$NEW_PEER" > "$RUN/new.route"
ping6 --apple-time -n -B "$IFACE" -i 1 -s 8 "$NEW_PEER" > "$RUN/new.ping" 2>&1 &
NEW_PID=$!
ping6 --apple-time -n -B "$IFACE" -c 5 -s 1232 "$NEW_PEER" > "$RUN/new-full.ping" 2>&1
```

Record failed sends and early process exits. Once OLD is absent, take
fresh route and probe observations to distinguish a cached socket from
current policy. Check for a covering default or a more-specific host route.
Use the following only on the isolated link. If routing would leave the
bench, omit the OLD probe and classify that control as unverified.

```bash
mark final-check
netstat -rn -f inet6 > "$RUN/final.routes"
route -n get -inet6 "$OLD_PEER" > "$RUN/old-final.route" 2>&1
ping6 --apple-time -n -B "$IFACE" -c 3 -s 8 "$OLD_PEER" > "$RUN/old-final.ping" 2>&1
ping6 --apple-time -n -B "$IFACE" -c 5 -s 8 "$NEW_PEER" > "$RUN/new-final.ping" 2>&1
ping6 --apple-time -n -B "$IFACE" -c 5 -s 1232 "$NEW_PEER" > "$RUN/new-final-full.ping" 2>&1
```

## Close and replay

Run `jobs -l` first. Omit any signal to an already exited probe, and skip
commands for jobs that never started. Wait for the sampler to finish before stopping
the capture. Check the sampler exit status and tcpdump's drop count. Save
each report privately because the output includes next hops.

```bash
kill -INT "$OLD_PID" "$NEW_PID"
wait "$OLD_PID"
wait "$NEW_PID"
wait "$OBS_PID"
printf 'sampler exit %s\n' "$?"
kill -INT "$CAP_PID"
wait "$CAP_PID"
tcpdump -nn -tt -vv -r "$RUN/lan.pcap" > "$RUN/lan.txt"
python3 tools/route-expiry.py paired "$RUN/old.jsonl" "$RUN/new.jsonl" \
  > "$RUN/paired.report" 2>&1
printf 'paired report exit %s\n' "$?"
for side in old new; do
  python3 tools/route-expiry.py report "$RUN/$side.jsonl" "$RUN/lan.pcap" \
    > "$RUN/$side.report" 2>&1
  printf '%s report exit %s\n' "$side" "$?"
done
```

The paired report requires consecutive sample numbers from zero,
matching timestamps and interfaces, an OLD-only
baseline and a NEW-only finish. It permits overlap and a switch between
adjacent snapshots. Exit 2 flags incomplete or interrupted transitions,
including a snapshot with neither route. Exit 0 describes sampled presence
only. A short outage between snapshots can go undetected. The sampler
timestamps each snapshot when netstat returns.
Use the absolute timestamps in the paired JSONL files and packet capture.
Report the interval between the last absent and first present sample for
NEW, and the reverse for OLD. Count unanswered sequences, late replies,
longest reply gap and first successful NEW reply. Match echo identifiers
and sequences in the capture. `--apple-time` records receipt time, and the
two probe streams start at different times. Report the delay before NEW
probing started separately. A gap between streams alone cannot measure
packet loss. Compare request and reply deltas on both routers for each
window. Totals can include other traffic and asymmetric forwarding.

### Replay wired echoes

Use a separate, clock-synchronized tap to see final transmit checksums
after offload. Keep the original Mac capture for advertisements. Save
complete classic Ethernet frames without FCS in `tap.pcap`, from before
the first probe through the last reply. Filter to direct ICMPv6 echo
requests and replies on one VLAN stack. For an untagged link use
`icmp6 and (ip6[40] == 128 or ip6[40] == 129)`. Check capture drops and
clock skew before comparing the two timelines. Supply the Ethernet MACs
in host, A, B order and the unscoped link-local addresses from A and B.

```bash
python3 tools/renumber_wire.py "$RUN/tap.pcap" "$RUN/old.jsonl" "$RUN/new.jsonl" \
  "$OLD_PEER" "$NEW_PEER" --macs "$HOST_MAC" "$A_MAC" "$B_MAC" \
  --routers "$A_LL" "$B_LL" > "$RUN/wire.json"
```

Each stream groups one peer, source address and echo identifier. Use a
fresh identifier per socket and consecutive sequences starting at zero.
Source and /64 numbers are local to this report. `BA` means the request
went to B and the reply came from A. A dash means no matching reply.
Late replies took at least one second. Compare against the ping logs for
local send failures, missing trailing packets and actual host delivery.

NEW timing uses requests within the sampling window and their replies
through the final sample. A negative send offset means probing started
before the first sampled NEW route. The interval from first send to first
reply can span different probes. Counts via B require both Ethernet
directions through B and B in the snapshots strictly bracketing the send.
`new_only_round_trips_via_b` further requires a send after the first OLD
absence. Distinguish OLD replies already in flight at that observation
from round trips started afterward. Treat timing differences within clock
uncertainty as inconclusive. Exit zero means replay succeeded.

### Evaluate the trial

A renumbering pass requires independent evidence of the OLD-to-NEW prefix
change, the new preferred peer address, an explicit NEW route, successful
small and full-size probes through B, and eventual removal of the old
address and route without manual repair. Require no new route update
failures. Record any remaining old reachability and investigate the path.
Loss of a host route alone cannot prove the gateway rejects old traffic.
Keep missing samples, ambiguous paths and incomplete deprecation windows
inconclusive.

For a separate application trial, [move two already commissioned lights](matter-controller.md#move-both-commissioned-lights-to-a-new-thread-prefix)
after recording the original pairing and control evidence. Preserve the
old controller binding until both preferred addresses have changed.
Keep those command captures separate from the route trial. Successful
Matter control does not establish OLD route expiry, and successful
echoes do not establish retained Matter subscriptions.

## Silent power loss of the OLD publisher

Repeat the paired capture in a fresh directory with an independent Thread
leader. A connected `lab stop` lets A withdraw on both links. Pulling only
Ethernet leaves A able to update Thread Network Data. For this trial keep
Ethernet connected and remove power from **both A and its radio**. Exclude
USB back-power. Leave B, the leader, peer, switch and Mac up.

Before the cut, poll the leader with `ot state`, `ot partitionid`,
`ot router table` and `ot netdata show`. Require A's recorded RLOC16 to
have Link 1, positive LQ In and LQ Out and own the only OLD entry under Prefixes,
with NEW absent. Confirm B also has a direct usable link to A.
Map both Ethernet next hops to their routers and capture a fresh positive
OLD RIO from each. Start the OLD probes. Use `mark cut-begin` and
`mark cut-end` around the
physical cut **instead of** issuing `lab stop`. Check the capture for any
withdrawal from A. Reject a silent-loss claim if A withdrew or kept sending.

Repeat the leader polls and B's `ot router table` about once per second. Timestamp each request and
completed reply on the Mac. Bracket each change between the last contrary
and first confirming poll, allowing for the cut window. Record separately
when LQ Out first reaches 0 on each neighbor, when A's Link becomes 0 on
the leader, when its router ID disappears, when OLD leaves Network Data
and when NEW appears under B's RLOC16. Link may remain 1 right up to ID
release. Record that case separately. A missing or incomplete reply proves
nothing. If the leader or partition changes, report an election trial
separately. Record B's favored prefix, peer SLAAC changes and NEW probes
as above. Require OLD to stay absent from Network Data while A is off.

Keep A off through the last OLD RIO deadline plus ten seconds. B's
zero-lifetime RIO cannot cancel A's outstanding lifetime. Track deadlines
per advertiser even if the expiry report flags an explicit withdrawal.
Finish the capture before restoring power. Check A's original boot mode
and observe reattachment before any manual recovery.

### Optional strict replay of a silent cut

Use the Mac's `lan.pcap` and both route timelines from the same run.
Supply each router's Ethernet MAC and unscoped link-local address in A,
B order, plus the Mac's wired interface address as `HOST_MAC`. Check
capture drops separately.

```bash
python3 tools/renumber_cut.py "$RUN/lan.pcap" "$RUN/old.jsonl" "$RUN/new.jsonl" "$RUN/events.txt" \
  --old-peer "$OLD_PEER" --new-peer "$NEW_PEER" \
  --macs "$A_MAC" "$B_MAC" --routers "$A_LL" "$B_LL" --host-mac "$HOST_MAC" > "$RUN/cut.json"
printf 'cut replay exit %s\n' "$?"
```

Keep exactly five markers in `events.txt` in this order. Record `baseline`,
`cut-begin`, `cut-end`, `new-preferred` and `final-check`.
The shell records whole Unix seconds, so the cut window starts at
`cut-begin` and extends up to but excludes `cut-end` plus one second.
The JSON reports timing offsets in nanoseconds from `cut-begin`. The
exact power-loss instant remains unknown within that window.

For both the cut and return replays, supply both unscoped peer addresses
and require `peer_routes_checked=true`. A captured positive /65 through
/128 RIO covering either peer can override the sampled /64. Replay rejects
such advertisements from the first sample through the end of capture,
including a route still live at the first sample. Before that sample,
expiry or an all-nodes withdrawal by the same advertiser for the same
route clears the conflict. Unicast updates cannot shorten a prior
deadline because the host MAC alone cannot verify the IPv6 destination.
Other peers' routes outside the two measured addresses
do not interfere. The check covers all-nodes and host-directed RAs in
the capture. It cannot exclude advertisements before capture began,
static routes or redirects. Retain the separate host route checks.
For historical prefix-only replay omit both arguments. The result then
reports `peer_routes_checked=false`.

Replay requires an uninterrupted paired transition from OLD only to
NEW only. During sampling and before the cut window, both A and B must
send fresh positive OLD RIOs that remain valid through the window.
After the window, no captured frame may come from A. B must advertise
NEW and send a zero-lifetime OLD RIO without subsequently advertising
a positive OLD lifetime. Calculate A's deadline by adding its advertised
lifetime to the time of its final positive OLD RIO. Compare that deadline
with the time of B's first zero-lifetime OLD RIO. Keep recording until
**both** a captured frame and a paired route sample occur at least ten
seconds after the later of the two.

The first B withdrawal cannot extend a positive B route that expired
earlier. Repeated zeros leave the original withdrawal time unchanged.
The `last_old_by_gateway_ns` brackets cover only gateways actually
observed on the Mac. A missing entry does not prove that a router was
never used.

Exit 0 means the sampled transition completed without a stale route.
Exit 1 flags a route still present more than three seconds past its
advertiser's deadline. Exit 2 means the evidence is incomplete or invalid.
The replay cannot establish natural expiry, packet delivery or route
continuity between samples.

### Replay the simulated advertisements through A’s deadline

After building the Nexus targets with `tools/test-return-path.sh`
and its `--radio-only` variant, repeat the full sweep with

```bash
python3 tests/renumber_cut_nexus.py build-ot-return/openbr-renumber --trel --seeds 100
python3 tests/renumber_cut_nexus.py build-ot-radio/openbr-renumber --seeds 100
```

Each process captures the simulator's Ethernet frames in a temporary
directory. Replay checks A's remaining lifetime, B's first NEW RIO,
the first short OLD lifetime and the first OLD zero against the Nexus
routing manager observations. The independent Thread leader probes
the sleepy child's retired address, its preferred replacement and B's
NEW address after an advertisement more than ten seconds beyond A's
deadline. The old address must stay silent for ten seconds. Both NEW
addresses must answer. This uses distinct configured OMRs and a
simulated network. It supplies no Darwin route samples.

On 24 December 2026, Nexus replay checked the actual OLD and NEW
addresses assigned to the simulated child for more-specific routes.
All 200 silent cuts passed across 100 seeds each with radio alone
and with TREL. Another 400 runs checked the full capture through
power return, using both startup policies on each transport. All
passed. Automatic recovery converged in 22.6–142.4 seconds with
radio alone and 22.9–140.7 seconds with TREL. High preference
converged in 25.2–146.3 and 25.2–145.2 seconds respectively.
These times measure Thread publication, favored prefixes and child
address readiness after simulated power return. A's first Ethernet
route advertisement can arrive later.

### Capture automatic power return on the physical bench

Finish the silent-cut recording with A still off. Keep its files untouched.
Use this trial when both managers were automatic and A's saved startup
mode already enables routing. Keep B, the leader, peer and Mac running.
Reuse the verified interface, prefixes, NEW peer address and Ethernet
identities from the cut. In the same Bash shell start a separate capture.

```bash
umask 077
RETURN_RUN=$(mktemp -d private/return.XXXXXX) || exit 1
return_mark() { printf '%s %s\n' "$(date -u +%s)" "$1" >> "$RETURN_RUN/events.txt"; }
tcpdump -p -i "$IFACE" -y EN10MB -s 0 -U -w "$RETURN_RUN/lan.pcap" \
  'icmp6 and (ip6[40] == 134 or ip6[40] == 128 or ip6[40] == 129)' \
  2> "$RETURN_RUN/capture.log" &
RETURN_CAP_PID=$!
```

Confirm tcpdump is listening. Verify a reply through B before starting
the fresh 15-minute sampler so the capture covers the first snapshot.

```bash
ping6 --apple-time -n -B "$IFACE" -c 1 -s 8 "$NEW_PEER" > "$RETURN_RUN/before.ping" 2>&1
```

Check `before.ping` for the expected reply, then start the sampler.

```bash
caffeinate -i python3 tools/route-expiry.py observe "$OLD" \
  --also "$NEW" "$RETURN_RUN/new.jsonl" --interface "$IFACE" --seconds 900 \
  > "$RETURN_RUN/old.jsonl" 2> "$RETURN_RUN/observe.log" &
RETURN_OBS_PID=$!
```

Once both files are growing, run `return_mark baseline`. Verify OLD is
absent and NEW is present via B. Wait for a fresh positive NEW RIO from
B during sampling and a subsequent table snapshot. Inspect the capture
with `tcpdump -nn -tt -vv -r "$RETURN_RUN/lan.pcap" 'icmp6 and ip6[40] == 134'`.
Run `return_mark power-begin` immediately before restoring power to A and
its radio, then `return_mark power-end` immediately afterward. Leave A to
reattach without manual intervention.

Wait for both A and B to advertise NEW after the power window and for
at least eleven more seconds of paired samples after both advertisements
to allow for whole-second timestamps.
Confirm the original partition, both gateways' ready routes and the peer's
preferred NEW address. While sampling continues, record the fourth and
last marker. After sampling finishes, send five full-size probes to check
delivery and establish capture coverage through the last route snapshot.

```bash
return_mark final-check
wait "$RETURN_OBS_PID"
printf 'return sampler exit %s\n' "$?"
ping6 --apple-time -n -B "$IFACE" -c 5 -s 1232 "$NEW_PEER" > "$RETURN_RUN/final.ping" 2>&1
jobs -l
```

Stop only the still-running return capture. Check for a successful sampler
exit and zero capture drops before interpreting replay.

```bash
kill -INT "$RETURN_CAP_PID"
wait "$RETURN_CAP_PID"
python3 tools/renumber_return.py "$RETURN_RUN/lan.pcap" "$RETURN_RUN/old.jsonl" "$RETURN_RUN/new.jsonl" "$RETURN_RUN/events.txt" \
  --old-peer "$OLD_PEER" --new-peer "$NEW_PEER" \
  --macs "$A_MAC" "$B_MAC" --routers "$A_LL" "$B_LL" --host-mac "$HOST_MAC" > "$RETURN_RUN/return.json"
```

Keep exactly those four whole-second marks. The power window extends
through the entire `power-end` second. Replay checks continuous sampled
NEW presence with no OLD, B's refreshes on both sides of the window and
A's fresh NEW advertisement after it. Each NEW RIO must have a finite
lifetime above 300 seconds. Exit 0 confirms the sampled route checks.
Exit 1 reports a route or lifetime failure, including an expired selected
gateway even when another gateway is valid. Exit 2 means the capture is
invalid or incomplete. The JSON times are relative to `power-begin`.
Require five full-size replies separately. To identify the actual
forwarding path, correlate the probes with gateway counters and Ethernet source and destination MACs.

### Optional loaded power return with independent delivery checks

Choose this variant before restoring A. Label it **loaded** because
continuous probes can change neighbor discovery and route selection.
Use a fresh `RETURN_RUN` and follow the physical procedure above through
`return_mark baseline`. Keep the Mac's `lan.pcap`, both route timelines
and the same four markers. Keep `before.ping` before sampling and
`final.ping` after sampling, outside the independent tap capture.

After the first paired snapshot, start a clock-synchronized independent
tap on the Mac's Ethernet link. Record both directions as full classic
Ethernet frames without FCS or truncation. Confirm recording is active,
then start the continuous stream on the Mac.

```bash
ping6 --apple-time -n -B "$IFACE" -i 1 -s 8 "$NEW_PEER" > "$RETURN_RUN/continuous.ping" 2>&1 &
RETURN_SMALL_PID=$!
```

Before `return_mark power-begin`, confirm B's fresh NEW advertisement,
the subsequent table snapshot and at least three replies via B on the tap.
Restore A and record `return_mark power-end` as above. Keep the small
stream running through the return checks. Once the conditions for
`final-check` are met, use this block in place of the earlier final marker.
Leave time to finish both streams and stop the tap before sampling ends.

```bash
return_mark final-check
sleep 2
ping6 --apple-time -n -B "$IFACE" -c 5 -s 1232 "$NEW_PEER" > "$RETURN_RUN/during.ping" 2>&1
jobs -l
```

After the five large probes finish, stop the still-running small stream
with SIGINT so `ping6` writes its summary.

```bash
kill -INT "$RETURN_SMALL_PID"
wait "$RETURN_SMALL_PID"
```

Stop the independent tap **before the sampler ends**. Save its file as
`$RETURN_RUN/tap.pcap`. Only these two echo streams may appear on the tap.
Resume the earlier procedure at `wait "$RETURN_OBS_PID"`, including
`final.ping` and closing the Mac capture. Check both captures for drops.
Use the Mac's actual time zone for the timestamped ping logs.

```bash
python3 tools/return_delivery.py "$RETURN_RUN/lan.pcap" "$RETURN_RUN/tap.pcap" \
  "$RETURN_RUN/old.jsonl" "$RETURN_RUN/new.jsonl" "$RETURN_RUN/events.txt" "$NEW_PEER" \
  "$RETURN_RUN/continuous.ping" "$RETURN_RUN/during.ping" \
  --macs "$A_MAC" "$B_MAC" --routers "$A_LL" "$B_LL" --host-mac "$HOST_MAC" \
  --zone America/Los_Angeles > "$RETURN_RUN/delivery.json"
```

Use matching untagged Ethernet framing. Each incoming peer reply must
match byte for byte on the tap and the Mac within 100 ms. The host log
must agree on endpoints, reply sequences, hop limits, arrival times
(within 100 ms) and RTTs (within 20 ms). Mac timestamps omit dates.
Check capture provenance and clock synchronization separately.

Exit 0 requires all echoes, no stale routes and an outbound gateway
present in both route snapshots bracketing each request. Either gateway
may carry the replies. Read `AB` as a request via A and a reply via B.
Times are in nanoseconds relative to the start of the power window
unless a field gives a duration or other units. A gap between replies
bounds the observed silence and includes the probe interval.

Exit 1 flags loss, route discrepancies or repeated reversals. As a
diagnostic threshold, the replay flags three or more changes within
either direction of either stream. A switch and one return therefore
pass. Changes are counted in request sequence order. Inspect any route
discrepancy near a switch, since snapshots alone cannot time the
instant a route changed. Exit 2 means invalid or incomplete evidence,
including a stream with no replies to align. Verify both routers'
attachment and the five post-sampling replies separately.

### Simulate power return after expiry

Use the same Nexus builds for a cut followed by a fresh instance of A.

```bash
python3 tests/renumber_restore.py build-ot-return/openbr-renumber --trel --seeds 100
python3 tests/renumber_restore.py build-ot-radio/openbr-renumber --seeds 100
```

The trial first replays the silent interval through A’s last advertised
deadline, including B’s withdrawal of OLD. After power returns, the
fixture compares A’s retained active dataset byte for byte with the
pre-cut dataset and starts Thread without joining again. B, the independent
leader and the sleepy child must retain their roles and partition. The
fixture enables border routing after A has been a router with a working
link to B for three seconds.

* With automatic OMRs, A retains its own local prefix but adopts B’s
  advertised NEW. The child keeps its exact NEW address. Neither router
  may advertise OLD after power returns.
* With a configured preference, the fixture reapplies high preference to
  A’s OLD. Both routers advertise OLD. B advertises NEW with low preference
  and a decreasing lifetime, then withdraws it. The child regains its
  exact pre-cut OLD address, answers on both addresses during overlap
  and removes NEW 300 seconds after deprecation.

After the overlap, the leader probes the retired address for ten seconds
without a reply, then requires replies from the preferred child address
and A’s preferred address. A matching reply counts even when the simulation
clock reads the same millisecond at send and receive. The simulator records
Thread echoes and Ethernet advertisements independently. This exercise
does not test ESP flash persistence, firmware startup, Darwin route selection
or end-to-end wired delivery.

### Restore power while both addresses still answer

Repeat the power-return trial before the sleepy child deletes OLD.
The independent leader probes both child addresses and verifies both
replies before powering A back on, 80 seconds after NEW first becomes
preferred. A starts from its retained dataset as in the late trial.
The child must still have the same deprecated OLD address at every
100 ms sample through A's three-second router qualification period.

```bash
python3 tests/renumber_restore_packets.py
python3 tests/renumber_restore.py build-ot-radio/openbr-renumber --overlap --seeds 100
python3 tests/renumber_restore.py build-ot-return/openbr-renumber --trel --overlap --seeds 100
```

On 23 December 2026 all 100 Nexus seeds per row passed. Convergence
starts at power return and includes router attachment. The last two
columns compare the survivor's Ethernet route for the retiring prefix
with the first sample where the child lacked that address. Positive
values mean the Ethernet event came later. Each cell gives the range
in seconds and the count of later events.

| Transport and policy | Convergence | Last positive RIO deadline minus removal | First zero RIO minus removal |
| --- | ---: | ---: | ---: |
| Radio only, automatic | 22.1–140.3 s | −2.878 to +5.317 (67/100) | −2.091 to +5.635 (76/100) |
| TREL, automatic | 24.3–136.9 s | −3.314 to +5.528 (59/100) | −2.509 to +6.337 (68/100) |
| Radio only, A high | 25.0–145.1 s | −5.210 to +0.612 (4/100) | −4.454 to +1.068 (12/100) |
| TREL, A high | 25.1–145.0 s | −4.974 to +1.003 (7/100) | −4.169 to +2.003 (14/100) |

With automatic selection, the child answered on OLD 50 seconds after A
enabled routing and removed OLD 214.8–220 seconds after power return.
The original 300-second deprecation timer held. NEW stayed preferred.
With A high, OLD became preferred again without any sampled absence.
Both routers advertised OLD before B's original countdown ended. The
child still answered on NEW during its separate 300-second countdown.
In both policies the retired address later failed to answer for ten
seconds while the subsequent preferred child and router probes succeeded.

On the bench, retain the child's address samples, B's last positive
RIO timestamp plus lifetime, B's first zero RIO and the wired host's
selected route separately. Whole-second RIO lifetimes can round down.
These simulation offsets do not measure host cache behavior or packet
loss. A's own pre-cut advertisement also has an independent lifetime.

### Compare wired and Thread reachability during power return

The wired variant adds a Nexus LAN host to the early power-return trial.
It uses two OpenBR lwIP forwarding instances. At each checkpoint the
fixture samples both routing managers and installs the favored prefixes.
It sends each Ethernet request through B, the survivor. With automatic
selection OLD retires. With A high, NEW retires instead.

```bash
python3 tests/renumber_wired_packets.py
python3 tests/renumber_restore.py build-ot-radio/openbr-renumber --wired --seeds 100
python3 tests/renumber_restore.py build-ot-return/openbr-renumber --trel --wired --seeds 100
```

About 12 seconds before address removal, the independent leader and
the LAN host probe the same deprecated child address at the same time.
The LAN host probes it again at the first 100 ms sample showing absence.
Each LAN request has a control to the preferred address 100 ms later.
The replay matches addresses, echo IDs, payloads, checksums, times and
reply MACs against the capture. Nexus records requests with a broadcast
MAC before the fixture selects B. The ingress choice comes from the
fixture log. Reply MACs identify the actual simulated return gateway.

On 23 December 2026, all 400 Thread probes to the deprecated address
received replies. B rejected all 800 wired requests to the retiring
address at ingress, including the 400 sent while that address still
answered the leader and B's low-preference route still had time left.
All 800 preferred-address controls returned through B. The installed
OMR had already changed in both gateways. The [forwarding policy](../main/policy.c)
accepts a single Thread /64, so waiting for address removal or a zero
route lifetime would miss the earlier change in wired reachability.

| Transport and policy | B still advertised time left at removal | Maximum remaining | Slowest Thread reply before removal |
| --- | ---: | ---: | ---: |
| Radio only, automatic | 54/100 | 5.599 s | 2.341 s |
| TREL, automatic | 66/100 | 5.317 s | 2.337 s |
| Radio only, A high | 3/100 | 0.438 s | 2.229 s |
| TREL, A high | 8/100 | 0.509 s | 2.227 s |

Each lifetime uses the last B advertisement on the tap **before the
request**, including any zero already seen. A later refresh can change
the final deadline. Adding a LAN node and changing the probes changes
simulator timing, so these counts belong to a separate run from the
Thread-only table above. This test does not measure Mac route selection,
the ESP routing worker's polling delay or physical loss. During a bench
trial, compare the wired and Thread probes with the installed prefix
on each gateway and record which gateway actually received the request.

### Separate ingress from return routing after power restoration

Repeat the wired overlap trial in three fresh Nexus processes per seed.
The first sends through survivor B. The second sends through restored A.
The third also sends through A, then lowers B's Thread external route
preference from medium to low 10.1 seconds after the first retiring-address
probe. It leaves Ethernet route preferences alone and clears the override
at the end. This intervention is confined to the simulator.

```bash
python3 tests/renumber_restore.py build-ot-radio/openbr-renumber --compare --seeds 100
python3 tests/renumber_restore.py build-ot-return/openbr-renumber --trel --compare --seeds 100
```

The checker requires identical power, attachment and convergence times,
Ethernet history before the first probe and all four LAN requests,
including their bytes and timestamps. The two A runs must also match on
the tap up to the preference change. For each preferred-address request,
compare the parent's external route at send time with the reply's actual
Ethernet source MAC. At the sleepy child, record ICMP request arrival
and the change in its transmitted data poll count since the send.

On 23 December 2026 all 400 matched sets passed. With preferences left
alone, both preferred-address replies used B even when A took the
requests. Changing only ingress left both round-trip times identical at
millisecond resolution in every set. With B demoted, the parent selected
A by the first 100 ms sample after the change, and the second reply
used A in every set. All three runs rejected both retiring-address
requests at ingress. No board was reconfigured.

The table compares **the second preferred-address probe** through A
with and without demotion. Values are demoted minus unchanged, in ms.
The return interval starts at the child's ICMP handler and ends at
the LAN receiver.

| Transport and prefix policy | Round trip min / median / max | Return interval min / median / max | More than 1 s faster |
| --- | ---: | ---: | ---: |
| Radio only, automatic | −4996 / 0 / +8 | −4 / 0 / +4 | 7/100 |
| Radio only, A high | −4888 / −0.5 / +5 | −4 / 0 / +4 | 3/100 |
| TREL, automatic | −4889 / 0 / +8 | −3 / 0 / +4 | 5/100 |
| TREL, A high | −6 / 0 / +109 | −3 / 0 / +4 | 0/100 |

In all 15 large improvements the request reached the sleepy child
earlier and the child sent more data polls during that interval. For
radio-only automatic seed 54, delivery fell from 5,002 to 6 ms and
the return interval was unchanged. The experiment does not isolate
which management traffic changed the child's polling or establish a
typical latency benefit. The first preferred probe follows a concurrent
Thread echo and the second can reuse earlier address resolution.
Compare the same probe across runs. During hardware trials capture
the child's receipt time, both gateways' counters and the Ethernet
reply source separately before attributing a delay to return routing.

### Cut power to the survivor after the original gateway returns

This Nexus experiment asks whether steering the Thread return route
before planned maintenance protects the sleepy child's replies. Run the
two restored-A ingress cases above with a second simulated power cut.
Keep the first case at equal preference. In the second, leave B's
external route at low preference after confirming a reply through A.
Both cases cut B 390 seconds after A enables routing. The independent
leader remains the child's parent. No physical consoles are used.

```bash
python3 tests/renumber_second_packets.py
python3 tests/renumber_second_routes_packets.py
python3 tests/renumber_restore.py build-ot-radio/openbr-renumber --second-cut --seeds 100
python3 tests/renumber_restore.py build-ot-return/openbr-renumber --trel --second-cut --seeds 100
```

Send through A immediately at B's power loss and every ten seconds
through 50 seconds. Observe each probe for ten seconds. The checker
matches the bytes and timestamps of all twelve LAN requests across the
pair, including four before the second cut and two late probes.
For the first six after the cut it requires delivery at the same
child address, Ethernet silence from B and a matching
reply through A for each reported success. Sample the parent's next
hop every 100 ms and record its direct MAC retry expiries per window.

On 23 December 2026 all 400 pairs delivered all six requests to the child.
At equal preference, the parent still selected B at the first four sends.
Each of those windows had one direct retry expiry and no wired reply.
The last two probes succeeded, giving **800 of 2,400 replies**. With
prior steering the parent already selected A and all **2,400 of 2,400**
replies arrived with no direct retry expiry.

| Transport and prefix policy | Equal preference, parent first selected A | Equal preference, first wired reply | Prior steering, first wired reply |
| --- | ---: | ---: | ---: |
| Radio only, automatic | 30.2–35.1 s | 40.116–44.998 s | 0.014–4.998 s |
| Radio only, A high | 30.2–35.1 s | 40.062–44.994 s | 0.177–4.993 s |
| TREL, automatic | 30.2–35.1 s | 40.041–44.999 s | 0.040–5.001 s |
| TREL, A high | 30.2–35.0 s | 40.056–44.879 s | 0.063–4.878 s |

Each row covers 100 seeds. Times start at B's cut. The first successful
equal-preference probe was sent at 40 seconds. The gap between that send
and the parent's earlier route change depends on the probe schedule.
The experiment fixes wired ingress at A and assumes B can cooperate
before shutdown. It cannot predict a Mac's choice after an unexpected
failure.

#### Follow the sleepy child beyond B's last route lifetime

The same runs sample the leader's router table and the child's two
addresses every 100 ms from 60 through 2,100 seconds after B loses
power. In the 400 automatic runs, OLD returned with its original
interface identifier 0.6–8.5 seconds after the leader released B's
router ID. NEW remained on the child for 300 seconds after deprecation
within one sample. In 158 runs NEW became deprecated before OLD was
preferred. This interval lasted at most 5.2 seconds. The child retained
at least one of the two addresses at every sample.

| Automatic policy, 100 runs each | OLD preferred again | NEW removed | Runs with neither address preferred |
| --- | ---: | ---: | ---: |
| Radio only, equal | 265.1–324.1 s | 559.9–624.1 s | 29 |
| Radio only, steered | 274.4–339.6 s | 571.9–634.4 s | 42 |
| TREL, equal | 264.1–325.0 s | 564.1–625.0 s | 40 |
| TREL, steered | 273.8–328.1 s | 572.4–628.1 s | 47 |

Times start at B's cut. A's first zero-lifetime route for NEW arrived
from 2.683 seconds before to 6.352 seconds after the child removed NEW.
In the 400 A-high controls OLD stayed preferred and NEW stayed absent.

In all 800 runs B's last advertised route expired 1,606.582–1,799.829
seconds after the cut. A advertised OLD again after that deadline.
Replay checks each renewal through the final reply window, starting
at the first recovered OLD advertisement in automatic mode and at
the last pre-cut OLD advertisement with A high. At 2,100 seconds A
rejected the wired probe to NEW. At 2,110 seconds the child received
the probe to OLD and replied through A in 8–5,003 ms. These are two
late checks with fixed ingress. These controls send no traffic to the
child during the interval without a preferred address.

#### Probe the deprecated address during the transition

```bash
python3 tests/renumber_restore.py build-ot-radio/openbr-renumber --probe-gap --seeds 100
python3 tests/renumber_restore.py build-ot-return/openbr-renumber --trel --probe-gap --seeds 100
```

Run the automatic controls first. Repeat each case with a measured gap
using the same seed and steering choice. Require identical Ethernet
frames and timestamps before the probe. At the first 100 ms sample
where NEW is deprecated and OLD is absent, check that the parent still
has NEW registered. Send one echo from the LAN through A and one from
the Thread leader's mesh-local address to the same NEW address.

On 23 December **all 158 Thread probes received replies in 6–115 ms**,
before the first sample showing OLD preferred. **A rejected all 158
wired requests** at ingress.
The LAN prefix still matched. The fixture synchronizes its forwarding
table to the routing manager at send time. In 154 trials the fixture
had no installed prefix pair and in four it had already selected OLD.
The registered NEW address therefore remained reachable from Thread
even though A's forwarding table could no longer reach it from the LAN.

OLD became preferred at the same sample as in 156 controls. The other
two cases, both TREL at equal preference, were one sample later. This
measures one send at the start of each gap. It does not bound the wired
outage or model the board worker's refresh timing, host route selection
or a real device's address cache.

#### Retry the original address after a rejected wired request

The same `--probe-gap` commands run four retry strategies in separate
simulations for each measured gap. All target the exact original address
through A. The first two use the simulator's view of the Thread network.
The early run sends at the first 100 ms sample where A has installed OLD,
the child prefers it and the parent has registered the address. The
delayed run requires the same conditions and waits at least ten seconds
after the rejected send to NEW. Replay checks that the delayed send
actually occurred at ten seconds, both runs had the same Ethernet
history before the early send, and the child's receipt preceded or
coincided with the captured reply to each request.

On 23 December all 158 pairs returned both replies. The early send
coincided with the first observed registration in every pair, 0.2–5.3 s
after rejection. Times below run from rejection to the wired reply.

| Automatic policy | Pairs | Early retry | Ten-second retry | Early by at least 1 s |
| --- | ---: | ---: | ---: | ---: |
| Radio only, equal | 29 | 5.124–10.224 s | 10.128–10.224 s | 2 |
| Radio only, steered | 42 | 5.207–10.223 s | 10.131–10.223 s | 2 |
| TREL, equal | 40 | 5.144–10.225 s | 10.129–10.225 s | 4 |
| TREL, steered | 47 | 5.213–10.230 s | 10.129–10.230 s | 2 |

The early retry saved about five seconds in ten pairs. In six of
those pairs the child transmitted one fewer data poll from rejection
through receipt. In the other four the poll count was unchanged.
The other 148 pairs differed by at most 2 ms in wired reply time.
The median paired gain was zero in each group.

A wired client cannot directly observe the child's preferred address
or the parent's registration table. In the delayed captures, A's first
post-cut route advertisement for OLD arrived 0.091–6.856 s after
rejection. It preceded the first sampled registration in 146 pairs
by up to 4.792 s and followed it in 12 by up to 2.635 s. The
advertisement covers a prefix. A client still needs the device's address.

#### Retry on the first advertisement for OLD

The other two runs trigger from A's first long-lived OLD route after
B's power loss. The simulator observes the actual advertisement on the
Ethernet tap and sends at the next 100 ms sample or waits an additional
five seconds, the configured external polling interval. Neither decision
uses the child's address state or its parent's registration table.
Replay checks the advertisement against the delayed control, the
Ethernet history before the earlier send, and the request and any reply
over a ten-second observation window. The child records receipt separately.

| Automatic policy | First sample, replies | Five seconds later, replies | Time from rejection to reply with wait |
| --- | ---: | ---: | ---: |
| Radio only, equal | 4/29 | 29/29 | 5.190–15.186 s |
| Radio only, steered | 2/42 | 42/42 | 5.220–15.185 s |
| TREL, equal | 5/40 | 40/40 | 10.129–15.219 s |
| TREL, steered | 4/47 | 47/47 | 10.129–15.224 s |

On 23 December A accepted all 158 immediate retries. Only the 15 sent
with OLD already registered reached the child, and all 15 returned
replies. Three advertisements that preceded registration crossed that
boundary by the next sample. The other 143 requests produced neither
a child receipt nor a wired reply in the observation window.

Waiting five seconds after the advertisement gave 158 replies, with
the same median paired delivery time difference of zero in every group
against the ten-second retry. Of the 158 pairs, 142 replied in the
same millisecond, three earlier and 13 later. The wait cost up to
5.002 seconds. This comparison assumes a known original address,
fixed ingress and a five-second sleepy polling interval. These simulated
checks do not measure a physical outage or change firmware policy.

#### Vary the sleepy polling interval after the second cut

The previous test selects seeds with an address gap. The following
Nexus sweep includes every automatic-policy seed and omits both
diagnostic probes to NEW during the transition.

```bash
python3 tests/renumber_poll.py build-ot-radio/openbr-renumber --seeds 100
python3 tests/renumber_poll.py build-ot-return/openbr-renumber --trel --seeds 100
```

Keep the five-second poll setting through the first minute after B
loses power. Then set the external poll interval to one, five or eight
seconds. Check the keep-alive setting and count data poll transmissions
between seconds 60 and 180, before the first restored OLD route. These
counts describe baseline traffic. They cannot establish whether a poll
succeeded or occurred during a later wait.

Send a single wired echo through A to the previously known OLD address
at the first 100 ms sample after its route advertisement, five seconds
later, or after a delay equal to the configured poll interval. The
five-second cohort shares its fixed and interval-matched run. Each
send has its own ten-second reply window. Replay checks the same
first-minute Ethernet history across intervals. Within each interval
it matches the first OLD advertisement, the frames before the earlier
send and the exact request bytes across delays.

On 23 December 2026 the 3,200 simulations covered 100 seeds each for
radio only and TREL, with equal preference and prior steering. Each
reply count below is out of 400. Times include the interval-matched
wait and run from the advertisement to the wired reply.

| External interval | Polls in 120 s | Immediate | Fixed 5 s | Interval-matched | Interval-matched reply time |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 s | 120 | 336 | 400 | 400 | 1.019–2.092 s |
| 5 s | 24 | 130 | 400 | 400 | 5.096–10.055 s |
| 8 s | 15 | 93 | 335 | 400 | 8.039–16.033 s |

Every successful probe had an entry for OLD in the parent's child table
at send time. Every miss lacked that entry and produced no child receipt.
At one-second polling, matching the interval saved a median four seconds
over the five-second wait in each group. At eight-second polling it
recovered all 65 misses. Among pairs where both waits worked, the median
time difference was zero in each group, but the longer wait cost up to
8.005 seconds. A wired controller would need independent knowledge of
the device's address and polling behavior to apply this timing. The
experiment does not justify a universal five-second timeout.

#### Compare a delayed first send with retries after a second cut

Can a wired client recover without knowing the child's poll interval?
Keep the same seeds, steering choices and three polling settings. Each
run starts with the first restored OLD route and a known child address.
One client sends at the first 100 ms sample after the advertisement.
It sends again after ten seconds without a reply and once more after
another ten seconds of silence. The control sends only once, ten seconds
after that first sample. Each request gets a ten-second reply window.
Neither client uses the parent's registration table to decide when to send.

```bash
python3 tests/renumber_bounded.py build-ot-radio/openbr-renumber --seeds 100
python3 tests/renumber_bounded.py build-ot-return/openbr-renumber --trel --seeds 100
tools/test-cable-query.sh
python3 tests/renumber_bounded.py build-ot-weight-recovery-board/openbr-renumber \
    --board-timers --stock build-ot-radio/openbr-renumber --seeds 100
```

The board timer script checks all four retained Backbone TMF configurations.
The ESP settings use a three-second address query timeout and a fifteen-second
initial retry delay. Stock Nexus uses six and four seconds. The radio-only
configuration headers differed only in these two settings. Replay checks
matching Ethernet history through the first request across those builds.
It also checks the first request bytes, earlier frames and restored route
for each immediate versus delayed comparison. A passive cache lookup at A
before each send and a per-message OpenThread transmit callback distinguish
query failure from a dropped retry. The child callback and captured Ethernet
echo establish end-to-end delivery separately.

On 23 December 2026 every strategy returned a reply within its budget in
all 600 pairs per profile. The three numbered columns count which request
got the reply in the immediate strategy. Times run from the advertisement
to the first wired reply and include all waits.

| Nexus profile | First | Second | Third | Total requests | Immediate with retries | Delayed single send |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Radio only, stock | 292 | 307 | 1 | 909 | 0.048–21.785 s | 10.045–18.018 s |
| TREL, stock | 267 | 332 | 1 | 934 | 0.022–25.616 s | 10.040–18.062 s |
| Radio only, ESP timers | 292 | 0 | 308 | 1,216 | 0.048–28.092 s | 10.045–18.018 s |

Both radio-only builds reported `AddressQuery` on the same 308 initial
requests. At ten seconds the parent had registered OLD in all 308 cases.
With ESP timers A's resolver was still waiting in every case. OpenThread
reported `Drop` in the send millisecond and no child received that retry.
With stock timers 307 retries succeeded. The remaining retry also
showed a waiting entry and a `Drop` callback.
At twenty seconds every remaining lookup was eligible and succeeded.
In the ESP control, A had no entry for OLD immediately before the
ten-second send. All 600 requests succeeded on their first attempt.

The immediate strategy can save a round of waiting when the child is
ready, but cost up to 16.006 seconds relative to the delayed control
with ESP timers. These results cover simulated echoes with fixed ingress
and a cached address. They do not establish a Matter command retry policy
or measure physical gateway recovery.

### Send one child report during address resolution

Repeat the bounded Nexus experiment above with the same seeds, polling
periods and routing choices. For each failed first lookup, replay twice.
Nine seconds after the first LAN request the sleepy child sends one byte
from OLD on UDP port 5540 to the LAN host on port 49153. A forwards it in
one run and denies it in the other. The LAN client still retries at ten
seconds even if it saw a report.

```bash
python3 tests/renumber_bounded.py build-ot-radio/openbr-renumber --reports --seeds 100
python3 tests/renumber_bounded.py build-ot-return/openbr-renumber --trel --reports --seeds 100
python3 tests/renumber_bounded.py build-ot-weight-recovery-board/openbr-renumber \
    --board-timers --reports --seeds 100
```

Replay requires matching Ethernet captures before the report, identical
first lookup results and the same first twelve LAN echo requests including
timestamps. The checker verifies the UDP endpoints, checksum, payload and
time on the granted path and requires no copy on Ethernet when denied.
The table counts wired replies to the ten-second retry among first misses
in 600 controls per profile on 23 December 2026.

| Nexus profile | No report | Granted | Denied |
| --- | ---: | ---: | ---: |
| Radio only, stock | 307/308 | 308/308 | 308/308 |
| TREL, stock | 332/333 | 333/333 | 333/333 |
| Radio only, ESP timers | 0/308 | 308/308 | 308/308 |

A received every report within four milliseconds at simulator clock
resolution. It had a cached entry for OLD before every retry with a
report. Granting and denying forwarding gave identical resolver results,
child receipt times and wired echo reply times in all 949 pairs.
With ESP timers, every entry was still waiting just before the report.
The first wired reply arrived 7.995–16.003 seconds earlier than in the
matched silent controls. With stock timers only one case per profile
avoided a third request.

For physical recovery trials, record child traffic at the gateway as
well as on Ethernet. A silent LAN capture alone cannot rule out an
incoming report that changed the resolver state. These simulated tokens
exercise a known address and gateway. They do not establish when a real
Matter device will send, or whether it can be commissioned or controlled.

#### Observe a report on a physical gateway

This check requires a candidate that includes `lab reporttrace`. Reserve
a separate supervised trial after endurance. Use a known sleepy peer and
an independent LAN host on the isolated lab. Both must be remote unicast
addresses on the gateway's current automatic routes. Keep addresses and
captures private.

1. Record the gateway's boot identity, `lab status`, `ot eidcache` and
   both host clocks. Start an independent Ethernet capture. A preliminary
   ping can change the cache.
2. On the gateway, run `lab reporttrace HOST PEER` before the expected
   report. Require `report_trace=armed`. This command does not install
   a service grant. Preserve the trial's intended grant state.
3. Have the peer send one UDP datagram from port 5540 to HOST port 49153.
   Keep the peer's send record. Check `ot eidcache` again before the
   wired retry. Finish within 30 seconds of arming with
   `lab reporttrace end`, even if no report arrived. End also clears an
   expired trace. Repeat the status and boot checks.
4. Require `conflict=0` and `seen=1`. Compare `admitted` with the intended
   policy and the capture. A denied report should give zero admissions
   and no LAN copy. For a permitted report require one admission, the
   matching frame and independent host receipt. Compare the subsequent
   wired retry with a separate silent control under the same conditions.

`first_us` is time from arming to the first matching Thread ingress.
It can be zero, so use `seen` to establish arrival. `elapsed_us` is the
full trace duration. Bracket arm and end commands with the controller's
clocks before comparing these relative times with other observations.
Discard a trace with a conflict, including an overrun, invalid matching
checksum, route withdrawal or forwarding restart.

The hook observes direct IPv6 UDP packets up to 1,280 bytes before the
service decision. It ignores other ports, extension headers and traffic
that never reaches the hook. It stores no payload. Admission counts
packets handed to lwIP for forwarding. Only capture and receipt establish
delivery. A zero count cannot exclude other traffic that affected the
cache. Do not use this trial as a silent control for the three-request
UDP timeout procedure below.

On 23 December 2026 the Nexus replay used the firmware hook for one
second around each report. All 949 granted runs recorded one arrival
and one admission. All 949 denied runs recorded one arrival and zero
admissions. The first arrival time matched the simulated router callback
at millisecond resolution. Counts, resolver outcomes and delay summaries
matched the earlier uninstrumented sweeps. Five host configurations
also exercised trace expiry, bad checksums, changed routes and withdrawn
routes restored with identical prefixes. All four incremental Backbone
TMF builds linked the command. Physical timing remains unmeasured.

### Compare bounded probes

Collect a passive run first. For each subsequent trial recover the same
roles and links before starting a fresh capture. Obtain the mesh-local
RLOC address with `ot ipaddr rloc` on A. Substitute it for `A_RLOC`
below. The target is the router, independent of the peer's OMR addresses.
Keep the leader and B's consoles separate. On both consoles run

```text
ot ping async A_RLOC 8 11 5
```

This requests eleven eight-byte echoes at five-second intervals. First
run with A alive and require eleven replies per sender with no prefix
change. On a fresh run cut A's power 29 seconds after the first requests.
Require six initial replies per sender and record the actual cut relative
to the last confirmed replies. Repeat with B starting 2.5 seconds after
the leader, keeping the cut relative to the leader. In separate runs
use a count of ten on both, then on the leader alone and B alone.
Stop an unfinished sequence with `ot ping stop` before resetting the trial.

Check the final transmitted count separately on each console. With
asynchronous ping, `Done` confirms acceptance. The summary arrives later,
possibly interleaved with polling. A local send error can reduce the count,
and stopping early suppresses the summary. Treat either as incomplete.
Save `ot counters mac` on each sender before and after the sequence.
Keep counting the wired peer probes in every run. Record concurrent
traffic because MAC counters cover the whole interface. A missing echo
alone cannot establish a MAC retry failure. Record any difference between
the OpenThread CLI and the Nexus sender, including scheduling and packet
delivery. Do not treat this comparison as unattended failure detection.

## Separate silent-expiry control

Repeat in a fresh directory with one publisher, then both publishers on a
shared OMR. Use the [single-prefix procedure](../FAILOVER-PLAN.md#measure-route-expiry)
without `--also`. After fresh positive RIOs, disconnect only the publishers'
Ethernet cables without a console withdrawal. Keep the Mac's link up.
Continue sampling past the longest RIO deadline plus ten seconds, then stop
the capture before reconnecting. The report uses the matching /64 RIO,
independently of default-router and on-link prefix lifetimes.

- Exit 0 means the observed disappearance was consistent with natural expiry.
- Exit 1 identifies a route still present beyond its deadline and the
  default three-second tolerance. Investigate even during a withdrawal run.
- Exit 2 cannot establish natural expiry. Expect this for a zero-lifetime
  withdrawal or a NEW route that stays active. Inspect the reason before
  interpreting either timeline. Gaps over three seconds, dropped capture
  packets or missing advertisements invalidate timing evidence.

## Restore the bench

On success or abort, stop remaining trial jobs and preserve partial evidence.
Reconnect any disconnected Ethernet links to their original ports. If A was
stopped, verify its dataset and attachment are unchanged, then run `lab auto`
on A only if it was originally active. Leave B running. For a silent outage
first observe automatic recovery without a restart. Record any intervention.
Recheck boot settings, both OMR configurations, preferences, Network Data,
peer address state, router roles and partition against the baseline. Confirm
both routers report ready routes and five fresh full-size probes reach the
currently preferred peer address. A different working gateway is acceptable.
Do not force failback, save a boot profile, erase NVS or replace a dataset
to make the trial pass. If restoration fails, retain logs and flag the bench
for recovery before the next trial. Publish only redacted timings and counts.

## Simulated cable return during renumbering

Run `tools/test-return-path.sh --radio-only` with the pinned SDK. The
[cable cases](../tests/cable.hpp) run 100 seeds each in Nexus with TREL
disabled. A and B retain their Thread router locators and radio links.
A loses only its infrastructure interface. The packet hook drops its
attempted final withdrawal and isolates it from B's advertisements.
Before reconnecting A at 60 seconds, check that A sees B as the sole
publisher of NEW and that OLD is absent from A's Thread Network Data.

| Event after cable loss, simulated seconds | Automatic | A high, B low |
| --- | ---: | ---: |
| B first advertises NEW with a full lifetime | 2.039–7.197 | 2.005–3.771 |
| Sleepy child prefers NEW | 1.300–7.100 | 1.200–2.000 |
| Both managers and the child agree after return | 60.100 | 61.400–62.100 |
| A advertises the winning prefix again | 69.020–69.996 | 69.023–69.987 |
| B first advertises zero lifetime for the losing prefix | 302.039–307.197 | 360.097–361.470 |
| Child loses the deprecated address | 301.200–302.000 | 361.400–362.100 |

Automatic A adopted NEW in every run. With explicitly higher preference,
A reclaimed OLD and B began deprecating NEW. The five-minute countdown
therefore started at different times. Periodic advertisements decreased
the remaining lifetime. Rounding and the minimum interval between
advertisements can shift the first observed zero relative to the deadline.

The leader received replies from both addresses during overlap and only
the winning address after expiry. Address samples are 100 ms apart.
These are Thread-side probes. A retained route via the disconnected
router can still disrupt a wired host. The Mac capture, actual Ethernet
recovery, firmware worker timing and physical peer trial remain necessary.

A second set of 100 seeds per policy adds a simulated Ethernet host and
the lwIP forwarding hooks. The host sends to the sleepy child's NEW
address through B at the instant A reconnects (60 s after the cut).
B admits every request. With automatic preference B delivers all 100
replies at 63.309–64.053 s. With A high and B low, B installs OLD at the
60.500 s poll and rejects all 100 returning NEW replies at 63.313–64.056 s,
before A sends its first returning RIO. The child still has NEW at this
point. Its address lifetime alone cannot predict wired reachability.

Probes to the winning address at 71 s via A and 81 s via B all return
via B. The losing address fails at 91 s and the winner still works via A
at 425 s. These tests force the next hop and sample the managers every
500 ms. They omit Ethernet DAD, the firmware worker and Mac route
selection. The results describe this probe schedule only.

### Probe timing around cable return

After building the radio-only target, run
`python3 tests/renumber.py build-ot-radio --radio-only --offsets`.
Each offset uses a separate run per seed so one request cannot alter
the next sleepy poll. The simulator refreshes routes
every 500 ms before submitting new requests. A pending reply can run on
either side of a refresh within the same simulated millisecond.

| NEW request relative to A reconnecting (ms) | Delivered | Reply rejected by B | Request rejected by B |
| ---: | ---: | ---: | ---: |
| −1,700 | 100 | 0 | 0 |
| −1,600 | 82 | 18 | 0 |
| −1,500 | 65 | 35 | 0 |
| −1,400 | 55 | 45 | 0 |
| −1,300 | 41 | 59 | 0 |
| −1,200 | 30 | 70 | 0 |
| −1,100 | 17 | 83 | 0 |
| −1,000 | 6 | 94 | 0 |
| −900, −100, 0, +400 (each) | 0 | 100 | 0 |
| +500, +2,000 (each) | 0 | 0 | 100 |

The table covers A high and B low. Automatic preference delivered all
100 probes at each offset. In the three added runs at −1,600, −1,400
and −1,200 ms, the same 100 seeds ran at each offset for both policies.
With A high, 30 seeds delivered at all three offsets, 25 delivered at the
first two, 27 delivered only at the earliest offset and 18 lost all three.
Each rejection occurred on the reply path after the route changed.
The sharp change at +500 ms follows the
scripted policy refresh. The earlier losses depend on how long the
child takes to reply. These measurements do not establish a safe delay
for returning a physical gateway.

### Sleepy polling during cable return

Run `python3 tests/cable_polls.py build-ot-radio --full` after building
the radio-only target. The short version runs 96 simulations including
the equal-timestamp case. Each full cell below uses seeds 1 through 100.
The probe targets NEW via B. Each process sends one reconnect probe.
The other seven wired checks and the 450-second simulated timeline
remain in place. Times are relative to A regaining Ethernet.

| External poll setting | Delivered at −1 s | At reconnect | At +400 ms | At +500 ms |
| ---: | ---: | ---: | ---: | ---: |
| 250 ms | 100 | 100 | 46 | 0 |
| 1,000 ms | 100 | 38 | 32 | 0 |
| 2,500 ms | 5 | 0 | 0 | 0 |
| 5,000 ms | 6 | 0 | 0 | 0 |

These are the forced-high results. A reclaimed OLD and B installed it
at +500 ms in every run. B rejected all 400 requests sent at that
boundary. Earlier probes all entered B, which rejected 773 replies
after changing routes. With automatic preference A adopted NEW and all
1,600 probes succeeded. The two policies also differ in prefix selection.

On 24 December we instrumented B with two active return traces in
Nexus. The first covered −8 to +8 seconds around A's reconnect and
watched the single 8-byte echo to NEW. The second covered +11 to
+19 seconds and watched a fresh echo entering A and returning through
B using the winning prefix. Each sweep reused seeds 1 through 100.

| Radio-only simulation | Automatic, valid first trace | Forced high, conflicted first trace | Delivered before conflict | Valid fresh trace across both policies |
| --- | ---: | ---: | ---: | ---: |
| `--full` | 1,600 | 1,600 | 427 | 3,200 |
| `--full --phases` | 2,000 | 2,000 | 572 | 4,000 |

Replacing NEW invalidated the entire first trace even when the wired
check had already recorded delivery. Discard the conflicted trace's
packet masks, retain the independent delivery record and arm a new
trace for the winning prefix. Every fresh trace matched the simulated
wired output. Physical forwarding after a prefix change remains untested
by these runs.

At +400 ms with the 250 ms setting, NEW was already deprecated on the
child in all 100 trials. It was still valid and 46 replies got through.
At the 1,000 ms setting, seed 86 put the reply and refresh in the same
millisecond. B had already refreshed when the callback ran and dropped
the reply. The test records whether the callback had run when B installed
the winning prefix, independently of the observed forwarding result.

The external period is a client setting. Actual polling depends on
Thread activity and phase. The 2,500 and 5,000 ms rows illustrate why
a shorter setting alone cannot guarantee delivery. Preserve the automatic
preference control in hardware experiments and measure both directions.
The wired next hop here is scripted. No physical cable was removed.

### Survivor refresh timing during reconnect

Run `python3 tests/cable_polls.py build-ot-radio --phases --full` on
the radio-only build. The shorter `--phases` regression uses four seeds.
Each seed fixes the poll period, request time and A's refresh schedule.
Only B's 500 ms sampling schedule shifts. Each run starts a fresh
simulator. A reconnects immediately after the phase-zero refresh, so
phase zero gives B its first post-return refresh at +500 ms. The other
four phases put that refresh at +100, +200, +300 or +400 ms.

With forced high preference, B's manager already favored OLD at the
first observation 100 ms after reconnect in all 2,000 trials. The
forwarding policy changed on the next scheduled sample, including a
sample on that same tick. The table gives deliveries out of 100 per
cell. A request on the refresh tick enters after the policy change.

| Child poll | Request | +100 ms | +200 ms | +300 ms | +400 ms | +500 ms |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 250 ms | At reconnect | 40 | 78 | 100 | 100 | 100 |
| 1,000 ms | At reconnect | 5 | 5 | 5 | 23 | 38 |
| 250 ms | +400 ms | 0 | 0 | 0 | 0 | 46 |
| 1,000 ms | +400 ms | 0 | 0 | 0 | 0 | 32 |

For the +400 ms request the first four columns lost all probes at
ingress. All other losses occurred on the return path. For matched
admitted requests the child address state and reply timestamp at B
were unchanged across phases. A same-millisecond reply is classified
by its callback order relative to the actual refresh. Automatic
preference retained NEW and delivered all 2,000 probes.

The simulator samples the manager every 100 ms. It cannot resolve the
exact instant of a preference change between samples. B's forwarding
update is synchronous here. On hardware, ND traffic can wake the worker
early, discovery and election retry can shorten its wait, and the
TCP/IP thread applies the result separately. Capture both directions
and actual refresh timing before attributing a hardware loss to this
mechanism. These results provide no reason to delay route updates.

### Address resolution immediately after cable loss

In the radio-only Nexus test, A loses Ethernet and stays on Thread.
B remains connected. An independent leader parents the sleepy child.
A LAN node first confirms OLD through A, then sends a real ICMP echo
to NEW through B. The harness chooses the next hop and reads the
address directly from the child. It refreshes forwarding every 500 ms
and samples the child, parent and B's address cache every 100 ms.
Each request schedule starts a fresh process with the same seed.

Run the following after sourcing the pinned SDK. The second command
checks all four Backbone TMF build configurations and reuses the
board-timer Nexus build. It links the normal renumbering target.

```sh
python3 tests/cable_takeover.py build-ot-radio --full
tools/test-cable-query.sh --full
```

The full sweep uses 100 seeds, two OMR configurations, three poll periods
and twelve schedules per timer configuration. Omit `--full` for four seeds.
The automatic configuration uses generated OMR prefixes. The custom
configuration gives A high and B low **OMR** preference. Both leave
route information option (RIO) preference under OpenThread control.

Each entry below counts first requests out of 100. The earliest schedule
sends when the child first prefers NEW. The advertised schedule also
waits for B's first full-lifetime NEW RIO. Ingress means B's forwarding
policy declined the request. Unresolved means B accepted it, entered
the address query state and then timed out without a reply. In every
unresolved case the parent first listed NEW after the request. The
samples cannot establish exactly when a query reached the parent.

| OMR | Poll (ms) | Earliest delivered | Advertised delivered | Advertised ingress | Advertised unresolved |
| --- | ---: | ---: | ---: | ---: | ---: |
| Automatic | 250 | 0 | 95 | 4 | 1 |
| Automatic | 1,000 | 2 | 85 | 1 | 14 |
| Automatic | 5,000 | 2 | 28 | 0 | 72 |
| Custom | 250 | 0 | 100 | 0 | 0 |
| Custom | 1,000 | 0 | 100 | 0 | 0 |
| Custom | 5,000 | 1 | 2 | 0 | 98 |

Two controls delivered all 600 first requests each. One waited for
the parent to list NEW and B to install it, in addition to the advertised
conditions. The other waited 500 ms after the advertised conditions.
These controls do not establish a safe fixed delay for real peers.

The upstream echo schedule repeats the advertised case until B first
reports a query timeout. At that point the child sends one echo from
NEW to B's own OMR address. The child must receive the matching reply.
Both schedules retry from the LAN one second after timeout. Without
child traffic this retry received no reply in all 185 unresolved cases.
The harness then retried at the first observed `retry` entry with
`rampDown=1`. With the child echo, B learned the address by the one-second
retry and that retry succeeded in all 185 cases.

| Five-second poll, 170 unresolved cases | Query timeout / initial retry delay | Recovery without child echo | Recovery with child echo |
| --- | --- | ---: | ---: |
| Stock Nexus | 6 s / 4 s | 10.013–10.115 s | 10.015–10.117 s |
| ESP FTD settings in Nexus | 3 s / 15 s | 20.013–20.115 s | 5.018–5.115 s |

With the ESP timers the paired reduction was 14,991–15,005 ms. With
stock Nexus the paired change ranged from 8 ms slower to 5 ms faster.
In both builds the cache first showed the child's address as learned
at the next 100 ms sample in all 170 upstream cases.

Times run from the first LAN request to receipt of a matching retry reply.
The probe schedules depend on the measured resolver transitions. Polling
can hide an earlier cache recovery until the next child wake. The child
echo can itself affect wake timing. No firmware timers were changed.

For a supervised hardware comparison, retain the original LAN frames,
B's `lab status` and `ot eidcache`, the peer's `ot ipaddr -v` and its
parent's `ot child table` and `ot childip`. Timestamp both ends of each
command. Match the full NEW address and verify the same parent and
child locator throughout. Separate first packet, query, retry, cache
and reply times. Record intervening child traffic and any change in next
hop. Never clear the cache during measurement. Leave unobserved
transitions unknown. The physical four-host soak has no such child trial.

### UDP service after a sleepy address query times out

Add `--reports` to either sweep above to run just the advertised control
and three UDP schedules. B starts each UDP trial with a grant for OLD.
The harness checks that this grant is inactive by the first query timeout
for NEW. Only trials reaching that timeout exercise the UDP exchange.

The child then sends a one-byte report from NEW port 5540 through its
parent and B to the LAN host on port 49153. All three schedules retry
the LAN echo one second after timeout. Each attempts a UDP command in
the reverse direction after the echo reply. The late schedule also waits
for delivery of a fresh report. The harness checks both endpoints,
ports, payload and checksum, and verifies delivery at the LAN hook and
child socket separately from the forwarding decision.

| Schedule | Grant for NEW | Report at timeout | Later report | Command at child |
| --- | --- | --- | --- | --- |
| report | Before first report | Delivered | None | Once |
| denied | None | Dropped at B | None | None |
| late | 1 s after timeout | Dropped at B | Distinct byte at +10 s delivered | Once |

The original eight schedules passed 4,800 simulations per timer set.
Each UDP schedule
had 185 matched timeouts out of 600 advertised starts. In every one,
B learned NEW by the one-second retry even if it dropped the UDP report.
The retry reply arrived at the same simulated millisecond across all
three UDP schedules for each seed, poll period and OMR configuration.
A successful ping alone would have missed every denied exchange.

For the 170 timeouts with five-second polling, the first column measures
from the original LAN request. The command columns measure from B's
first observed query timeout and include the wait for the echo reply.

| Nexus timers | Echo recovered, all UDP schedules | Child received command, immediate grant | Child received command, late grant |
| --- | ---: | ---: | ---: |
| Stock | 10.017–10.113 s | 9.029–10.032 s | 14.030–15.032 s |
| ESP FTD | 5.014–5.115 s | 7.030–8.012 s | 12.031–13.010 s |

With a late grant the echo recovered before the second report. No
earlier report reached the LAN after the grant. The ten-second interval
is a test input. These synthetic UDP packets exercise the forwarding
policy and Thread transport. Real Matter Check-In, controller retries,
device wake windows and physical route selection remain unmeasured.

### Controller commands without a child report

The full sweep now covers 7,200 simulations per timer set. To run just
the advertised control and the four new schedules, append `--controller`
to either sweep command. The simulator checks the actual UDP payload
at the child socket. A successful handoff from lwIP to OpenThread alone
does not count as delivery.

Three schedules start with the same unanswered LAN echo as the advertised
control. After the first address query timeout, B grants access to NEW.
There are no further pings or child reports. Each command has a distinct
byte. The harness samples the resolver every 100 ms until 40 seconds
after the cut.

* `limited` submits a command every second starting one second after
  timeout and stops before the first eligible sample.
* `single` submits only at that sample, when the retry entry first shows
  `rampDown=1`.
* `train` combines both schedules.

| Nexus timers | Early submissions per schedule, limited and train | Early commands delivered | Eligible commands delivered per schedule, single and train |
| --- | ---: | ---: | ---: |
| Stock | 562 | 0 | 185/185 |
| ESP FTD | 2,592 | 0 | 185/185 |

Early submissions neither moved observed eligibility nor produced a
later delivery. In every matched pair, the eligible command reached
the child at the same millisecond with and without earlier attempts.
B's first cached result had a valid transaction time and matched the
child's mesh-local EID. The limited schedule ended without a learned
address. The harness can observe eligibility directly. A normal LAN
controller cannot assume it knows that instant.

The fourth schedule, `cold`, sends UDP first to NEW. It waits for B's
installed route, full RIO and the child's preferred address. This
avoids five ingress drops in the original advertised schedule. The
harness knows NEW directly and grants it immediately. The LAN client
sends a fresh command every ten seconds until a matching response
arrives, independently of cache state. The child returns the received
byte on its next 100 ms application tick. A response must complete
before the next attempt. The test rejects a delayed earlier byte.

| Nexus timers | First attempt | Second attempt | Third attempt | LAN response after first send for 185 initial timeouts |
| --- | ---: | ---: | ---: | ---: |
| Stock | 415 | 185 | 0 | 10.100–10.204 s |
| ESP FTD | 415 | 0 | 185 | 20.100–20.204 s |

The ten-second interval and distinct tokens make the effect of missed
attempts visible. These are synthetic datagrams. They do not model
Matter retransmission timing, duplicate suppression or device wake
windows. Nothing here changes production timers or grants.

### Offline comparison of gateway and parent observations

For a future supervised capture, use a private JSONL log from one host.
Each line contains `board`, `command`, `reply` (without prompt or echo,
including OT's final Done), `start` and `end`. Each timestamp is a pair
of wall and monotonic nanoseconds in that order. Record the following
sequence with gateway G and a different parent P.

1. G and P each report `lab status`, then P reports `ot child table`.
2. G reports `ot eidcache` with NEW absent, then querying NEW.
3. P reports `ot childip` with NEW absent, then present. Keep a known
   address of the same sleepy child visible throughout these reads.
4. G reports `ot eidcache` still querying NEW, then in the first retry.
5. P reports `ot child table` and `lab status`, then G reports `lab status`.

Allow consecutive child address samples and repeated pending queries in
step 4. Separate commands strictly on both clocks. Each read and gap
must fit within one second, the sequence within ten seconds and clock
offset variation within 100 ms. Retain 12–128 records up to 1 MiB.

```sh
python3 tools/child_resolution.py "$LOG" "$KNOWN" "$NEW" \
  --build-root "$ROOT" --report-sha256 "$PIN"
```

Use distinct private fd00::/8 host addresses and a pinned Backbone TMF
fleet build. The tool checks image and boot identities, ESP query timers,
child identity and lease margin. It reports observation intervals relative
to the first pending read's start and the remaining retry timer. Synthetic
transcripts tested the checker. Samples cannot establish uninterrupted
state, the first LAN send, query arrival at P or the cause of a timeout.

#### Correlating two UDP timeouts and a third echo

This optional replay tests a specific trace shape. Use only retained
evidence from an isolated, supervised trial. The observer needs a
separate sleepy Thread peer and a capture on the controller's LAN
after checksum offload. Keep console output, PCAPs, nonces, addresses
and observed MACs private. No command below contacts the network.

For this profile the existing `discovered_udp.py` client used en0,
source port 49153, destination NEW port 5540, `--count 3 --timeout 10`
and the same host clock as both consoles. Its normal exit status for
two misses is **1**. Keep that failure in the original trial. The
diagnostic can describe the misses without counting the service as
healthy. Preserve the complete third observation window, even if the
response arrives near its start.

Independently verify the grant on each intended path, the child's
preferred address, listener and receipts. A preliminary ping, discovery
exchange or child report can affect the cache. Collect the empty cache
read before starting the client and the first pending read after the
first send. No other traffic to or from NEW may appear on this tap.
Use independently identified wired MACs for the host and G.

```sh
python3 tools/child_resolution.py "$LOG" "$KNOWN" "$NEW" \
  --build-root "$ROOT" --report-sha256 "$PIN" \
  --udp-log "$CLIENT" --tap "$PCAP" --macs "$HOST_MAC" "$GATEWAY_MAC"
```

The checker requires two closed timeout windows and one on-time echo
of the third unique nonce. Each window lasts 10–11 seconds with at most
one second before the next send. All three requests must go to G's
wired MAC. The only reply must return through G on the same VLAN stack.
Packet intervals must agree with the host within 100 ms even if the tap
clock has a different origin. Both host clocks must place the second
send before the earliest nominal retry eligibility and the third send
after the latest, allowing 100 ms of uncertainty. This estimate assumes
no intervening cache changes. The logs cannot rule out unobserved
Thread traffic, prove continuous capture or establish why a reply was
missing. Physical peer responses may include operator delay.

To replay synthetic client, tap and console records against all twelve
ordered gateway and parent combinations of a retained build, run

```sh
python3 tests/child_resolution.py --fleet "$ROOT" --report-sha256 "$PIN"
```

The synthetic matrix passed with retained fleets `0931535` and `ee9880a`.

#### Check for early reports during UDP timeouts

For a trace-capable candidate, extend the same three-request trial with
one passive observation on G. The goal is to detect an earlier report
that never reached the Ethernet tap. **Do not send an extra report.**
Use the same host, clocks and console owner as the resolver capture.
Keep the original console log intact and save just these three commands
in a second private JSONL file with the same record format.

1. Between P's opening child table and G's empty cache read, run
   `lab reporttrace HOST NEW` on G with the canonical IPv6 addresses
   used by the UDP client. Require `report_trace=armed`. The original
   one-second gap limit still applies.
2. Watch the flushed client log while the client runs. After the third
   request's `echo` event, run `lab reporttrace end` on G before the
   final `window_end`. The trace lasts at most 30 seconds. Waiting for
   client exit is too late. Always end an armed trace, including after
   a missed echo or an interrupted trial. Retain failed trials separately.
3. Immediately read `lab status` on G. Finish each console command
   within one second and start status within one second of trace end.
   Allow the client to complete its full third observation window.

```sh
python3 tools/child_resolution.py "$LOG" "$KNOWN" "$NEW" \
  --build-root "$ROOT" --report-sha256 "$PIN" \
  --udp-log "$CLIENT" --tap "$PCAP" --macs "$HOST_MAC" "$GATEWAY_MAC" \
  --report-trace "$TRACE"
```

The checker requires one matching arrival and one admission, no
conflict, and the same gateway boot, image, routes and router identity.
It checks both trace formats in the pinned gateway ELF. A second report
fails the check even if the gateway denied it and the tap saw only the
expected echo.

`ingress_after_third_send_ns` gives the range of arrival times consistent
with both host clocks and the board timer, relative to the client's
third post-send timestamp. One constant timer rate must fit both
command intervals and the reported arrival and duration. This diagnostic
assumes at most 1 ms of relative drift per 30 seconds and at most 100 ms
from gateway ingress to client receipt. A later scheduler wake or a very
fast reply before the recorded send time can make the result inconclusive.
These limits are analysis assumptions, not measured hardware guarantees.

The trace matches addresses and ports. The client and tap independently
check the nonce. This cannot prove the origin of a packet or exclude
other ports, traffic outside the trace, or activity elsewhere on Thread.
The parent observations still cover only the initial query interval.
Keep the two timeouts in the result even when timing is consistent.

To exercise the checker against retained trace-capable firmware without
opening a console, run

```sh
python3 -E tests/child_resolution.py --trace-fleet "$ROOT" --report-sha256 "$PIN"
```

On 23 December 2026 the retained `c1bf9e2` fleet passed the original
and extended synthetic matrices. In each of the twelve ordered pairs,
the extension accepted a single admission consistent with the third
echo. With the same client log and tap, it rejected a trace containing
an additional denied report nine seconds after the first send.
