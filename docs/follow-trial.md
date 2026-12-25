# Replay a survivor's mDNS follow experiment

Use the [isolated two-router procedure](srp.md#follow-a-replacement-thread-prefix)
outside endurance testing. This check covers one direct OMR /64 replacement
on the survivor B. Keep B's Ethernet link, on-link /64 and Thread partition
unchanged. Use the pinned mDNS profile and one dedicated Thread publisher
with a single `_demo._udp` service. Record the firmware identities, both
routers' Ethernet MACs and link-local addresses, the peer's preferred OLD
address and the authoritative fault time independently.

## Collect a positive trial

1. On an independent Ethernet tap start a full classic pcap before initial
   announcements. Capture IPv6 multicast mDNS in both directions with
   intact checksums, one VLAN stack, no truncation and zero capture drops.
   Use the same clock for the tap, console recorder and fault marker.
2. Start the peer's registration on A and confirm a complete live multicast
   publication from A. Keep name, host, TXT and UDP port unchanged. Make
   sure B is automatically routing, with no local registrations. Run
   `lab srp on`, then `lab srp mdns follow` on B. Wait for `state=running`,
   `socket=1`, `mdns_required=1` and `mdns_follow=1 pending=0`.
3. Start a new private JSONL log. Use the existing console owner to poll
   **only** `lab srp status` on B about twice a second. Start before the
   fault. Record every poll, including failures. Preserve the raw console
   separately. Do not restart the server, reissue follow or change the
   routing session during the measurement.
4. Disconnect **A's Ethernet cable** and independently timestamp the edge
   in Unix nanoseconds. Leave A disconnected. Verify the OLD-to-NEW route
   change and the peer's preferred NEW address independently. Keep polling
   through the pending interval, socket reopen, client registration and
   complete NEW multicast answer. Save at least one more successful poll
   after the answer. Stop recording before reconnecting A.
5. Confirm the new SRP server selection, matching registration on B, fresh
   browser resolution and actual peer delivery separately. Save gateway
   counters, peer address lifetimes and browser events. After the trial
   use `lab srp off` to cancel follow and stop lab discovery. Restore A
   and the original bench configuration.

### Status JSONL

Each line is one JSON array in this exact order. The console adapter can
serialize it as follows, using timestamps around the entire command and
response on the shared clock.

```python
print(json.dumps([start_ns, end_ns, survivor_link_local, survivor_mac,
                  "lab srp status", reply]), file=log, flush=True)
```

Use unscoped link-local text and colon-separated Ethernet MACs from the
independently mapped console. Keep all six output lines in `reply`, with
no prefixes, command echo, prompt or other text. Their order is `srp`,
`dnssd_success`, `mdns`, `mdns_lwip`, `mdns_required`, `mdns_follow`.
The last line disappears if follow disarms. Do not synthesize it. Polls
must take at most one second, never overlap and start at most one second
apart. These are evidence requirements for resolving a short transition.
Do not interpolate missing records. Treat any rejected run as inconclusive
and inspect the originals.

## Replay offline

From the repository root, using private file paths and the measured
values in your shell, run the following. Replace the example labels and
TXT if needed. The default service port is 5540.

```bash
umask 077
python3 tools/follow_trial.py "$RUN/transition.pcap" "$RUN/survivor.jsonl" \
  "$FAULT_NS" "$OLD_ROUTER" "$NEW_ROUTER" bench lab-node v=1 \
  "$OLD_PEER" "$NEW_PEER" --port 5540 > "$RUN/follow.json"
```

Add `--through-final-poll` to check the replacement through the last
status reply. Keep recording the tap through that reply. Once the four
records first overlap, each must remain live through the reply. Refresh
before expiry. An announcement at the expiry timestamp or after a
goodbye cannot fill a gap. The replay reports
`discovery.live_through_final_poll_ns` relative to the cut and records
the first later interruption if the capture includes one. This checks
advertised lifetimes only. Verify application delivery separately.

A successful replay requires an initially empty armed server, one
observed pending interval with both services off, one fresh socket open
and a final single host and service. The backend remains bound while
closed. Keep the trailing `released` field after `stops` in every
`mdns_lwip` row. A pending poll can show `open=0 socket=0` while the
TCP/IP thread is still closing the old socket. At least one pending poll
must confirm `released=1` before rearm. It must stay set through the last
pending poll. If teardown is still incomplete when the worker attempts
the restart, it cancels follow and leaves SRP and mDNS off. A later
release cannot revive the request. Armed and rearmed samples require `released=0`, including
while opening. Earlier logs without this field cannot establish release.

The new SRP server may briefly be `stopped` with port zero while
waiting for Network Data. The pinned unicast server advances its port
once on enable, wrapping from 53554 to 53535. The socket can open
asynchronously. Reject a run if a poll still shows `socket=0` and
started at least three seconds after the first rearmed reply finished.
A late first positive poll alone cannot establish a missed socket deadline.
This setup interval is separate from the preceding pending interval.
All counters must be monotonic. Open failures and forced
stops cannot rise. Both multicast submissions and lwIP transmissions
must advance after the pending interval.

The two timing brackets use nanoseconds relative to the cut. They span
the last command start in one state and first command completion in
the next, with pending onset bounded below by the cut. They must be
consistent with a 3000 ms qualification interval and a final worker poll
no more than 1000 ms later, allowing millisecond rounding. Console polls
cannot establish the exact transition time or the internal worker cadence.

The nested `discovery` report uses the [multicast gap check](srp.md#physical-discovery-and-udp-evidence)
with `--new-peer`. It requires a complete live OLD set at the fault and
overlapping replacement PTR, SRV, TXT and **NEW AAAA** from B on a
different /64. Earlier individual records do not establish a complete
replacement. The first complete set does not guarantee continued
publication, client cache behavior or delivery. The console identity
labels are operator-supplied. A matching tap MAC and link-local source
cannot authenticate the console or prove an automatic restart. Preserve
the full command history. Keep the separate `require` and local cable-loss
negative controls from the linked procedure outside this positive replay.
