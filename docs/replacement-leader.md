# Physical failure of the replacement leader

Use a supervised, idle, isolated bench outside any soak. The Mac sends
through **B** throughout. Lower B's Thread external route preference so
the peer returns traffic through **A**, then remove power from A while
B is still advertising low preference. A must already be the Thread
leader for the main trial. This is a fault injection experiment. Never
use the [Nexus timings](../FAILOVER-PLAN.md) as a shutdown delay.

## Establish the paths

Use two verified OpenBR gateways in automatic mode and a separate attached
FTD router with forwarding off. Leave all three within direct radio range.
Keep the Mac, tap, switch, B and peer independently powered. Identify
both Ethernet MACs and the Mac's wired address independently. Save private
backups and verify the original boot settings and automatic preferences
before proceeding. A displayed `med` alone cannot identify an override.

Record these commands on both gateways before and after each trial.

```text
lab boot
lab status
lab health
ot state
ot leaderdata
ot leaderweight
ot br state
ot br routeprf
ot br rioprf
ot br omrconfig
ot br omrprefix local
ot br omrprefix favored
ot br onlinkprefix favored
ot netdata show
```

On the peer record `ot state`, `ot rloc16`, `ot leaderdata`, `ot router table`,
`ot netdata show`, `ot ipaddr -v` and `ot counters mac`. Require a common
partition, distinct locators, two ready gateways, B as router, and just
two medium `fc00::/7` routes. For comparison with the weighted trial,
verify B supplies the favored OMR and reports local weight 66. Record
the leader's partition weight separately. Never force the election.

Use fresh private directories with `umask 077` on each capture host.
On an independent bidirectional Ethernet tap at the Mac, set `TAP` to
its capture interface and run the following in the trial directory.

```sh
tcpdump -i "$TAP" -y EN10MB -s 0 -U -w lan.pcap 2>capture.log
```

Keep the Mac awake. Set `IFACE` to its wired interface and `PEER` to the
peer's preferred OMR address. In separate Mac terminals run the continuous
probe and repeat the route lookup with timestamped output.

```sh
ping6 --apple-time -n -B "$IFACE" -i 1 -s 8 "$PEER" >run.ping 2>&1
route -n get -inet6 "$PEER"
```

Use one quiet stream. Verify request destination MAC B and reply source
MAC B at baseline, matching the IPv6 endpoints, echo identifier, sequence,
payload and checksum. Keep the source address and destination fixed.
Binding an interface does not pin a gateway. Reject any run with another
ingress, missing capture coverage or ambiguous MAC ownership. Leave RIO
preferences, host routes and caches untouched.

## Controls, cut and rollback

1. First rehearse with **no cut**. On B run `ot br routeprf low`.
   Poll the peer's `ot netdata show` until B is low and A medium.
   Require consecutive matched B-outbound, A-return probes and corroborate
   with `lab stats` request growth on B and reply growth on A. Clear with
   `ot br routeprf clear` on B, verify both medium and continued delivery.
   Equal preference need not restore the same return path. Re-establish
   the baseline before every independent trial.
2. In one control cut leader A with both preferences medium and no
   override. In another, repeat the low-B cut with A as a router and
   the peer as leader. Record which gateway actually returned the last probes.
   Loss of an unused path is a different control. Keep probe cadence,
   topology and observation windows comparable.
3. For the leader-loss run, repeat the demotion. Predeclare the required
   number of verified A returns and a steering timeout. Cut A only after
   those returns, with B still low and A still leader. Record the actual
   supply fall independently, including any uncertainty or back-power
   from USB. A switch command, console loss, Ethernet unplug, reset or
   `lab stop` cannot establish silent power loss. Keep A off through the
   bounded observation window unless recovery requires intervention.
4. Predeclare a rollback deadline relative to the physical cut. For a
   five-probe comparison, schedule B's clear after five post-cut sends
   and record which reply deadlines actually expired. Preserve late
   arrivals. Never wait indefinitely for missing replies or MAC counters.
   Verify B's `ot br routeprf`, then independently record peer Network Data,
   roles, partitions, favored prefix and six consecutive matched returns
   through B. Report a timeout or peer address change as incomplete.

Before the cut, abort on lost traffic, unexpected role or prefix changes,
or uncertain steering. On abort clear only the trial override on B.
Restore A's power and original operating state, verify attachment, routes,
preferences and boot profiles, then confirm fresh full-size probes with
`ping6 --apple-time -n -B "$IFACE" -c 5 -s 1232 "$PEER"` after stopping
the continuous stream. Record interventions. Never erase or replace a
dataset to recover a trial.

## Interpret the timestamps

Calibrate capture, console and physical edge clocks before and after.
Record clock error and both ends of each serial exchange. Preserve raw
output, including asynchronous election events. Board uptime milliseconds
need their own mapping to the capture clock.

- Report cut minus command write, cut minus CLI `Done`, and cut minus
  first matched A return separately. `Done` confirms local processing.
  Peer Network Data shows propagation. `ot nexthop` takes a supplied
  locator and cannot identify which external router the peer chose.
  For a single stable switch, bound selection between the request of the
  last B return and the first A return, allowing for clock uncertainty.
- A Thread Management Framework Server Data CoAP ACK from A acknowledges
  B's registration exchange. To claim receipt at B, correlate that request
  and ACK at B by CoAP message ID, timing and endpoint identities,
  accounting for the Leader ALOC. Use independent decoded evidence.
  A radio MAC ACK covers one link-layer frame on one hop.
  Correlate frames and ACKs on a passive radio trace. Aggregate MAC counters
  cannot establish either ACK time. Mark unavailable evidence unknown.
- Report clear, local readback, promotion, peer reattachment, peer route
  restoration and first sustained delivery separately. Preserve missed
  sequences even without retry expiries. The existing maintenance checker
  expects the Mac gateway to change and cannot qualify this fixed-ingress trial.

Stop captures cleanly and check drop counts. Keep raw logs, packet traces,
identities and any decoding material private. Publish only redacted roles,
relative timings, uncertainties, counts and failure reasons.

## Replay the fixed-ingress capture

From the repository root, supply the path to the unmodified classic
Ethernet pcap, IPv6 endpoints and independently verified MAC addresses.
Use the beginning of the low-preference write on B for `STEER_NS`,
the measured power edge on A for `CUT_NS` and the beginning of the
clear write on B for `CLEAR_NS`. All three are Unix nanoseconds on the
tap clock. Reject a trial if clock uncertainty could change the ordering
of a required event and a packet. Preserve the original markers.

```sh
python3 tools/leader_trial.py "$PCAP" "$HOST" "$PEER" \
    --macs "$HOST_MAC" "$B_MAC" "$A_MAC" \
    --steer-ns "$STEER_NS" --cut-ns "$CUT_NS" --clear-ns "$CLEAR_NS"
```

This replay applies to the main power-loss trial. It requires at least
three complete B returns before steering, no outstanding requests at
the cut and at least one A return to a request sent after steering.
It rejects a return to B before the cut once A has replied. All requests
must use B and the same echo identifier, payload size and VLAN stack.
The checker allows a 750–1,250 ms interval between requests, sequential
16-bit wrap and at most 65,536 sends. Require at least five sends between
cut and clear and six successful final requests after clear. Any matching
packet tied with an event timestamp invalidates the ordering.

`first_a_before_cut_ns` measures time from the first observed A reply to
power loss. `first_b_after_cut_ns` measures time from the cut to the first
reply through B for a post-cut send. `sustained_after_cut_ns` uses the
arrival of the first probe in the earliest run of six successful
post-clear requests in send order. Count losses by when the request
was sent. A pre-clear request answered after clear increments
`late_pre_clear_replies` and does not count as missing.

An exit status of zero establishes this packet sequence only. It cannot
verify the cause of loss, a physical power edge, leader identity, CoAP
delivery, radio timing or completeness of the tap. Preserve failed and
ambiguous runs. Do not use this checker for the no-cut rehearsal.
