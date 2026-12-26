# Operating guide

Use an isolated Ethernet link and spare devices. The console is on the
host's USB Serial/JTAG port. `ot ...` is the OpenThread CLI, `lab ...`
controls routing. `lab` without arguments prints the command list.

## First start

1. Flash the board and open the console. Nothing routes after boot.
2. Commission the private Thread dataset with the `ot dataset` commands,
   then `ot ifconfig up` and `ot thread start`. The dataset is stored in
   the `br_lab` partition. The network must be named `OpenBR-Lab`.
3. Wait until `ot state` shows `leader` or `router`.
4. Connect Ethernet, then choose one mode. Reboot to change modes.

`lab status` shows the image digest (`app_elf_sha256`, the same value
the build printed), radio link settings, Thread role and the outcome of
automatic startup. `lab stats` shows the packet counters and which grants
are active.

## Automatic mode

`lab auto` starts OpenThread's routing manager. The router sends router
advertisements on Ethernet, so the wired host needs SLAAC and must accept
Route Information Options. It publishes an off-mesh-routable prefix and
routes in Thread Network Data.

Routing is guarded. Advertising starts only once the router has a
neighbor on its Thread partition, and it is withdrawn when the router is
alone, when the partition changes, or when the dataset no longer matches
the one the session started with. A lone leader waits without advertising.

| Command | Effect |
| --- | --- |
| `lab auto` | Start automatic routing |
| `lab stop` | Withdraw routes and stop for this session, or cancel a pending startup |
| `lab rio` | Show the route information this router advertises |
| `lab reverse HOST PEER` | Also allow echo requests from one Thread peer to one wired host |
| `lab reverse off` | Remove that grant |
| `lab service matter HOST CLIENT_PORT PEER [SECOND]` | Allow UDP between one controller socket and one or two Thread devices for a short time |
| `lab service off` | Remove that grant |

With two routers on one link, set the shared prefix and the preferred
gateway with `ot br omrconfig` and `ot br rioprf`.

## Manual mode

`lab publish` is the fixed-address baseline. It needs this router to be
leader of `OpenBR-Lab`. It sends no router advertisements.

```text
Ethernet host                  router               Thread peer
fd5a:33b4:1701:1::2  ------  fd5a:33b4:1701:1::1 ~~~ fd5a:33b4:1701:2::/64
```

Give the wired host the address above and a route to
`fd5a:33b4:1701:2::/64` through `fd5a:33b4:1701:1::1`.

| Command | Effect |
| --- | --- |
| `lab publish` | Publish the Thread prefix and the Ethernet return route |
| `lab reverse on`, `off` | Allow echo requests from Thread to the wired host |
| `lab service udp PORT`, `lab service tcp PORT` | Allow one protocol and port between the wired host and Thread |
| `lab service reports` | Allow Matter reports on UDP 5540 |
| `lab service off` | Remove the service grant |

## What is forwarded

The filter in `main/policy.c` denies by default. Without a grant, only
ICMPv6 echo requests from the Ethernet side to the Thread prefix and
their replies pass. Each command above adds one narrow grant. All grants
start off at boot and end when routing stops, the link drops or the
prefixes change. Packets with extension headers, fragments and packets
over 1280 bytes are never forwarded. The filter does not authenticate
application sessions.

## Services

All of these are in every image and off until started. Start them after
`lab publish` or once automatic routes are ready.

| Command | Effect |
| --- | --- |
| `lab srp on`, `off`, `status` | Thread SRP server and DNS-SD responder |
| `lab srp mdns on`, `off` | Ethernet mDNS with the SRP advertising proxy and discovery proxy |
| `lab srp mdns require` | Automatic mode: also withdraw SRP if mDNS fails |
| `lab srp mdns follow` | Automatic mode: allow a fresh start after the Thread prefix is replaced |
| `lab mld on`, `off`, `status` | Track multicast listeners on Ethernet and Thread. Forwards nothing by itself |
| `lab btmf on`, `off`, `status` | Backbone Router service over Ethernet |
| `lab group ADDRESS PORT` | Manual mode: forward one multicast group and UDP port while this router is primary |
| `lab group [standby] ADDRESS PORT HOST` | Automatic mode: the same for one wired sender. `standby` reserves it for the next promotion |
| `lab group off`, `status` | Remove or show the group grant |

Service discovery and multicast forwarding have simulation coverage only.
See the [roadmap](../ROADMAP.md).

## Starting without a console

The default is to stay idle after boot. To have a spare come up by
itself, get automatic routing running the way you want it, then save a
boot profile.

| Command | Effect |
| --- | --- |
| `lab boot` | Show the saved profile without printing credentials |
| `lab boot save auto` | Save the current prefix configuration and let OpenThread choose the route preference |
| `lab boot save low`, `med`, `high` | Save it with a fixed route preference |
| `lab boot check` | Compare the saved profile with the running session |
| `lab boot off` | Remove the profile for future boots |

The profile stores a fingerprint of the dataset. If the dataset changes,
or the profile is missing or invalid, the router stays idle. On a match
it starts Thread, waits for a router or leader role and for Ethernet,
then applies the saved settings. `lab stop` cancels a pending start.

## Health and recovery

- `lab health` prints uptime, reset cause, heap and stack headroom,
  Thread buffers and radio link counters.
- If the `nvs` or `br_lab` partition cannot be initialised, routing stays
  off. `storage-status` shows which partition failed. `reset-storage`
  explains the options, and `reset-storage <partition> ERASE` erases that
  one partition and restarts. Erasing `br_lab` deletes the Thread dataset.
  Nothing is ever erased automatically.
- Dual-slot images (`--ota`): a newly written image runs as a trial and is
  confirmed only after local startup checks pass. Otherwise the bootloader
  returns to the previous slot. `lab ota` shows the slot and trial state.
  There is no update transport, so images are written over USB.
- P4: `lab usb` shows the USB radio link. Images built with
  `--usb-recovery` add a bounded reopen and radio reset after a lost link.
  See the [P4 notes](../experiments/p4-router/README.md).

## Bench recorders

Images built with `--diag` add commands that record what the packet
path did with one probe stream, without changing any decision:
`lab trace`, `admittrace`, `returntrace`, `droptrace` and `reporttrace`
(each takes addresses to start and `end` to print the result), plus
`lab echoqueue` and `lab fragtimeouts`. Standard images leave them out.
