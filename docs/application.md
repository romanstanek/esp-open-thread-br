# Application traffic in the lab

The [automatic Matter test](#automatic-matter-pair) uses a separate,
short-lived grant for one controller socket and one or two Thread devices.

## Manual mode

By default the router forwards only ICMPv6 echo between the fixed wired
host `fd5a:33b4:1701:1::2` and the Thread lab /64 `fd5a:33b4:1701:2::/64`.
For Milestone 2 application tests you can turn on unicast UDP or TCP for
one service port. The opt-in lasts for one session, applies only in manual
mode and allows one protocol and port at a time.

## Commands

```
lab publish
lab service udp 5683
lab stats
lab service off
```

`lab service udp|tcp PORT` requires an active `lab publish` session and
a ready Ethernet gateway. `infra_service_on()` applies the same session
check as `lab reverse on`. Ports 1 to 65535 are accepted. A new `lab service`
command replaces the previous selection. Example `lab stats` output follows.

```
manual_service=udp/5683 service_requests=N service_replies=M service_errors=E service_unreachable=U
manual_service_reports=0
```

`service_requests` counts admitted wired-to-Thread packets.
`service_replies` counts admitted Thread-to-wired packets. The `service_errors`
counter tracks packets handed to lwIP for hop-limit or MTU rejection.
Actual error delivery depends on source selection and output success.
`service_unreachable` counts admitted UDP Port Unreachable messages from Thread.
All four counters are cumulative since boot and include automatic Matter traffic.
`manual_service=off` refers only to the manual grant. Check `auto_matter`
separately. Echo policy is independent. `lab service off` works at any
time, even while boot restore is pending.

## Wired UDP error capture

Use a separate manual session on an isolated bench after the automatic
soak. Confirm the published router owns `fd5a:33b4:1701:1::1` and
the Thread peer is external to the router. Arm UDP 5683 as above.
Record both directions on an independent Ethernet tap after checksum
offload. Save full frames in classic pcap without FCS. Keep the capture
private. Use the fixed wired client on source port 49152 and send two
unfragmented UDP datagrams to that peer on port 5683.

| UDP payload | IPv6 hop limit | Expected ICMPv6 response | Quoted hop limit |
| --- | --- | --- | --- |
| 16 bytes | 1 | Time Exceeded, code 0 | 1 |
| 1,233 bytes | 64 | Packet Too Big, MTU 1,280 | 63 |

Use fresh payloads and wait for the first response before sending the
second. A local send error or source fragmentation leaves this test
unproven. Disable the grant when finished. Check the capture with
independently recorded addresses.

```sh
python3 tools/udp_errors.py "$PCAP" "$THREAD_PEER" "$CLIENT_MAC" "$ROUTER_MAC"
```

The checker expects one exchange per row with strictly increasing
timestamps, at most two seconds per reply, ten seconds total and
the same VLAN stack. It rejects any peer-to-client packet.
Keep other client-to-peer and router-to-client traffic outside the
window except neighbor discovery. It checks both checksums and the
entire expected quote. The pinned lwIP tests expiry before decrementing
the hop limit and checks MTU afterward. It quotes the full short packet
and the first 1,232 bytes of the large one. The host regression wraps
actual lwIP output in synthetic Ethernet records. Physical delivery
still requires a tap capture. Check successful 1,280-byte forwarding,
mesh-side observations and automatic failover separately.

## What is forwarded

The service must run on a Thread peer. The wired host is the client.

| Direction | Source | Destination | Port rule |
| --- | --- | --- | --- |
| Ethernet to Thread | `fd5a:33b4:1701:1::2` only | Any address in the Thread lab /64 | Destination port equals the selected port |
| Thread to Ethernet | Any address in the Thread lab /64 | `fd5a:33b4:1701:1::2` only | Source port equals the selected port |

The following rules also apply.

- The IPv6 next header is the selected protocol. Extension headers and
  fragments are refused.
- The IPv6 payload length fits the received frame. lwIP decrements the hop
  limit once. An authorized packet whose hop limit would expire is passed
  to lwIP, which returns Time Exceeded to the sender.
- Packets up to 1,280 bytes are forwarded. A wired-to-Thread packet of
  1,281 to 1,500 bytes is passed to lwIP only while the Thread MTU is
  1,280. lwIP then returns Packet Too Big to the wired host. All other
  oversize packets are dropped.
- UDP needs its full 8-byte header, and its length field must equal the
  IPv6 payload length. The UDP checksum field must be nonzero. TCP needs at least 20 bytes
  and a data offset within the segment. Port zero is refused.
- Neither endpoint is an address owned by the router. Multicast,
  link-local, other LAN hosts and the router's own `::1` are refused.

The hook drops a Thread-originated TCP SYN without ACK. Both UDP and TCP
return packets must match a Thread peer and client port recently admitted
from the wired host. Up to eight pairs can be active. A ninth pair is
denied until a slot expires. Only admitted outbound traffic refreshes the
default 30-second lab window. Reissuing the grant clears all pairs. This simple
filter cannot authenticate a peer or track TCP sequence numbers. Idle
connections and delayed replies can time out. Use an isolated lab only.

## Delayed Matter reports

After `lab publish`, use `lab service reports` to select UDP 5540 and allow
replies for five minutes from the last admitted wired request for each
peer and client port. Check for `manual_service_reports=1` in `lab stats`.
A reply cannot renew the window. ICMPv6 error quotes still expire at 30
seconds. This setting applies to **all matching UDP traffic**. The router
does not parse or validate Matter subscriptions. A longer window holds
each of the eight slots for longer and increases exposure to spoofed packets.

`lab service udp 5540` clears all client entries and restores the ordinary
30-second limit. The window governs individual entries. The manual grant
itself persists until revoked. Use `lab service off` at the end of the test.

With ESP-IDF sourced, Node.js 24 or 26 and npm installed, run
`tools/test-matter.sh`. It installs pinned dependencies under
`build-matter/` and starts a Matter.js controller and On/Off light on
separate in-memory IPv6 links. A synthetic mDNS relay supplies discovery.
Every application datagram crosses the firmware policy and lwIP IPv6
input in a host process. The harness checks the outgoing interface,
hop decrement, addresses, ports and payload before delivering it.

The controller commissions the light, subscribes and switches it on.
Only the router clock advances by 60 seconds. Switching off locally then
leaves the controller stale under the ordinary grant. The same change
reaches the controller under the reports grant.

The test next moves only the return path to a second preconfigured
router process. That router has no matching client entry. It drops a
local update and return traffic while the controller's Off command
reaches the lamp via the first router. After moving the outbound path
as well, the test requires an identical controller datagram to traverse
the new router before Off completes. On and a new local update then
succeed without recommissioning.

Persistent asymmetric routing remains a limitation of the manual grant.
A longer reply window cannot create state on a router that never saw a request. For a physical
trial, record the request and reply counters on **both** routers and
whether the controller retries before the paths converge.
This test has no radios, physical discovery, automatic router election,
sleepy devices or group commands.

## Automatic Matter pair

The [direct controller trial](matter-controller.md) uses these grants
for on-network commissioning, OnOff commands and subscription checks.

Use only on an isolated lab network. In automatic mode, a command and its
reply can take different routers. After `lab auto` has installed distinct
Ethernet and Thread routes, run this on **each participating router**.
Replace HOST with the wired controller IPv6 address, CLIENT_PORT with its
actual UDP source port and PEER with the Thread device's routable OMR
address. For two devices on the same controller socket, append the
second device's distinct OMR address. No endpoint may belong to the
router. Choose one of the following commands for each router.

```
lab service matter HOST CLIENT_PORT PEER
lab service matter HOST CLIENT_PORT PEER SECOND
```

Check `lab stats` for `auto_matter=1`. The next line reports three
values without listing device addresses or ports.

| Field | Interpretation |
| --- | --- |
| `matter_grants` | Successful installations this boot, including identical replacements |
| `matter_remaining_ms` | Time left on the current grant, up to 300,000 ms |
| `matter_peers` | Number of authorized devices, one or two |

The last two fields read zero after expiry or revocation. A refused
replacement clears the live fields without incrementing the count.
Check each router separately. A count increase cannot identify which
addresses or port were accepted.

The grant permits UDP between
HOST:CLIENT_PORT and port 5540 of each listed peer in either direction,
including a report arriving first. All endpoints must be global or
unique-local unicast addresses on their
respective installed /64s. Packets must pass IPv6 and UDP length checks
and UDP checksum validation, with no extension headers or fragments and
a maximum IPv6 length of 1,280 bytes. Forwarding cannot authenticate
the sender or distinguish Matter from other UDP on the same tuple.

Both peers share a five-minute deadline from installation regardless of
traffic. Each command replaces the complete list. Issuing the single-peer
form removes the second peer. A duplicate, malformed, router-owned or
off-prefix second address closes the entire grant. If either interface
acquires the controller address or a selected peer address during the
window, the router closes the entire grant. Removing that address does
not restore the grant.
Route withdrawal, prefix changes, invalidation, a replacement attempt in
automatic mode or `lab service off` revoke it. Reboot does not restore it.
If the prefixes change while a command waits for the lwIP thread, the
command fails even if the original prefixes return. Expiry and revocation
stop new admissions at the forwarding hook. Frames already handed to
the OpenThread or neighbor discovery queues may still leave later.
A changed controller address or port requires a new grant. This experiment
assumes a known device address and controller socket. Discovery, network
provisioning and controller port selection are separate requirements.

For a hardware trial, record the initial `service_requests` and
`service_replies` on both routers. Verify the light changes on command,
then change it locally after one minute and verify the controller updates
without a read. Capture the counter deltas and the active routes in each
direction. Repeat after switching routers. Confirm a mismatched client
port fails and that the original pair stops working at expiry. Finish
with `lab service off` on both routers. Never record setup codes or keys.

For the two-device trial use an always-on device and a sleepy device.
Record the device type, advertised OMR address, controller port and
sleep interval. Confirm both subscriptions are active. Command each
device independently and check the other device stays unchanged. Trigger
local changes on both and verify unsolicited reports, then repeat after
a router handoff. Check the surviving router's counters and verify no
re-pairing was required. A recovered router needs fresh routes and a new
grant. Verify that removing the second peer blocks its traffic and leaves
the first usable. Record any regrant separately from automatic recovery.

The third case in `tools/test-matter.sh` uses independent lwIP processes
for the two directions from commissioning onwards. It checks that each
router initially sees only one direction, swaps the paths, and verifies
On commands and spontaneous Off reports across two simulated 60-second
gaps. It then discards one command and one report after lwIP output in
separate trials. Each time the harness moves both directions to the
survivor and requires a byte-identical retry there. The path change is
scripted. It does not measure route convergence or simulate radio loss.

The fourth case commissions two virtual lights using one controller
socket. It checks independent commands and reports before and after
swapping the two paths. It loses a command for one light and a report
from the other and checks the corresponding retries through the surviving
router. Both subscriptions must remain active through 299 seconds of
simulated policy time. At 300 seconds only the outbound router gets a
fresh grant. The light acts but the command cannot complete until the
return router gets its own grant at 301 seconds. After swapping paths,
an unsolicited report meets the earlier deadline at 600 seconds. The
harness requires a byte-identical retry after explicit renewal at 600.5
seconds. Only the policy clock jumps. Matter retries use real timers.

The fifth case queues a Toggle after lwIP output while the other light
remains controllable. It discards the first path's queue and delivers
two identical controller retries together on a simulated poll through
the survivor. The test requires exactly one state transition, a later
unsolicited report and two live subscriptions. This delivery gate models
delay and loss. It has no Thread radio, parent election or sleep schedule.
Separate lwIP tests cover an unlisted third device, invalid replacements
and returning to a single peer.

### Missing Matter acknowledgements

The `unanswered` and `unconfirmed` cases in `tools/test-matter.sh`
commission two awake virtual lights. Both paths move to the second
lwIP process before On. For one light the harness discards traffic
after successful lwIP output for 18 seconds, starting at the first On
frame. The other light must remain controllable. The duration comes
from the [simulated ESP resolver settings](renumbering.md#controller-commands-without-a-child-report).
This test uses real Matter.js timers on simulated IP links. It does
not run the Thread resolver or emulate a sleepy device.

| Lost direction | Device state after On | Controller cached state | Fresh OnOff read |
| --- | --- | --- | --- |
| Requests | Off | Off | Off |
| Replies and reports | On | Off | On |

Both directions must produce `PeerAckMissingError`. No dropped packet
is replayed. The harness waits for the gap to end and performs an
explicit read on the same commissioned peer. Only the Off result needs
a new On. A separate Off and another read verify recovery. Both lights
must still be commissioned and subscribed at the end.

Across five repetitions per direction, Matter.js 0.18.2 sent five
byte-identical copies of On, including the initial send. No other
controller frame to that light crossed lwIP during the gap. Elapsed
times below start at the first outgoing frame.

| Traffic discarded | Last transmission | Missing acknowledgement reported |
| --- | ---: | ---: |
| Requests | 2.213–2.397 s | 13.447–13.632 s |
| Replies and reports | 2.204–2.375 s | 13.437–13.608 s |

Waiting for an error can therefore outlast the last actual transmission.
These measurements apply to the pinned simulator sessions. Negotiated
retransmission settings, network timing margins and wake behavior can
change both times on hardware. The 18-second fixture is not a recommended
retry interval. On the bench, [check current state](matter-controller.md#prepare-and-verify)
before deciding whether another command is needed.

### Controller restart and port changes

The `restart` and `rebind` cases shut down the controller
cleanly and create a new Matter.js controller and network adapter from
copies of its in-memory stores. Both virtual lights stay online. One
changes while the controller is closed. The harness swaps the two lwIP
paths, checks the fabric root, fabric and controller identities and
looks up the two original peers without commissioning. It requires
active subscriptions, current state, new device-initiated reports and
independent On commands for both lights.

The first restart keeps UDP port 5550. The second uses 5551. Both
routers must reject the new socket before replacement. After each has
an explicit replacement, both must reject the old socket. Negative
tests replay captured SDK payloads through lwIP in both directions for
each peer. No rejected payload reaches a device. A late report to the
original port may still pass the original grant while the controller
socket is closed. These cases use synthetic mDNS, two awake devices
and a clean object restart in one process. They do not test recovery
from corrupt storage, a crash or a physical device outage.

For a physical trial, identify the controller's wired address and each
device's OMR address independently. Confirm both services advertise UDP
5540. Save a full classic Ethernet pcap on an independent tap after
checksum offload. Keep captures private. With service forwarding off,
attempt a connection to each known peer. The initial requests can
identify the source port even if the routers block them.

```sh
python3 tools/matter_ports.py before.pcap "$HOST" "$ALWAYS_ON" "$SLEEPY"
python3 tools/matter_ports.py active.pcap "$HOST" "$ALWAYS_ON" "$SLEEPY" --require-return
```

Use the first result's `controller_port` in the two-peer grant on both
routers. Run the second check on a new capture after granting. It
requires traffic in both directions for both peers. The checker rejects
port changes within one capture. Run it separately for each restart
phase and compare ports. If a controller uses a different socket per
peer, this grant cannot serve both concurrently. A port change requires
replacing the complete grant on both paths. Confirm the counter advances
once on each and repeat the commands and unsolicited report checks.

To check unicast paths, place the tap on the controller's Ethernet
segment and independently identify the controller and both router MACs.
Use three distinct unicast addresses in colon notation. Save separate
captures for a stable split path and the surviving router.

```sh
python3 tools/matter_ports.py split.pcap "$HOST" "$ALWAYS_ON" "$SLEEPY" \
  --macs "$HOST_MAC" "$A_MAC" "$B_MAC" --expect-path a b
python3 tools/matter_ports.py survivor.pcap "$HOST" "$ALWAYS_ON" "$SLEEPY" \
  --macs "$HOST_MAC" "$A_MAC" "$B_MAC" --expect-path b b
```

The first check requires every outbound datagram to use A's destination
MAC and every return to use B's source MAC. The second requires B both
ways. Both checks require traffic in each direction for each peer on a
single VLAN stack. To inspect a transition with mixed paths, omit
`--expect-path` and add `--require-return`. Compare the per-gateway counts
with each router's counters. These checks identify Ethernet hops only.

Counts include retries. The checker does not decode Matter or establish
commissioning success. Record controller fabric continuity, physical
state changes, subscription events and the absence of re-pairing
separately. Omit credentials and setup codes. Finish with
`lab service off` on each router and check both live fields are zero.

### Encrypted Matter group commands

For the direct controller, follow the [two-light group procedure](matter-controller.md#two-light-group-control).
It derives the group address during enrollment. Group commands require a
separate multicast grant in addition to the two unicast return paths.

The final `tools/test-matter.sh` case commissions two virtual lights.
The [controller](../tests/matter/group.mjs) provisions a fresh group key
set and mapping, adds each endpoint through the Groups cluster, and grants
the group Operate access to that endpoint's OnOff cluster. The SDK emits
one encrypted group Toggle per step to its fabric-derived FF35 address
on UDP 5540. Group commands have no direct response. The test checks
each device's local state transitions and the controller's subscribed
state. A changed device must send the first unicast datagram for its
report through the existing unicast forwarding harness.

| Step | Group grant | Members | Expected state changes |
| --- | --- | --- | --- |
| First enrollment | A | Left | Left only |
| Second enrollment | A | Both | Both once |
| Revoke A | Neither | Both | None |
| Grant B and swap unicast paths | B | Both | Both once |
| Remove left endpoint | B | Right | Right only |

Two independent [host processes](../tests/matter_group.c) receive each
multicast packet. Each uses lwIP IPv6 input and the firmware group policy.
The inactive gateway must drop it. The active gateway must deliver the
original packet with one hop removed to the Thread queue boundary and
drop an immediate duplicate. Only after that check does the harness
relay the payload to SDK networks that joined the group. Both unicast
subscriptions must remain active. The fixture restricts the controller
socket to 5550. Production group policy checks the source address and
destination port.

These multicast processes have simulated primary roles and listener
snapshots. They are separate from the unicast processes. The grant
transition is explicit. No Thread radio, MLR, MPL, sleepy polling or
automatic primary election participates. For a physical trial follow the
[backbone procedure](multicast.md#multicast-with-automatic-routing) on an isolated bench.
Identify the actual fabric group address and verify live registration
before granting. Repeat the table with synchronized captures on the
wired and Thread links and local state evidence on both devices. Record
the sleepy poll interval, duplicate counts, subscription reports and
any explicit regrant. Revoke temporary group and unicast grants at the
end. Keep fabric keys, setup codes and captures private.

### Encrypted group delivery through Nexus

After running `tools/test-return-path.sh` with and without `--radio-only`
and `tools/test-matter.sh`, run `tools/test-matter-nexus.sh` in the same
SDK environment. It rebuilds the bridges and the Nexus target for both
configurations. It runs the five steps above with seeds 1, 3 and 56 on
each build. Only the group payloads take this additional path.

The [bridge](../tests/matter/nexus.mjs) sends each SDK datagram to a
[single simulated Thread partition](../tests/matter_mlr.hpp). The
harness mirrors SDK membership on a Thread router and a sleepy child
whose only radio link is to that router. The child polls every five
seconds. Its parent must hold the sleepy child's group address. Both
UDP sockets stay open even when the corresponding light is outside
the group. A command can reach a light only through bytes read from
its own socket. The test checks the tuple, hop limit, exact payload,
poll counter and absence of duplicate or nonmember deliveries over
20 simulated seconds per step.

The initial primary is a native Nexus backbone router. It receives the
first two packets from a simulated wired node after the separate host
policy checks. The Thread leader runs the OpenBR firmware adapter as
secondary. Two seconds after arming standby, the harness cuts power
to the original primary. The next packet is a negative probe into
the secondary and must stay blocked. The test waits for promotion,
fresh multicast registration and a usable grant. The replacement's
lwIP input and actual Thread transmit queue now carry the fourth
command. The test restores the original router from retained settings,
checks its secondary role, unsubscribes the awake member and requires
the final command to reach the sleepy child alone.

If the five-minute standby permission has expired at either send, the
test first verifies rejection, explicitly grants access and resubmits
the packet. The two `rearmed` values in the log refer to the fourth
and fifth commands. A grant is independent of the controller's fabric.

In six encrypted trials, both lights received the fourth command without
renewing the Nexus standby grant. Four trials needed a new grant before
the final command. All six preserved the controller subscriptions.
The separate host bridges still switch explicitly. Discovery and unicast
reports stay on the original host harness. The Nexus clock advances
independently of Matter.js time, so this cannot establish subscription
survival through a real outage or physical sleepy-device operation.

The separate [packet regression](../tests/matter_mlr.py) uses fixed
64-byte synthetic payloads with seeds 1–100 per build. Its results
describe simulated packet delivery, independently of Matter encryption.
The takeover interval starts at power loss and ends when ready to test
the next command, including a snapshot wait if permission has expired.
Reboot time ends when the returning gateway regains router status.

| Simulated observation | Radio only | TREL enabled |
| --- | ---: | ---: |
| Takeover time | 180.5–299.8 s | 183.5–291.5 s |
| Reboot time | 19.2–138.3 s | 19.4–138.6 s |
| Delivery to both after takeover | 0.7–4.8 s | 0.7–4.8 s |
| Sleepy-only delivery after reboot | 0.1–4.9 s | 0.1–5.0 s |
| New grant needed at takeover | 1/100 | 0/100 |
| Additional grant needed after reboot | 63/100 | 62/100 |

A separate [queue regression](../tests/mlr_recovery.py) covers five
power-cut scenarios and two live-router controls with 100 seeds each,
both radio-only and with TREL. After the original router returns as
secondary, the survivor queues a datagram, revokes the grant and grants
the same tuple again before draining the queue. A new datagram uses
a distinct payload. In all 1,000 simulated power-cut runs the old packet
was dropped and the sleepy subscriber received the new packet once.
The awake nonmember received neither packet during the 20-second
observation. The grant change is deliberate and does not extend the
five-minute permission.

## Manual reset and isolation

The grant is held in RAM only and is never saved. It is tied to the current
routing generation. These events clear it.

- `lab service off`
- Ethernet disconnect or any other policy invalidation
- `lab_disable()`
- switching to automatic mode, where the grant is always refused
- reboot

Reverse echo (`lab reverse on`) and service forwarding are separate
grants. Turning one on or off does not change the other. A failed session
check for either command clears both grants, because the session is no
longer valid.

Only ICMPv6 echo requests use the election FIFO while a promoted router
waits for its first Thread neighbor. UDP and TCP packets are never held.
A UDP source port from 32768 through 33023 shares its first byte with the echo
request type, so the hook checks the next header first. During election
these packets are forwarded or dropped immediately.

## Closed UDP ports

With an active UDP grant, a Thread peer may return ICMPv6 Destination
Unreachable, Port Unreachable (type 1, code 4) to the wired client. The
router verifies the ICMPv6 checksum and requires a hop limit above one
and a packet that fits both the Ethernet MTU and the 1,280-byte limit.
The quoted request must include the complete IPv6 and UDP headers and
a nonzero hop limit. Its addresses must reverse the outer
addresses, and its ports must match the service and a live client entry.
The quote may omit UDP data. The quoted UDP length and checksum must match
a pending request. Identical headers can still match multiple requests,
so this check does not authenticate the sender.

Each admitted wired UDP request allows one Port Unreachable response.
Each peer and client port pair retains the two most recent unanswered
requests. Errors may arrive in either order. A third request replaces
the oldest pending entry. Invalid errors consume no allowance. Ordinary UDP
replies remain independent. Errors never create or refresh client entries,
and each unused allowance expires 30 seconds after its own request.
A later datagram on the same client port can keep ordinary replies
open without extending an earlier error allowance.

## Tests

`tests/policy.c` covers the default denial, invalid grants,
independence from reverse echo, wrong port and protocol, inbound
connections, header and length validation, address scope, invalidation,
link loss, stale sessions and refusal in automatic mode.
`tests/transit.c` runs UDP and TCP through the real lwIP input and
forwarding path. It checks the hop limit and the exact forwarded bytes, and
rejects router-owned peers. Tests verify generated ICMPv6 checksums and
quoted endpoints, then confirm that rejected requests leave no reply
window. Split-buffer tests cover complete and truncated quotes, incorrect
checksums, endpoint substitution, expiry and regrant. The suite also
checks the election queue, link loss and `lab_disable()`.

The host harness passes a forwarded request to a separate lwIP interface
with no UDP listener. It feeds the resulting Port Unreachable back through
the router twice and expects exactly one copy on Ethernet. A second test
uses a Thread reply with hop limit one. Only an active client entry
permits Time Exceeded back to the peer. The harness checks the ICMPv6
checksum, quoted endpoints and ports, and confirms the error does not
extend the client window. Both interfaces are simulated.

A replacement router may receive a report before any wired command.
In the automatic Matter host test a peer sends a hop-limit-one UDP
report from port 5540 to the pinned client port 49153. With a preferred
Thread address, lwIP returns Time Exceeded on Thread one millisecond
before the five-minute grant ends. At the exact deadline the same
report produces no response. This checks error handling and grant
expiry with synthetic traffic. It does not exercise a commissioned device.

## Manual mode limitations

- The router forwards one protocol and port, and the service must be on
  the Thread side. A service on the wired host cannot be reached from
  Thread.
- The router generates Time Exceeded and Packet Too Big itself. ICMPv6
  errors from other routers and all peer errors except the UDP case above
  are dropped.
  Thread-to-wired packets over 1,280 bytes are dropped without an error.
- Endpoints remain responsible for transport checksum validation. lwIP forwards the bytes as
  received.
- The manual grant is unavailable in automatic mode. Physical application
  traffic still needs verification in both modes.
