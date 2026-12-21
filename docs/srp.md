# Thread-local service registration

This experiment adds the upstream Service Registration Protocol (SRP)
server to the manual lab. It accepts registrations on Thread. A successful
registration says nothing about visibility on Ethernet or reachability
of the registered port. The existing ICMPv6 transit policy stays in force.

## Build and test locally

With the pinned ESP-IDF environment active in Bash, run

```bash
tools/test.sh
tools/build.sh --srp s3
```

Use `c3` or `waveshare` for the other profiles. Output goes to
`build-srp-<profile>` with the factory partition layout. The standard
and OTA builds exclude the server. The verifier checks the application
symbols, rejects the vendor BR archive and rejects the upstream SRP
advertising proxy in firmware.

The pinned ESP port normally enables SRP server support inside its vendor
BR configuration. The experiment instead defines
`OPENTHREAD_CONFIG_SRP_SERVER_ENABLE=1` for the source-built OpenThread
component and its consumers. The pinned FTD profile already supplies the
Network Data service publisher. Its default SRP client configuration
enables ECDSA, which the server requires. The SRP server opens
its socket on the internal Thread interface. The upstream routing manager
is compiled directly, so its SRP auto-enable mode must remain off.

The host suite exercises the lab controls against a fake server, then
runs `tools/test-srp.sh` against the pinned OpenThread simulation. The
latter builds the upstream SRP server, advertising proxy, DNS-SD discovery
proxy and mDNS tests in `build-ot-srp`. Discovery cases cover timeouts,
shared resolvers, invalid addresses and state changes. It checks specific test completions as well as exit codes
because disabled test binaries can exit successfully. The proxies
use simulated DNS-SD callbacks. No Ethernet multicast traffic is needed.

## Bench procedure still to run

Use a dedicated isolated lab and a spare Thread client with no existing
registrations. Start with the [manual setup](../README.md#physical-ping-test)
and a successful `lab publish` on the leader. Reverse echo is unnecessary.

1. Run `lab srp status`. Expect `state=disabled owned=0` on a fresh boot.
   Run `lab srp on`, then inspect status again. The server can be
   `stopped` while waiting for Network Data publication. Wait for
   `state=running owned=1` and a nonzero port. Check the DNS/SRP service
   entry in Thread Network Data. Record baseline host and service counts.
2. On the spare peer with SRP client support, use the following commands
   (omit `ot` on a bare OpenThread CLI).

   ```text
   ot srp client autostart enable
   ot srp client host name lab-node
   ot srp client host address auto
   ot srp client service add bench _demo._udp 12345
   ot srp client service
   ```

3. Check that the peer reports registration and that `lab srp status`
   gains one host and service. Remove the test service on that peer with
   `ot srp client service remove bench _demo._udp`. Check the service
   count returns to baseline. Remove the test host with
   `ot srp client host remove 1` and restore the previous client autostart
   setting. Check the live host count. The lab summary excludes deleted
   records retained for a key lease and prints no names, addresses or TXT.
4. Run `lab srp off` and check the service entry disappears after Network
   Data converges. Repeat with a loss of leader role. Withdrawal of the
   manual publication stops a lab-owned server. Cable loss by itself
   does not withdraw this Thread-local service.

Use only one controller. The upstream `ot srp server` CLI is available
in this experimental image and can change the server independently.
Direct CLI commands can bypass the lab leader and publication checks.
The lab refuses an already enabled external server or automatic control.
It cannot detect a stop and restart in the same mode between checks.
The lab start request is never saved. OpenThread can save the selected
SRP port in its settings after the first successful registration.
Use `lab health` to track heap headroom. Deleted registrations can
consume memory until key leases expire even when live counts reach zero.

## Remaining integration

An Ethernet advertising proxy still needs an mDNS platform binding,
interface selection, duplicate-name handling, and cleanup on link or
dataset changes. Verify announcements, updates and expiry with an
independent Ethernet browser before claiming LAN discovery. Reverse
DNS-SD discovery and application forwarding remain separate work.
