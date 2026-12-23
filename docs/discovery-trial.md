# Physical SRP and mDNS lifecycle trial

Use a spare border router, a separate Thread peer and a Mac on one
isolated Ethernet link. This attended procedure tests Thread registration
and LAN discovery. No application needs to listen on the advertised port.
Keep UDP/TCP transit, reverse echo and automatic routing disabled. Leave
any active failover bench or soak intact.

## Prepare the bench

The standard images have SRP and DNS clients. The border router needs
the separate factory mDNS image. In the pinned ESP-IDF environment, build
the actual spare's profile, for example `tools/build.sh --mdns waveshare`.
Use the [manual bench setup](../README.md#physical-ping-test) with verified
backups, matching flash layout and the mDNS build directory throughout.
After attended installation, save `lab status` privately and compare it with
`python3 tools/verify.py build-mdns-waveshare --status-log private/discovery.status`.
Substitute the actual profile throughout. A Thread-only SRP image cannot
test Ethernet discovery.

1. Start with a fresh boot in manual mode, automatic boot routing off.
   A previous `lab auto` requires a reboot even after `lab stop`.
   Confirm `ot networkname` is OpenBR-Lab, `ot state` is leader on the
   border router, and `ot partitionid` matches the attached peer. Keep
   only one SRP server. Stop on any unexpected server, identity change,
   loss of leadership, duplicate gateway address or failed command.
2. On the peer, record `ot srp client state`, `ot srp client autostart`,
   `ot srp client host` and `ot srp client service` **before** enabling
   the server. Use an idle client with no host or services. Record
   `ot srp client leaseinterval` and `ot srp client keyleaseinterval`
   so you can restore them. Never clear another registration.
3. On the Mac confirm the isolated interface name and substitute it for
   `en0` below. Keep this browser open through the trial. Choose unused
   instance and host names. If either name is already present, change
   it consistently throughout. Use a fresh namespace on repeat trials.

   ```sh
   dns-sd -i en0 -B _demo._udp local.
   ```

   Record elapsed times on one clock. For wire evidence, use an authorized
   capture of IPv6 UDP 5353 on this interface. Keep captures and console
   logs private. Record the router's source, answer TTLs and goodbye
   records separately from browser events. A fresh browser can reuse the
   system cache.

## Register on Thread with Ethernet discovery off

On the leader run the following commands one at a time.

```text
lab publish
ot netdata show
ot ipaddr mleid
lab health
lab srp status
lab srp on
lab srp status
ot srp server lease
ot netdata show
```

Confirm the manual on-mesh prefix `fd5a:33b4:1701:2::/64`, the external
route `fd5a:33b4:1701:1::/64` and a preferred address in the on-mesh
prefix on the peer (`ot ipaddr -v`). Wait for Ethernet duplicate address
detection. Before enablement expect `state=disabled owned=0`. Afterward
poll until the DNS/SRP entry appears and the server reports
`state=running owned=1`, a nonzero port, zero hosts and services, and
`mdns_lwip` with `socket=0`. Record the leader's mesh-local EID as
`<leader>`. Only read the upstream server settings. Use the lab commands
for control.

On the peer, request a 180-second lease and a 900-second key lease.
Confirm the selected SRP server belongs to this leader and its port
matches the status line before adding any records.

```text
ot srp client leaseinterval 180
ot srp client keyleaseinterval 900
ot srp client autostart enable
ot srp client server
ot srp client host name lab-node
ot srp client host address auto
ot srp client service add bench _demo._udp 12345 0 0 03763d31
ot srp client service
```

Wait for `Registered`. The TXT bytes encode the length 3 followed by
`v=1`. Check `lab srp status` for one live host and one live service.
Record `ot srp server service` on the leader, including granted lease,
remaining lease, TTL and addresses. Query from the peer, replacing
`<leader>` with the recorded IPv6 address. DNS uses port 53.

```text
ot dns browse _demo._udp.default.service.arpa. <leader> 53
ot dns service bench _demo._udp.default.service.arpa. <leader> 53
ot dns resolve lab-node.default.service.arpa. <leader> 53
```

Require the expected instance, host, port, TXT and peer address. The
server CLI prints the TXT value in hex (`v=31` for ASCII 1).
Check for increases in `dnssd_srp` and `dnssd_success`. While these
queries succeed, observe at least 10 seconds with no matching Ethernet
announcement or browser addition. Treat silence alone as inconclusive
until the next positive control works.

## Enable the proxy and change the record

On the leader run `lab srp mdns on`. Poll `lab srp status` until
`mdns_lwip` reports `socket=1`. Record transmit, receive, failure and
drop counter deltas. Keep the client registered throughout this step.
The existing instance should appear on Ethernet. In separate Mac terminals
resolve it and the returned host name.

```sh
dns-sd -i en0 -L bench _demo._udp local.
dns-sd -i en0 -Q lab-node.local. AAAA IN
```

Verify port 12345, TXT `v=1` and the peer's on-mesh address. Check the
interface and source of fresh answers. If discovery fails, inspect the
[IPv6 binding limits](srp.md#experimental-ethernet-mdns-socket-binding)
and the socket counters. Record unresolved results as failures or
inconclusive observations, never as proof of absence.

On the peer run these lines back to back while the existing lease is
still valid. `clear` frees the local service without sending a deletion.
Reusing its name updates the registered record.

```text
ot srp client service clear bench _demo._udp
ot srp client service add bench _demo._udp 12346 0 0 03763d32
ot srp client service
```

Wait for registration, repeat the Thread queries and restart the Mac
lookup. Require one live instance with port 12346 and TXT `v=2`. Check
that old values disappear after their observed cache lifetimes. Record
any gap or duplicate. Then run `ot srp client service remove bench _demo._udp`
and wait for the client list to empty and the leader's live service
count to fall to zero. Require the old instance to disappear from both
browses. Confirm the server remains running and the socket open.

## Rename, renew and expire silently

Register a replacement on the peer.

```text
ot srp client service add studio _demo._udp 12347 0 0 03763d33
ot srp client service
```

Repeat the positive checks using `studio`, port 12347 and TXT `v=3`.
The original `bench` must stay absent. Sample `ot srp server service`
periodically while the client runs. Observe the remaining lease rise
on renewal and keep checking through the original expiry time. A
registration that disappeared and returned fails the continuity check.

For silent loss run `ot srp client host clear` on the peer. This clears
the test host and services locally without deregistering them. Leave
Thread, Ethernet and the server up. Confirm the client service list is
empty **and** the server still has the live record immediately afterward.
Record the last renewal and remaining lease at this point. If a late
renewal arrives, use its new expiry and record the change.

Sample more frequently near expiry. Bound disappearance between the last
live and first absent samples. Record separately the live count change,
Thread lookup result, any TTL-zero goodbye and Mac removal. Confirm
neither instance reappears after the last advertised TTL. A retained
`deleted: true` record may hold the key until its key lease expires.
A timeout without a working control is inconclusive. Repeat the registration
with a fresh host name and instance to confirm both paths still work.
Repeat the host name and address commands before adding the service
because the silent clear erased both. Run `ot srp client host remove 1`
while the client and server are still active. Confirm both live counts
return to zero and the control instance disappears on both networks.

## Cleanup and evidence

- If aborting with a registered test host, use
  `ot srp client host remove 1` while the server is reachable and wait
  for removal. After a local clear, verify server expiry instead. Keep
  any outstanding lease or cleanup failure in the report.
- On the idle test peer run `ot srp client autostart disable` and
  `ot srp client stop`. Restore both saved lease intervals. On the
  leader run `lab srp mdns off`, check `socket=0`, run `lab srp off`
  and check `state=disabled owned=0`. Verify the DNS/SRP entry disappears
  from Network Data. The DNS responder follows the Thread interface.
- Restore the original client autostart setting. Stop the Mac tools with
  Ctrl-C. Record final `lab health`, then restore the spare devices to
  their prior state. To end a dedicated manual session that began idle,
  use `ot thread stop` and `ot ifconfig down` on the spares. Verify
  forwarding is off. Keep all dataset material private.
- Report firmware hashes, elapsed times, granted leases, live counts,
  browser events, packet evidence, counter deltas and cleanup outcome.
  This test covers publication from Thread to Ethernet. Reverse lookup,
  link-loss recovery, name conflicts and application traffic need separate
  tests.
