# Thread-local registration and DNS-SD queries

This experiment adds the upstream Service Registration Protocol (SRP)
server to the lab. It accepts registrations on Thread. A successful
registration says nothing about visibility on Ethernet or reachability
of the registered port. Application transit stays off by default.

The `--srp` build also enables OpenThread's DNS-SD server on the internal
Thread interface (UDP 53). OpenThread attempts to start this responder
when its IPv6 interface comes up, even before registration is enabled.
`lab srp off` stops lab-owned registrations only. The responder follows
the interface lifetime. It can resolve local SRP entries. It has no LAN
proxy or upstream resolver. Standard and OTA builds omit both servers.

## Diagnose a failed advertising proxy simulation

The host runner preserves a failing proxy log under
`build-ot-srp/srp_adv_proxy.failed.*` and prints a timing summary.
When `LAB_SRP_BUILD` is set, look in that directory instead.
To compare one saved run with another, supply each log as a separate
argument to `python3 tools/srp-trace.py --json`. Use `--openthread` with
the source directory used for that simulation to read the client timers
and test waits. Without a local SDK cache, the tool uses embedded defaults.

For a single named first-advertisement assertion with a one-second
deadline, a measured initial delay over that deadline and no logged
registration, the host runner also replays the delay in the standalone
startup simulator. To repeat from a saved trace, run
`python3 tools/srp-trace.py --replay-initial build-ot-srp/openbr-startup-boundary "$trace"`.
The analyzer still exits with failure for the original assertion.
It skips ambiguous draws, unattributed helper failures and retry cases.

On 24 December the first qualification attempt for `a4313ea` stopped
in `TestSrpAdvProxyPendingNameConflicts`. The client drew 1,110 ms
from a 10–1,172 ms window. In a controlled replay the proxy still had
no advertisement at 1,000 ms. The first appeared at 1,110 ms. Both
name conflicts were rejected, registration completed and removal
succeeded. The standalone upstream suite later passed with fresh
draws. The failed process ended at the assertion, so its subsequent
behavior is unknown.

During the standby grant tests, the same assertion failed with a
1,030 ms draw from 10–1,392 ms. The measured delay reproduced the
30 ms overrun in the standalone simulator. A reduced trace in
`tools/test-srp.sh` now exercises the analyzer with that simulator.
It requires both conflict rejections, registration and removal in
the replay, and exit status 1 for the failed original assertion.

In 100 additional independent invocations of the unmodified
`ot-test-srp_adv_proxy` binary, 93 finished successfully. The other
seven stopped with the following last active scenarios and logged
initial delays. Each invocation stops at its first failed assertion,
so later scenarios have fewer observations.

| Last active scenario | Check after (ms) | Initial draws on failed runs (ms) |
| --- | ---: | --- |
| PendingNameConflicts | 1,000 | 1,048, 1,049, 1,072, 1,222 |
| DelayedCallback | 1,000 | 1,068, 1,260 |
| ReplacedEntries | 1,200 | 1,315 |

All four named pending-conflict delays passed separate controlled
replays. The other three traces ended at a shared key-count helper
and were excluded from automatic replay. No upstream wait changed.

The report compares the first logged DNS-SD key registration with the
test deadline. For `ReplacedEntries` it also reports time left after the
first response timeout. The retry can reuse existing DNS-SD requests.
A missing second key registration alone cannot establish a failed retry.
Only a logged random delay counts as a jitter measurement. A requested
maximum is a limit. The tool exits nonzero for failed or incomplete runs
and requires all three monitored scenarios to finish for a pass.

The analyzer reports `first_jitter_ms` only for a single in-range
SRP client draw at registration time immediately before the matching
`AdvanceTime` wait. For `PendingNameConflicts`, the wait itself marks
registration. `first_jitter_margin_ms` subtracts the draw from the wait.
A negative result produces `initial_jitter_exceeds_wait`. This compares
a scheduled delay with a deadline. Only a logged key registration supplies
the observed `first_margin_ms`. Missing or ambiguous draws leave the
timer comparison unset. No timing finding changes the test exit status.

For `ReplacedEntries` the report also gives `retry_jitter_ms` and
`retry_jitter_margin_ms` when the first registration met its deadline,
the response timeout matches the pinned minimum and a single in-range
draw follows the timeout transition in the matching second wait. The
margin compares the scheduled retry with the check. It cannot establish
delivery of that retry. Missing or ambiguous evidence leaves it unset.

During clean qualification of `3a9048f` on 23 December, the first
`DelayedCallback` check failed after a 1,306 ms draw against a 1,000 ms
wait. In 100 further invocations of that same upstream test executable,
92 passed. Five failed at `DelayedCallback` and two at
`PendingNameConflicts` with late initial draws. One failed at
`ReplacedEntries`. Its first key arrived at 23.055 s, the timeout at
24.855 s and the retry draw was 395 ms. The scheduled retry fell 50 ms
after the 25.200 s check. All eight failures were retained as failures.
The 100 invocations are a diagnostic sample, separate from qualification.

The host simulation now enables INFO logging and line-buffers the
upstream suites. A recorded `PendingNameConflicts` failure had 1,288 ms
left in the server-start jitter window when registration began. The
client selected 1,269 ms against the test's 1,000 ms wait. This explains
that missed check. A separate December 21 `DelayedCallback` failure
logged 1,157 ms of jitter from a remaining 1,215 ms window. Registration
started at 22 s, so the scheduled transmission fell 157 ms after the
23 s key-count check. Both are simulated timings. Older traces without
the draw remain inconclusive.

On December 23 the full host run stopped at the `DelayedCallback`
key-count check on line 414. At 22 s the client selected 1,091 ms
from a remaining window of 10 to 1,151 ms. No registration was
observed before the 23 s check. An independent run selected 80 ms
and logged both key registrations at 22.080 s. The independent SRP
suite and the remaining multicast checks passed. The original run
remains a failure. Neither the upstream deadline nor the client
timers changed.

On December 22 the full host suite recorded another
`TestSrpAdvProxyPendingNameConflicts` failure at the advertisement
count assertion on line 2989 of the pinned unit test. The client drew
1,140 ms from a 10–1,418 ms interval at 22 s. Its scheduled send at
23.140 s was 140 ms beyond the 23 s check. The trace ended before a
registration was observed. This establishes a timing conflict in the
simulation and supplies no physical discovery result.

Two full-suite runs during multicast qualification on December 22
reproduced the timing conflict. At 22 s the pending-name test drew
1,162 ms from a 10–1,417 ms window. The delayed-callback test drew
1,395 ms from a 10–1,470 ms window on the second run. Both scheduled
sends fell after the 23 s checks. The standalone SRP suite subsequently
passed with the original assertions. That run used fresh random draws
and cannot establish eventual success for the two interrupted cases.
A December 22 Matter regression run also reached the `DelayedCallback`
key-count assertion with a logged 1,203 ms draw against the 1,000 ms wait.
The trace contains no first key registration. The 203 ms overrun is the
difference between the scheduled delay and the wait.
The SDK sources, assertions and simulated waits are unchanged.

### Follow a registration beyond the first second

The separate [startup simulation](../tests/srp_startup.cpp) uses the
pinned advertising proxy harness with a fake DNS-SD platform. It checks
the first second and continues on the same simulated client if the
first request has yet to arrive. It records the first service registration
request time and compares that with the client's logged send delay.
This is the time to a pending platform request. It excludes the
platform acknowledgment and any Ethernet transmission.

With the first update pending, another client claims the same host and
then the same service on another host. Both requests must be rejected.
The update must stay uncommitted until the host acknowledgment
arrives, even after the service and both key callbacks have succeeded.
The test then checks successful registration, complete removal including
key leases, and an empty heap after shutdown.

`tools/test-srp.sh` runs twelve trials each for baseline, early, retry
and settled registration. Logs are in
`build-ot-srp/startup-runs` unless `LAB_SRP_BUILD` overrides the build
directory. The original upstream tests run separately with their
original deadlines. Failure in either suite fails the command.

On December 22 the following independent trials used the OpenThread simulation
clock and the client's own random delays.

| Simulated service addition time | Trials | First request after 1 s | Range | Median |
| --- | ---: | ---: | ---: | ---: |
| 22 s, matching the pending-name test | 200 | 3 | 16–1,229 ms | 315 ms |
| 18 s, earlier in the startup window | 100 | 68 | 37–5,168 ms | 1,731.5 ms |

All 300 request delays matched the initial jitter draw. The three late
baseline requests took 1,087, 1,185 and 1,229 ms. These are new trials.
The earlier failed traces still end at the first check and supply no
observation of eventual success in those particular executions.

The `--retry` case starts at 22 s and uses the 1,200 ms and 3,200 ms
checkpoints from `ReplacedEntries`. The fake platform withholds all
callbacks through the first client timeout. The proxy must receive the
retry and reuse its pending work. The test measures the proxy counter
every 10 ms and checks the observation against the first request time
plus the 1,800 ms response timeout and the second logged jitter draw.
Both updates must complete with one host, one service and two KEY
registration requests in total.

In 200 retry trials one first request missed the 1,200 ms checkpoint.
Four other trials met that deadline but the retry fell after 3,200 ms.
The second update was observed 1,880–3,380 ms after adding the service.
All 200 matched the scheduled retry to within the sampling interval.
Both pending names remained protected and the original service was
committed and removed in every trial.

Full removal produced two host KEY unregister calls and one service
KEY unregister call in the fake platform. The pinned advertising proxy
unregisters the replaced host key and also processes the zero-lease
host update. In 30 separate native mDNS simulations, the final control
host and service each had three matching TTL-zero announcements at
distinct times, with no additional host-only KEY message. These
measurements compare record names, types, TTLs and timing.

### Replay the exact send boundaries

`tools/test-srp.sh` also runs thirteen fresh `openbr-startup-boundary` processes.
Only this host target uses `-fno-access-control` to move the client's
already armed send timer after its normal jitter draw. The response
timeout still runs for 1,800 ms. Read the `controlled send=` lines in
`startup-runs/controlled-*.log` for the injected schedule. The native
jitter log in these files describes the original draw.

The simulation checked the proxy one millisecond before each send and
at the send itself. At each deadline, the send exactly on the deadline
was visible and the send one millisecond later was still pending.

| Check from service add | Controlled send times (ms) |
| --- | --- |
| First advertisement at 1,000 ms | 999, 1,000, 1,001, 1,091, 1,197, 1,317 |
| First advertisement at 1,200 ms, earlier startup | 1,199, 1,200, 1,201 |
| Retry at 3,200 ms after a first send at 1,000 ms | 3,199, 3,200, 3,201 |
| Retry at 3,200 ms after a first send at 1,167 ms | 3,266 |

The 1,091 ms case reproduced the 91 ms miss. On 24 December the upstream
delayed callback test logged a 1,317 ms draw and failed the same check.
Replaying that delay left the proxy idle at 1,000 ms and produced its
first advertisement 317 ms later. Another run that day logged 1,197 ms.
The controlled replay reproduced the 197 ms miss. The separate upstream
rerun passed without changing its deadlines. All thirteen simulated clients
rejected both competing names, completed registration after the last
callback and removed the service and keys. These runs establish recovery
under controlled timing. The original failed trace ends at the assertion.
The upstream suite keeps its original waits and can still fail independently.

On 25 December the development host suite failed the upstream
`TestSrpAdvProxyReplacedEntries` count check. Its first send took
1,167 ms. After the 1,800 ms response timeout only 233 ms remained.
The next jitter draw was 299 ms. The standalone `3266` case replayed
both delays. It observed one advertisement at the 3,200 ms check
and two at 3,266 ms. Both competing names were rejected and the
service completed registration and removal. An independent rerun of
the unchanged SRP suite and the remaining multicast tests passed.
The trace of the original failure does not show what happened later.

### Check registration after the startup jitter expires

The `--settled` case checks that the client is running at 22 s, then
waits ten simulated seconds before adding the service. This lets the
server-start jitter window expire. The client still chooses both send
delays at random. The runner checks that both logged ranges are
10–500 ms and compares the measured times with the selected delays.

At 9 ms after adding the service, the proxy must have no requests.
At 500, 1,000 and 1,200 ms it must have one pending host, one service
and two KEY requests. With callbacks withheld, the first send delay,
1,800 ms response timeout and second send delay total at most 2,800 ms.
At 3,200 ms the proxy must still have exactly two updates sharing the
same requests. The conflict, acknowledgment and removal checks follow.

In the first twelve settled trials the first request arrived after
54–470 ms and the retry was observed after 2,350–2,660 ms, measured
from service addition. In the same run one baseline request arrived
after 1,005 ms and one ordinary retry exceeded 3,200 ms. The settled
case isolates the normal jitter range. The original startup scenarios
and upstream assertions still run with their existing deadlines.

## Build and test locally

With the pinned ESP-IDF environment active in Bash, run

```bash
tools/test.sh
tools/build.sh --srp s3
```

Use `c3` or `waveshare` for the other profiles. Output goes to
`build-srp-<profile>` with the factory partition layout. The standard
and OTA builds exclude the server. The verifier checks the application
symbols and rejects the vendor BR archive. The Thread-only `--srp`
profile excludes the advertising proxy. The separate `--mdns` profile
links it along with native mDNS and the DNS-SD discovery proxy.

The pinned ESP port normally enables SRP server support inside its vendor
BR configuration. The experiment instead defines
`OPENTHREAD_CONFIG_SRP_SERVER_ENABLE=1` and
`OPENTHREAD_CONFIG_DNSSD_SERVER_ENABLE=1` for the source-built OpenThread
component and its consumers. The pinned FTD profile already supplies the
Network Data service publisher. Its default SRP client configuration
enables ECDSA, which the server requires. The SRP server opens
its socket on the internal Thread interface. The upstream routing manager
is compiled directly, so its SRP auto-enable mode must remain off.

The lab records the OpenThread instance that enabled the server.
Calls on a different instance cannot inherit the running session or
stop its publisher. This is still a single-server adapter.

The host suite exercises the lab controls against a fake server, then
runs `tools/test-srp.sh` against the pinned OpenThread simulation. The
latter builds the upstream SRP server, advertising proxy, DNS-SD discovery
proxy, DNS client and mDNS tests in `build-ot-srp`. Discovery cases cover timeouts,
shared resolvers, invalid addresses and state changes. It checks specific test completions as well as exit codes
because disabled test binaries can exit successfully. The proxies
use simulated DNS-SD callbacks. No Ethernet multicast traffic is needed.

### Simulated publishing lifecycle

Run `tools/test-srp.sh` in the pinned environment. The local
[lifecycle test](../tests/srp_lifecycle.cpp) reuses the upstream simulated
radio and clock with the actual OpenThread SRP client, server and advertising
proxy. It observes calls to the simulated DNS-SD platform. The build adds
a separate executable without patching the SDK. Inspect
`build-ot-srp/lifecycle.log` or repeat `build-ot-srp/openbr-lifecycle`.

1. Publish `office._srv1._udp` on port 777. Remove the instance and wait
   for its withdrawal before adding `studio._srv1._udp` on port 778.
2. Restart the DNS-SD platform twice with the service acknowledgments
   delayed. Expect one new registration of `studio` per restart. Deliver
   the first request's conflict after the second registration starts,
   then acknowledge the current request. The old name's KEY lease
   survives removal, so the proxy can register the `office` key again
   without publishing that service.
3. Advance past the requested 180-second lease with the client active.
   A successful renewal must produce no duplicate service registration.
4. Clear the client without sending a delete. Read the server's remaining
   lease. Check that the service is still published 1 ms before expiry
   and withdrawn exactly once by 1 ms after expiry. Restart the platform
   again and verify neither instance returns.

The expected totals are four service registrations and two withdrawals.
Platform shutdown discards its records directly. This exercise does not
send Ethernet packets or measure browser cache expiry.

Run `build-ot-srp/openbr-lifecycle --expire-keys` to repeat the scenario
with a 900-second KEY lease. The old name expires first, followed by the
replacement and host keys while the server stays up. This override only
affects the simulation. The normal run uses the SDK limit of 189 hours
and checks key removal at shutdown.

`build-ot-srp/openbr-reverse-discovery` exercises the opposite direction.
A simulated Thread client browses a fake LAN through the DNS-SD proxy.
The test checks for no LAN requests before link activation and rejects
withdrawn records, late replies and answers on an old interface index.
After an interface change and a DNS-SD restart, the same instance name
returns with a new host, port, TXT value and IPv6 address. While each
resolver is active, the test injects an answer from the old interface.
Only the replacement records reach the client, with independent SRV, TXT
and AAAA lifetimes of 9, 7 and 5 seconds. A second outage interrupts
an AAAA lookup. On the same interface, the old host's late answer
cannot complete a query for the replacement host. The new answer has
port 9631, address `fd00::3` and a four-second address TTL. This test
distinguishes host names. The platform callback alone cannot distinguish
two identical requests on the same interface. After the proxy TTL cap has
elapsed, a fresh browse gets a goodbye and then silence. The active
proxy returns a successful empty browse after six simulated seconds.
A disabled proxy returns `NotFound` without starting a LAN browse.

The fake platform supplies these callbacks directly. This checks how
the proxy answers a new query. Native mDNS cache expiry and packet
delivery across a real Ethernet reconnect still need a bench run.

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
   gains one host and service. From a Thread DNS client, explicitly query
   the router's Thread address on port 53 for the PTR records of
   `_demo._udp.default.service.arpa.`. Resolve the instance SRV and TXT
   and the target AAAA. Compare `dnssd_srp` and `dnssd_success` before and
   after the queries. Check the result matches the peer and port 12345.
   Remove the test service on that peer with
   `ot srp client service remove bench _demo._udp`. Check the service
   count returns to baseline and repeat the uncached browse to verify removal. Remove the test host with
   `ot srp client host remove 1` and restore the previous client autostart
   setting. Check the live host count. The lab summary excludes deleted
   records retained for a key lease and prints no names, addresses or TXT.
4. Run `lab srp off` and check the service entry disappears after Network
   Data converges. Repeat with a loss of leader role. Withdrawal of the
   manual publication stops a lab-owned server. Cable loss by itself
   does not withdraw this Thread-local service.

### External SRP control and ownership

Use only one controller. The upstream `ot srp server` CLI is available
in this experimental image and can change the server independently.
Direct CLI commands can bypass the lab leader and publication checks.
The lab refuses an already enabled external server or automatic control.
In the SRP profiles, the firmware linker redirects public calls to
`otSrpServerSetEnabled` and `otSrpServerSetAutoEnableMode` through
`main/srp.c`. The upstream CLI uses these APIs. An external disable
or switch to automatic control immediately closes the lab mDNS session
and releases ownership under the OpenThread lock. Turning automatic
control back off does not reclaim the server. Repeating a manual enable
on an owned server or keeping automatic control off preserves ownership.
Lab start and stop call the original functions directly.

Check a candidate with `python3 tools/verify.py BUILD --require-srp-interpose`.
Older builds without both wrappers can miss a disable and re-enable between
polls, especially before the first port observation or when the same port
comes back. The pinned unicast server cycles through 20 ports. While
waiting for Network Data publication it reports zero, even after selecting
the next port.

Internal C++ transitions can bypass the public setters. The lab still
checks server state, management mode and the first observed running port.
A Network Data pause can report port zero without changing ownership.
A different running port revokes ownership. An internal socket bind retry
can also select a new port, so check for an existing server before retrying.
An internal restart that evades every observation and returns to the same
mode and port cannot be distinguished by polling alone.

Run `tools/test-native-discovery.sh` in the pinned SDK environment to
exercise the ownership transitions against native OpenThread. On macOS,
the harness calls the wrappers explicitly. The Ethernet boundary is in
memory. A comparison using the pre-change `main/srp.c` from `09a14bb`
and direct public API calls reproduced all three unintended shutdowns.
In each case the old lab stop disabled the externally controlled server.

| Control sequence between worker polls | New behavior after lab stop |
| --- | --- |
| Disable and re-enable once, stop before publication | Replacement reaches running state |
| Disable and re-enable 20 times, allow publication | Replacement stays running on the original port |
| Enable automatic control and turn it off again | Server remains enabled outside lab control |
| Unpublish and republish Network Data without changing control | Lab retains ownership and stops its own server |

The lab start request is never saved. OpenThread can save the selected
SRP port in its settings after the first successful registration.
Use `lab health` to track heap headroom. Deleted registrations can
consume memory until key leases expire even when live counts reach zero.

## Experimental Ethernet mDNS socket binding

`main/srp_mdns.c` is the first step toward announcing Thread registrations
on Ethernet. It implements OpenThread's `otPlatMdns*` socket platform, so
the upstream native mDNS module and SRP advertising proxy can do the
probing, announcing, conflict handling and expiry. No vendor mDNS library
is used. Use `tools/build.sh --mdns s3` to build the separate factory
profile in `build-mdns-s3`. Substitute `c3`, `waveshare` or `mp10` for
other UART hosts. Use `tools/build-p4-usb.sh --mdns` for the separate
P4 USB build in `build-p4-mdns`. The four bench profiles linked the native
mDNS core, socket platform and both proxies with the pinned SDK. The verifier requires those
symbols in this profile and rejects them in the ordinary `--srp`, OTA
and default builds. Linking the platform alone does not open UDP 5353.

The binding stays closed by default.

- It refuses to compile unless
  `OPENTHREAD_CONFIG_MULTICAST_DNS_AUTO_ENABLE_ON_INFRA_IF=0`, native mDNS
  and its public API are set, and platform DNS-SD is off.
- The socket opens only from `lab_srp_mdns_start`. That needs a bound
  backend on one interface index and a lab-owned SRP server. An enable from
  the upstream CLI or any other controller gets no socket, and the lab
  will not adopt it. OpenThread still reports such a session as enabled.
  Nothing is sent or accepted for it.
- `lab_srp_stop` stops lab mDNS first. A disable from the owning
  OpenThread instance revokes the grant. Other instances cannot reopen
  or close that socket.
- Switching to automatic mDNS control on the same running interface can
  leave the native core enabled without a platform socket callback.
  The firmware intercepts `otMdnsSetAutoEnableMode(true)` and revokes the
  lab socket immediately. Clearing automatic mode before the next poll,
  including with a manual enable, cannot restore that grant. Lab shutdown
  leaves the external core enabled. Its owner must disable it before a
  fresh lab start. An automatic-mode disable alone on an already manual
  lab session leaves the socket in place.
- The UART and P4 build scripts check the control wrappers automatically
  for new mDNS builds. To check a retained candidate use
  `python3 tools/verify.py BUILD --require-mdns-interpose`. This checks
  the mDNS and SRP wrappers and public functions in the ELF. The native
  host tests call the wrappers explicitly and check both ways of clearing
  automatic mode. They also check that a new lab opt-in succeeds after
  the other controller releases the core.
- IPv6 only. Multicast goes to `ff02::fb`. Unicast replies go only to
  link-local peers. Received datagrams need a link-local source and a
  nonzero source port. Messages are limited to 12..1452 bytes in both
  directions, so nothing is fragmented.
- The interface address list replaces the previous one and is capped at
  8 distinct unicast IPv6 addresses. IPv4 and IPv4-mapped entries are skipped.
- `lab srp status` gains one `mdns` line with state and drop counters. It
  prints no names or addresses.

The UDP socket is not part of this file. A backend supplies `open`,
`close` and `send` (see `struct lab_mdns_backend` in `main/srp_mdns.h`)
and hands received datagrams and address lists to `lab_srp_mdns_rx` and
`lab_srp_mdns_addresses` under the OT lock.

`tools/test-srp.sh` builds the binding with the real SRP adapter against
fake OpenThread mDNS, message and socket layers under ASan and UBSan. It
covers the closed default, refusal paths, bounds, source and destination
policy, message ownership, address replacement and stop ordering. Set
`LAB_SRP_BUILD` to use a build directory other than `build-ot-srp`.

Global or ULA mDNS sources are dropped, which is stricter than RFC 6762.
Known-answer lists above 1452 bytes are dropped. The binding checks
SRP ownership on each send and receive. If automatic mDNS control
takes over the interface, the binding closes its own socket and leaves
the other controller's mDNS core enabled.

If a transmit callback or status check detects lost SRP ownership, the
binding immediately blocks traffic and requests socket closure. The next
worker poll finishes disabling the lab-owned core outside the callback,
even if SRP has already restarted. An explicit `lab srp mdns on` is
required to resume. Host tests simulate this race and failed socket
cleanup. Physical advertisement withdrawal still needs a LAN browser.

## lwIP mDNS backend

`main/mdns_lwip.c` is the native IPv6 socket for the binding above. It
uses one lwIP UDP PCB and no vendor mDNS library. Only the mDNS build
profile compiles it.

- `lab_mdns_lwip_bind(lan, index)` selects the Ethernet netif and its lwIP
  index and registers the backend with `lab_srp_mdns_bind`. It opens
  nothing. A null netif or index 0 disarms. Automatic discovery uses
  `lab_mdns_lwip_bind_auto` to include the sampled Ethernet link-local
  address. Each queued open retains its own expected address.
- The socket is created only after `lab_srp_mdns_start`: port 5353, any
  IPv6 address, bound to the Ethernet netif, hop limit 255 for multicast
  and unicast, multicast loopback on and an MLD join of `ff02::fb`. It
  does not set `SO_REUSEADDR`, so the open fails if another PCB holds 5353.
- The open also fails when the netif is down, has no link, has no valid
  link-local address, changed its index, or the link epoch moved since the
  request. After joining the multicast group and draining loopback,
  setup rechecks membership, both epochs, the registered interface and
  the original slot-zero link-local address before accepting input.
- Outgoing multicast and unicast use that same validated slot-zero
  address. The wildcard receive binding stays in place. In the lwIP
  host test, deprecating the still-valid address and preferring another
  link-local address changed the source of a queued reply when lwIP
  selected it automatically. Explicit source selection kept the original
  address on multicast loopback and unicast output, including two replies
  sent after neighbor resolution. Replacing or invalidating slot zero
  still stops the session. This check used simulated Ethernet.
- In `mdns_lwip` status, `bound` identifies the selected interface and
  `open` identifies an active request. After a link or discovery epoch
  change, `open=1 socket=0 released=0` means the old socket can no longer
  pass traffic and cleanup is pending. A stop also clears `socket`
  immediately, even if the TCP/IP mailbox cannot accept the close callback. Wait for
  `released=1` to confirm this backend has no outstanding socket setup or
  teardown and has relinquished UDP 5353. Another owner can still hold the
  port. Split and follow trial replays require the new field. Earlier
  transcripts cannot establish release.
- Repeating a start while socket setup is pending preserves the original
  deadline. A known socket failure, expired request or changed link or
  discovery epoch makes a repeated start fail even before worker cleanup.
  Wait for release before starting a fresh session.
- Each TCP/IP socket callback carries the session requested when it
  entered the mailbox. A stale callback can close the old socket. Only
  a matching callback can open a socket. This preserves FIFO ordering
  when an Ethernet input is waiting between a close and a new open.
  The frame has no session tag until it reaches UDP. Opening the new
  socket from the earlier close callback could incorrectly deliver that
  frame to the new session. Up to two socket callbacks can be outstanding.
  If neither slot is available or the mailbox is full, the poll retries
  the current request within its original deadline.
- The binding rechecks the backend after copying received bytes into an
  OpenThread message. A link or route change detected then drops and
  frees the message. The pinned lwIP host tests inject unicast and
  multicast input across same-link restarts, link and route changes,
  mailbox saturation and repeated starts. They also inject a disconnect
  during message copy. These checks use a hand-driven mailbox and
  establish no timing bound for the physical Ethernet driver.
- Socket setup must finish within three seconds of the initial request.
  Repeating the start command leaves that deadline in place. The TCP/IP
  callback rejects late requests and closes sockets that finish setup at
  or after the deadline. A socket opened in time survives a delayed poll.
  If the mailbox stays full, the worker stops mDNS on its next poll after
  expiry. A blocked worker can delay cleanup. This increments `stops`,
  while `open_failed` counts actual setup errors. Automatic `require`
  and `follow` modes also withdraw lab-owned SRP. Optional SRP can stay
  active. Restart discovery explicitly after the queue recovers.
- `lab_mdns_lwip_poll(ot)` runs every 100 ms under the OT lock. It hands
  received datagrams and the address list to the binding, retries socket
  work that did not fit the TCP/IP mailbox and stops lab mDNS when
  `lab_link_epoch()` changed, the open failed or `lab_srp_owned` is false.
  Each socket publishes its initial address list during setup. The worker
  delivers that list before the first received datagram even when a full
  mailbox delays subsequent inspections. A link or discovery epoch change
  during address withdrawal or addition cancels the remaining additions.
  In manual mode the infrastructure worker also requires a ready gateway
  address in the same publication session. If readiness lapses, it stops
  Ethernet mDNS. Thread-local SRP can continue while its own conditions hold.
  In automatic mode a separate discovery epoch also invalidates requests,
  socket traffic and address snapshots when either prefix changes, even
  when the Ethernet link stays up.
  The backend also checks carrier, bound netif index and link-local
  address validity and identity on input, output and periodic address
  inspection. The automatic worker checks the socket during Ethernet
  inspection and again when applying routes. Manual mode checks it
  before updating the gateway address. These checks run on the TCP/IP
  thread without posting another callback. If the backend observes
  an outage, a new netif index or a direct
  switch between two preferred link-local addresses without a driver
  notification, it blocks queued traffic until the worker withdraws the
  addresses and stops mDNS. Restart requires an explicit command. An
  outage between observations can still go undetected.

  In a pinned lwIP host test, one multicast and one unicast datagram
  waited while the link-local address changed and returned before
  the next OpenThread poll. Both reached OpenThread before the fix.
  With a routing sample during the change, both now count as stale.
  The same check drops both packets when the interface loses its
  mDNS membership and a different user rejoins before the poll.
  Teardown preserves that user's membership. In each case a fresh
  multicast reaches OpenThread after explicit restart.
- Received datagrams must arrive on the bound netif for `ff02::fb` or a
  unicast address, with IPv6 hop limit 255, 12..1452 bytes and a nonzero
  source port. Datagrams with any other hop limit are dropped and counted
  in `rx_dropped` on the lwIP input path before queuing. This opt-in lab
  policy also drops queries from on-link peers and legacy unicast clients
  that send a lower hop limit. Looped copies of this backend's own transmissions
  carry hop limit 255 and pass the check. The binding then applies its
  link-local source rule.
- lwIP checks the link-local source scope before allocating a receive
  event. The binding checks it again under the OpenThread lock. An
  out-of-scope datagram now increments the lwIP backend's `rx_dropped`
  counter. The host test injects 16 such datagrams before one poll,
  then verifies that all 16 slots are available to link-local peers.
- Every queued frame and address snapshot carries the socket session and
  link epoch. Frames and snapshots queued before a close or link loss
  are discarded on both sides instead of being sent or delivered.
  Before requesting a replacement socket, the OpenThread consumer
  drains up to 16 old receive events. This leaves room for a fresh
  reply even when the previous queue was full. An old enqueue racing
  with the drain still faces the session check at delivery. The host
  test also queues publications on either side of the restart and
  checks that only the new datagram leaves the simulated interface.
- A full TCP/IP mailbox can also strand a multicast loopback copy in
  lwIP before it reaches the receive queue. On socket replacement,
  the TCP/IP thread polls the interface queue before enabling the new
  mDNS receive callback. Host tests delay an old AAAA announcement
  through renumbering and cable return, check that it cannot reach the
  new session and verify that unrelated UDP traffic is still delivered.
- Ethernet unicast replies stay in the same eight transmit slots while
  the browser's link-layer address is unknown. The mDNS build compiles
  the pinned lwIP ND6 source through [a small adapter](../main/mdns_nd6.c)
  to start neighbor solicitation without handing the datagram to ND6.
  Otherwise a late advertisement can release a reply after socket close.
  The TCP/IP thread retries resolution on request from the 100 ms poll,
  rechecks the session and epoch, and drops replies aged 2000 ms or more.
  If a neighbor advertisement arrives before the retry, newer replies
  to that IPv6 address wait behind the pending ones. Each keeps its own
  deadline. The host test reproduced an older answer arriving last on
  simulated Ethernet before this change. It now checks delivery order
  and that a fresh answer survives when only the older one expires.
  Closing the socket frees pending replies. Host tests inject a late
  advertisement, fill the transmit slots and TCP/IP mailbox, and check
  delivery at 1999 ms and expiry at 2000 ms across a timer wrap.
  With a previously resolved neighbor, the host test brings the interface
  administratively down and back up, then injects an old advertisement
  before the next lookup. After explicit restart the first reply waits
  for a new solicitation and goes to the replacement MAC. This test
  depends on administrative down clearing the lwIP neighbor cache.
- While the slot-zero link-local address stays the same, other address
  changes refresh the records in place. The list selects up to 8 distinct
  valid reportable IPv6 addresses from the netif. Link-local addresses come first. Within each
  scope, preferred addresses precede deprecated ones, with ties broken
  by address bytes. This keeps slot order from deciding which addresses
  survive the cap during renumbering. The selected set is
  canonicalized and deduplicated against the last delivered set so slot
  reordering, duplicate or non-reportable lwIP slots, overflow churn and
  preferred-to-deprecated flips within the same reported set do not
  trigger duplicate refreshes. It is reported after each open and when
  the effective set changes, checked once per second. If the TCP/IP
  mailbox is full when inspection is due, the next 100 ms poll retries
  immediately.

Locking: the OT side never waits for lwIP. Socket changes, transmissions
and address inspection are posted with `tcpip_try_callback`. The TCP/IP
thread never takes the OT lock. Received datagrams cross through a
16-entry single-producer ring that the poll drains. Address snapshots
cross separately through a three-slot buffer that keeps the newest snapshot with
no heap allocation, so a full datagram ring cannot block or stall an
address refresh and the poll applies the latest snapshot before draining
datagrams. At most 8 transmissions wait for the TCP/IP thread. Anything
beyond these bounds is dropped and counted.

OpenThread advances its name conflict timer even when a send fails.
The backend rechecks probe and Ethernet unicast deadlines immediately
before UDP dispatch, including time spent on neighbor resolution and
packet assembly.
A multicast query with proposed records in the authority section needs
a ready socket immediately, even within the three-second setup window.
A rejected probe, including an oversized one with a readable header,
stops publication. The TCP/IP thread also rejects a probe queued for
250 ms or longer (one probe interval) and stops the session on a failed
probe send. Queued announcements cannot follow that failure. Restart
explicitly to repeat probing. A successful local send cannot establish
delivery or rule out a conflict on the LAN.

The file refuses to compile without lwIP IPv6, UDP, MLD,
`LWIP_MULTICAST_TX_OPTIONS` and netif loopback
(`CONFIG_LWIP_NETIF_LOOPBACK=y`, set in `build-s3`). The pinned lwIP
delivers the looped multicast copy only through that loopback queue.

`tests/mdns_lwip.sh` builds the backend and the real binding with the
pinned lwIP core under ASan and UBSan, against fake OpenThread mDNS and a
hand-driven TCP/IP mailbox. It exercises multicast and unicast hop limit
255 acceptance, drops at every hop limit from 0 through 254, loopback
delivery, deferred session cleanup, preferred-over-deprecated IPv6
renumbering at the eight-address cap, duplicate-refresh suppression across
slot churn, full-ring and full-mailbox address refresh retry, stale
snapshot discard across link recovery and netif index renumbering.
Same-link restart tests run the OpenThread poll both before and after
socket replacement. When old and new datagrams share the receive queue,
only the new session's datagram reaches OpenThread. Host tests also
replace the link-local address during join, receive and queued output,
inject a UDP output error and delay a probe across timer wrap. The native OpenThread test rejects
a probe with a registered service, delays cleanup for 1.5 seconds and
checks that three fresh probes precede the first response on restart.
A brief outage between observations can go undetected. Set
`LAB_MDNS_LWIP_BUILD` to use a build directory other than `build-host`.
`tools/test.sh` runs it.

These are host simulation and firmware build results. No Ethernet
announcement, IPv6 renumbering on wire or peer hop-limit behavior has
been verified on hardware. Non-outage IPv6 address changes can wait up
to one 1 s inspection interval before being sampled on the TCP/IP thread.
The queues can consume roughly 36 KiB of temporary heap at maximum packet
size.
`lab_srp_mdns_start` returns true before the socket exists. A failed open shows up within one poll as a stop and
in the `open_failed` counter of `lab_mdns_lwip_status`. A start while the
link-local address is still tentative fails that way. More than 16
datagrams per 100 ms are dropped. The looped copy of our own multicast
shares lwIP's loopback queue (`CONFIG_LWIP_LOOPBACK_MAX_PBUFS`, 8 here).

## Discovery with automatic routing

On an isolated network, install the matching `--mdns` build on one
router. Keep discovery off on the other routers for this trial.
Use the [physical trial](discovery-trial.md) for identity checks, a
fresh service name, an idle peer, independent browsing and cleanup.
Replace the manual `lab publish` and fixed prefixes with the following
sequence. Do not mix manual and automatic routing in one boot.

1. Run `lab auto` and wait for `lab status` to show ready Ethernet and
   Thread routes. Verify the peer is on the same partition and has a
   preferred address on the favored Thread OMR /64. Record both prefixes.
2. Run `lab srp on` and poll `lab srp status` for `state=running owned=1`
   and a port. The server may be owned while still waiting to publish.
   Register on Thread with mDNS off. Record the service and its OMR
   address. Check for no matching advertisement from this router.
3. Run `lab srp mdns on` and wait for `socket=1`. Browse and resolve the
   existing registration from Ethernet. Compare the AAAA record to the
   peer's OMR address. Repeat the rename, port change and expiry checks.
4. Run `lab srp mdns off`. Check that registration remains available on
   Thread, the socket closes and automatic routing still works. Restart
   mDNS and verify only current services return. A socket failure alone
   also leaves the Thread server available while routes remain valid.
5. In separate fault trials, change the favored prefix or interrupt the
   Ethernet link. Check that both lab-owned services stop. Returning to
   ready routes alone must not reopen discovery. Explicitly start both
   services again and repeat the browse with fresh addresses. Check for
   stale responses after cache expiry. End with `lab srp off`.

The automatic worker uses a 100 ms poll interval while mDNS is active.
It rechecks route installation, manager state, partition qualification,
dataset identity and the Ethernet interface. Starting or stopping discovery
never reinitializes the automatic routing manager or signals link down.
These commands do not enable application transit or group forwarding.

## Browsing when registrations are split across routers

Two independent SRP servers can each hold one instance of the same
service type. With the pinned OpenThread responder, a Thread PTR query
that matches any local registration finishes before consulting the
Ethernet discovery proxy. The LAN sees both services. A Thread client
can resolve either instance by name through either server but discovers
only the local name in a browse.

The experimental native mDNS profiles build project-local copies of
the [DNS-SD responder and mDNS cache](../boards/split_browse.cmake)
from the pinned SDK. The build checks both source digests and leaves
the SDK intact. Recheck older mDNS builds with their original checkout.
While the discovery proxy is running, a base service PTR query opens a
native browser for 500 ms of cached and newly received Ethernet results.
This also covers types for which every instance is on the LAN. The
collection window adds latency even with one instance.
The default, Thread-only SRP and OTA builds keep the original responder.

- Each pending query owns a distinct callback. The existing OpenThread
  query queue and timer retain and release its response message.
- Instance labels are compared case-insensitively within the queried
  service type. Live local registrations take precedence. A zero TTL
  removes a collected label. On completion the responder checks the
  infrastructure interface again and reads the current SRP records.
  Remote answers use the discovery proxy's ten-second TTL cap.
- The cache reports the remaining lifetime of each PTR, SRV, TXT and
  address record when a new subscriber joins. An expired entry awaiting
  timer processing is skipped. A live fraction of a second reports one
  second because zero signals withdrawal. TTLs reflect callback time,
  so the collection window and transit time can still delay expiry at
  the client.

  In a Nexus simulation two subtype PTRs arrived once with a ten-second
  TTL. Before the change five radio seeds returned ten seconds again
  on a query at eight seconds. With the change all 100 radio and 100
  TREL seeds returned one or two seconds for each PTR and no answers
  after expiry. A separate native simulation isolated the publisher
  after a cold browse. Cached SRV, TXT and AAAA each returned ten seconds
  with the stock proxy and one or two with the adapted cache. Neither
  test measures physical Ethernet or Matter device recovery.
- With a single local answer, the SRP server can include SRV, TXT and
  address records. With no local match at either end of the window and
  zero or one remote name, the original discovery proxy uses the rest
  of its six-second deadline to wait for a first result or resolve the
  single instance and include those additional records. For multiple
  answers resolve each instance explicitly. Equal instance names with
  conflicting metadata require independent investigation.
- The lab supports four concurrent merged queries, each holding up to
  eight distinct remote labels. A capacity failure returns DNS server
  failure. The client should retry later. A shutdown before the deadline
  discards pending LAN answers. A server shutdown can fail the query.
- A direct LAN service lookup can also wait for an address after it has
  received SRV and TXT. The adapted proxy rechecks these records in the
  current native cache before returning an asynchronous answer. It uses
  four separate slots for SRV-only and combined SRV/TXT queries together.
  A fifth pending lookup gets server failure. The recheck adds no second
  wait. Changes that never reached the cache remain invisible, and separate
  DNS transactions do not share a snapshot.
- For direct LAN lookups of operational Matter services (`_matter._tcp`),
  the adapted responder returns server failure if the final cache check
  still has a partial SRV answer. Otherwise a client can retain an old
  target and complete a separate AAAA query after the service moves.
  Retry the service lookup. An unchanged host that is slow to supply
  its address also incurs this retry. Empty misses, PTR browses and
  ordinary services such as `_printer._tcp` retain their prior behavior.
  This rule applies to the LAN discovery proxy, not local SRP answers.
- The pinned client's optimized fallback sends separate SRV and TXT
  questions in that order. If an operational Matter TXT query arrives
  while a single unpaired SRV-only lookup for that instance from the
  same IPv6 address and port is pending, the proxy rechecks the TXT
  cache after the SRV lookup finishes. Up to four TXT replies can wait
  within their original deadlines. Multiple possible matches, duplicate
  requests for an already paired lookup or exhausted slots return server
  failure. DNS has no shared transaction ID for this pair. An unrelated
  TXT question from the same socket for the same instance can also wait.
  TXT arriving first, queries from different sockets and nonoverlapping
  lookups have no such coordination.
- A subtype browse such as `_I0123456789ABCDEF._sub._matter._tcp`
  collects only the requested subtype from SRP and the LAN. The PTR
  owner includes the subtype. Its target uses the base service name.
  The same four collectors handle base and subtype queries, with no
  additional persistent storage. Both the subtype and the service type
  must match a callback, including a withdrawal.
- Queries with multiple subtype labels, browse names of 48 bytes or
  longer after removing the domain, unmatched TXT queries and custom
  query handlers keep the pinned behavior.
  A second remote name arriving after the collection window can still
  be missed. Packet loss and still-valid cache entries can also affect
  this bounded sample.

### Reproduce the comparison

The [native simulation](../tests/native_reverse.cpp) in
`tools/test-native-discovery.sh` uses two OpenThread instances connected
by an in-memory link. Four outstanding browses see a TXT change at
unchanged port 631 before the publisher supplies AAAA. The stock
responder returns the old TXT and the adapted responder returns the new
one. A separate test moves an operational Matter instance from `desk`
to `bench`, then supplies the old address after a fresh lookup has already
resolved `bench`. With a move at 1.5 seconds the adapted responder
returns `bench`. At 6.5 seconds explicit SRV and SRV/TXT clients see
server failure on the original request. The pinned client's optimized
mode retries and resolves `bench`. In that trial the publisher changes
TXT from `T=1` to `T=2` at the same time as the target. A passive
UDP observer sees the combined question, server failure, then separate
SRV and TXT questions with no early answer. The client must get the
new TXT and address without a second client warming the cache. The
simulation also checks explicit separate queries, standalone TXT,
ambiguous requests and shutdown with both questions pending. These
tests do not exercise a physical Matter device.

Run `tools/test-return-path.sh` with the pinned SDK. The
[split registration scenario](../tests/srp_split.cpp) runs the stock
and adapted responders in separate Nexus processes with the same seeds.
Logs are in `build-ot-return/{stock,split}-browse/<seed>.log`. The
two Thread publishers explicitly select different unicast servers.
Each registers a unique host, instance, port, TXT value and IPv6 address.
An independent Thread leader browses via each server's mesh-local
address on DNS port 53. A sixth node browses the simulated LAN.
The result masks use bit 0 for `desk` and bit 1 for `lamp`.

In the same simulation both registrations join subtype `_both` and
only desk joins `_desk`. The stock responder sees only its own
registration for the shared subtype. The merged responder returns
both names through each server. The desk-only browse returns one name
through either server. Concurrent mixed-case and base queries share
the four slots, and disabling SRP during collection must clear the last
local answer from both the base and subtype responses.

That LAN node also publishes two instances of a separate `_wired._udp`
service with no local SRP registration. In seeds 1–100 the stock
responder returned only `lamp` (`wired-only mask=2`), while the adapted
responder returned both names (`wired-only mask=3`). Both names resolved
individually. After withdrawing `lamp`, four concurrent browses each
returned `desk` with its port, TXT and IPv6 address. After withdrawing
`desk`, the empty browse was still pending at 5.9 seconds and complete
by 6.2 seconds. These are simulated Ethernet and Thread observations.

### Separate subtype trial on hardware

Use a new run of the four-board procedure below with separate transcripts
and captures. Change the service names only in the two service-add commands.
Use the pinned CLI's comma-separated subtype syntax.

```text
ot srp client service add desk _demo._udp,_both,_desk 12345 0 0 03763d31
ot srp client service add lamp _demo._udp,_both 12346 0 0 03763d32
```

Confirm the registered subtype lists on both publishers. With both
proxies active, collect the usual six base queries plus these two
browses for **each** server on each observer. Resolve the instances
using the base service name. Capture the LAN advertisements from
startup and retain both subtype PTR sets while the base records are live.

```text
ot dns browse _both._sub._demo._udp.default.service.arpa. <server-mleid> 53
ot dns browse _desk._sub._demo._udp.default.service.arpa. <server-mleid> 53
```

```sh
python3 tools/split_wire.py private/subtypes.pcap _demo._udp --subtypes \
  --router "$MP10_LINK_LOCAL" desk left 12345 v=1 "$S3_OMR" \
  --router "$P4_LINK_LOCAL" lamp right 12346 v=2 "$WAVESHARE_OMR"
for observer in s3 waveshare; do
  python3 tools/split_thread.py --phase subtypes "private/$observer-subtypes.txt" \
    "$MP10_MLEID" "$P4_MLEID" "$S3_OMR" "$WAVESHARE_OMR" || break
done
```

Keep these records separate from the standard registration replay,
which expects the original service-add commands. Check the server
identities, counters and cleanup independently. This tests discovery
filtering only. Real Matter commissioning requires its own device run.

### Four-board split registration trial

Use an isolated bench after the endurance run and attended installation
of the [verified Backbone TMF images](../README.md#four-board-backbone-tmf-preflight).
Keep the four boards on one `OpenBR-Lab` partition. Use MP10 and P4 as
servers on the same Ethernet link as a Mac. Keep the S3 and Waveshare
attached to Thread with lab routing idle. They publish and also issue
the DNS queries. Add a fifth Thread node for an independent observer
if available. Leave group forwarding off.

Before starting either server, check `ot srp client state`,
`ot srp client host`, `ot srp client service` and `ot srp client autostart`
on both publishers. Require idle clients without a host name or services.
Save each autostart setting and the values of `ot srp client leaseinterval`
and `ot srp client keyleaseinterval`. Then run `ot srp client autostart disable`
and `ot srp client stop`. Check for unexpected SRP servers in
`ot netdata show`. The checked split trial requires the exact names
below. Defer it if any are occupied.
Keep console logs and captures private.

On **each server**, run `lab auto` and poll `lab status` for `routes ready`.
Require the same Ethernet and Thread prefixes on both routers. Manual
`lab publish` requires the sole leader and cannot support this pairing.
Record each `ot ipaddr mleid`. Run `lab srp on` and poll `lab srp status`
for `state=running owned=1`, `mode=unicast`, a nonzero port and zero
hosts and services. Confirm both entries in `ot netdata show`. Keep mDNS
off for the first check.

Substitute each server's own mesh-local EID and SRP port below. On each
publisher use `ot ipaddr -v` to select its preferred address on the
shared Thread OMR /64. After each `start`, check `ot srp client server`
before adding the corresponding records.

| Publisher | Server | Host | Instance | Port | TXT |
| --- | --- | --- | --- | ---: | --- |
| S3 | MP10 | left | desk | 12345 | v=1 |
| Waveshare | P4 | right | lamp | 12346 | v=2 |

On both stopped publishers set the lease intervals before registration.

```text
ot srp client leaseinterval 180
ot srp client keyleaseinterval 900
```

The pinned client caps its requested TTL at the lease. Its default
lease can be 7,200 seconds. A long advertisement would keep the
withdrawal capture open through cache expiry. Leave the TTL override
unchanged.

On the S3 run

```text
ot srp client start <mp10-mleid> <mp10-srp-port>
ot srp client server
ot srp client host name left
ot srp client host address <s3-omr-address>
ot srp client service add desk _demo._udp 12345 0 0 03763d31
```

On the Waveshare run

```text
ot srp client start <p4-mleid> <p4-srp-port>
ot srp client server
ot srp client host name right
ot srp client host address <waveshare-omr-address>
ot srp client service add lamp _demo._udp 12346 0 0 03763d32
```

Wait for `state:Registered` in `ot srp client service` on each publisher.
Check `hosts=1 services=1` in each server's `lab srp status` and inspect
`ot srp server service` to confirm the intended split. Check the 180-second lease,
900-second key lease and a granted TTL of 30 to 180 seconds on each
service. The pinned server defaults to a 30-second minimum. Both
registration checks enforce these bounds. The runner checks the actual departing records in the tap
before removing the host. A TTL above 180 seconds aborts removal.
Always wait for the observed cache deadline, including later refreshes.
Stop if a partition, prefix, registration or selected server changes
unexpectedly.

Before enabling mDNS, save a registration snapshot from all four boards.
Use a separate private directory with `s3.log`, `waveshare.log`, `mp10.log`
and `p4.log`. Keep the original console logs. For the offline replay,
extract the following records in order, with command echoes starting
at `lab` or `ot`, without prompts. Include every OT response through
`Done`. Wait for all four boards to have router or leader roles, with
one leader among them.

1. On each publisher only, retain its original `ot srp client service add`
   command above and its result. Do not add the service again.
2. On every board, run `lab status`. Retain the command and just the
   `app_elf_sha256=`, `host=`, `thread_router`, the immediately following
   `uart_boot_id=` or `p4_boot_id=` when supported by the verified ELF,
   `routes ready` (servers only) and `lab enabled=` lines. Keep the complete
   `rcp=` version on the host line. Replay rejects missing versions,
   placeholders such as `unknown`, nonprintable text and versions of
   127 UTF-8 bytes or more because the firmware may have truncated them.
   Require disabled lab forwarding on publishers and enabled forwarding
   on servers.
3. On each publisher, run `ot ipaddr -v`, `ot srp client state`,
   `ot srp client server`, `ot srp client host` and `ot srp client service`.
   Use a preferred, valid SLAAC address from the shared OMR prefix.
4. On each server, run `ot ipaddr mleid`, `lab srp status` (retain the
   command and only the `srp state=` line), then `ot srp server service`.

With the verified Backbone TMF builds still present, use the same four
addresses as for the Thread DNS checks below.

```sh
python3 tools/split_publishers.py "$REGISTRATION_DIR" \
  "$MP10_MLEID" "$P4_MLEID" "$S3_OMR" "$WAVESHARE_OMR"
```

The replay checks firmware identities, one partition, matching routes,
selected server addresses and SRP ports, registered client records and
live server records including TXT and remaining leases. The host ELF
digest identifies the application. The reported radio version alone
cannot verify the RCP binary. The excerpts
cannot establish simultaneous capture or continued registration during
later queries. Compare the timestamps and counter changes in the originals.

From each publisher run the following browse once per server, substituting
its mesh-local EID. Use DNS port 53. Wait for each query to finish and
record both servers' `lab srp status` counter deltas. With mDNS off,
expect only `desk` through MP10 and only `lamp` through P4.

```text
ot dns browse _demo._udp.default.service.arpa. <server-mleid> 53
```

Start a LAN browse with `dns-sd -i en0 -B _demo._udp local.` using the
actual isolated interface. Capture IPv6 UDP 5353 there. On both servers
run `lab srp mdns on` and wait for `listening=1` and `socket=1` in
`lab srp status`. Require both names on the LAN and exactly one of each
in every fresh Thread browse through either server. Resolve both through
each server separately, since a multi-instance browse can omit details.

```text
ot dns servicehost desk _demo._udp.default.service.arpa. <server-mleid> 53
ot dns servicehost lamp _demo._udp.default.service.arpa. <server-mleid> 53
```

Compare the host, port, TXT and OMR AAAA on both links using the
[LAN resolution commands](discovery-trial.md) with the names above.
Record response times, sources and TTLs. Save a separate classic Ethernet
pcap for the interval when both services are live. Save the six successful
queries per observer (one browse and two servicehost commands per server)
as a plain text transcript. Include each command starting with `ot dns`
and the complete response through `Done`. Omit prompts and unrelated
console messages. Keep the original logs for timing and counter checks.
For the example names and values above, substitute the measured addresses
and run the offline checks from the repository root.

```sh
python3 tools/split_wire.py lan.pcap _demo._udp \
  --router "$MP10_LINK_LOCAL" desk left 12345 v=1 "$S3_OMR" \
  --router "$P4_LINK_LOCAL" lamp right 12346 v=2 "$WAVESHARE_OMR"
for observer in s3 waveshare; do
  python3 tools/split_thread.py "$observer.txt" "$MP10_MLEID" "$P4_MLEID" \
    "$S3_OMR" "$WAVESHARE_OMR" || break
done
```

The LAN check requires simultaneous unexpired multicast records from the
assigned link-local sources. Capture a single IPv6 VLAN stack or untagged
Ethernet throughout. Each gateway and the separate probe host must have
a distinct, stable Ethernet source address. The Thread check requires exactly two labels
in each browse, the expected SRV, TXT and AAAA values and positive TTLs.
Keep the additional SRV, TXT and AAAA lines on a single local browse
result. A two-name browse returns the names alone. The pinned discovery
proxy caps remote record TTLs at ten seconds. For counter checks across
the whole trial, use the [combined replay](#replay-all-five-discovery-phases).
For separate control transcripts, use the same Thread command with
`--phase local` while mDNS is off or `--phase withdrawn` after removing
`lamp` and waiting for expiry. Include one browse and one explicit
servicehost query for each server's expected singleton. The local control
expects `desk` on MP10 and `lamp` on P4, the withdrawal control expects
`desk` on both. For a remote singleton browse the pinned CLI can print
an unspecified host address with zero TTL, sometimes with an empty TXT
of zero TTL. The checker accepts these placeholders only when a later
explicit servicehost lookup returns all the expected records with positive
TTLs. Neither snapshot measures the time to expiry.

Run `lab srp mdns off` on both servers, wait for `open=0 socket=0`
and `released=1`,
then repeat the local-only check with both registrations intact. Restore
mDNS on both and repeat the two-name check. Start a new continuous
Ethernet capture before removal. Capture a fresh complete set of records
from each gateway while both registrations are live. On Waveshare run
`ot srp client host remove 1` while P4 is reachable. Verify P4 has no
live records and MP10 still has `desk`. Measure how long `lamp` remains
visible on each link. After expiry require fresh browses through both
servers and on the LAN to return only `desk`. A timeout cannot establish
withdrawal.

For the LAN withdrawal replay, keep the capture running through the P4
`lamp` PTR goodbye. Wait past the longest observed positive TTL for
`lamp` and `right`, including any refreshes, even if the browser already
removed the entry. From a separate browser host send a fresh multicast
query with no known answers. Send another at least three seconds later
to bound the observation interval in the capture.

```sh
python3 tools/discovery_trial.py browse "$IFACE" "$BROWSER_LINK_LOCAL"
sleep 3
python3 tools/discovery_trial.py browse "$IFACE" "$BROWSER_LINK_LOCAL"
```

Stop the capture before removing `desk`. Use a full classic Ethernet pcap
with valid IPv6 UDP checksums and no capture drops. Keep the surviving
gateway first and the withdrawn gateway second.

```sh
python3 tools/split_wire.py withdrawal.pcap _demo._udp --withdrawn "$BROWSER_LINK_LOCAL" \
  --router "$MP10_LINK_LOCAL" desk left 12345 v=1 "$S3_OMR" \
  --router "$P4_LINK_LOCAL" lamp right 12346 v=2 "$WAVESHARE_OMR"
```

This requires a complete multicast `desk` answer within two seconds
after a post-expiry probe, with overlapping PTR, SRV, TXT and AAAA
lifetimes. A positive `lamp` or `right` record after the goodbye fails
the replay. Inspect the actual browser and Thread responses separately.

For the bounded two-probe checks after restart and cache expiry,
the multicast answer and its latest observed lifetime must both
cover the repeat probe. A later multicast or browser-directed reply
can shorten that lifetime. It cannot substitute for the timely
multicast answer. In synthetic captures, a TXT update three seconds
after the first probe with a one-second lifetime failed at the
four-second repeat. A two-second lifetime passed in both phases.
Reject conflicting lifetimes for one record at a single capture
timestamp. The four-board verifier also checks that a directed
reply to the browser uses the Ethernet destination learned from
the browser's probes.

Remove the S3 host the same way. Verify both server counts reach zero,
stop both clients, then run `lab srp off` on each server. Verify the
sockets close and both SRP entries disappear from Network Data. Restore
each stopped client's saved lease and key lease intervals and verify
both values before restoring autostart. Stop the Mac tools and run
`lab stop` on the two gateways if they began idle. Use a separate
autostart-enabled client trial for automatic server selection after loss.

### Check short leases in Nexus

Run `OT_NEXUS_SEED=1 build-ot-radio/openbr-srp-split --bounded-lease`
after building the radio-only targets. The return-path suite repeats this
test for seeds 1 through 100. The topology has a separate Thread reader,
two routers, two publishers and a LAN browser. Both SRP clients request
180-second leases and 900-second key leases. Check the server grants and
service TTL at registration and again after the initial lease has elapsed.
Both Thread browse endpoints and the LAN browser must still see both names.

The right publisher then removes its host and releases the key. Both
browse endpoints and the LAN browser must see only `desk` after removal
and again more than 180 seconds later. The right server must be empty
and the left grant live. The maximum observed LAN browser PTR TTL must
be positive and no greater than 180 seconds. This simulation checks the
SDK's lease and discovery behavior. The physical trial separately needs
timestamps, all four record types on the wire and the four console logs.

### Move a registration to an occupied survivor

Run `tools/test-return-path.sh` for the TREL-enabled Nexus profile or
add `--radio-only`. To repeat one trial after building, run

```sh
OT_NEXUS_SEED=1 build-ot-radio/openbr-srp-split --split-takeover
OT_NEXUS_SEED=1 build-ot-radio/openbr-srp-split --takeover-expiry
```

The `lamp` client auto-selects the right server before the left server
starts. The `desk` client pins its registration to the left. Stop mDNS
and SRP on the right while leaving Thread attached. Sample the selected
server and both registrations every 100 ms. Completion requires a
registered client and two distinct live hosts on the left.

| Nexus profile | Selection, ms | Registration, ms | Residual lease at silent stop, ms |
| --- | ---: | ---: | ---: |
| Radio only | 100 / 200 / 500 | 1100 / 6300 / 11000 | 159051 / 159304 / 159642 |
| TREL enabled | 100 / 200 / 500 | 900 / 7400 / 13500 | 159009 / 159337.5 / 159610 |

Values give minimum, median and maximum across seeds 1–100. Each mode
uses the same takeover for a given seed. The warm LAN browser never
lost the lamp PTR during takeover. A new LAN browser found both names
within its five-second observation while the right publisher was off.
After restart both Thread responders returned both instances, their
shared and desk-only subtypes as applicable, and the expected ports,
TXT and addresses. Both registrations stayed on the left.

In `--split-takeover` lamp explicitly removes its host. In
`--takeover-expiry` it stops renewing without sending a deletion. In
all 200 silent stops the server dropped lamp at the remaining lease
deadline and both LAN browsers removed its PTR in the same simulated
millisecond. Thread browses sent two seconds later showed only desk.
Desk kept renewing through another 180 seconds. In both modes a direct
lamp query received a response without service information from each
gateway. A timeout fails this check.

All 400 trials used simulated service shutdown and return. Warm cache
visibility cannot establish continuous application delivery. Physical
power loss, live LAN capture and independent client traffic still need
separate trials.

### Replay native mDNS through the split capture checker

Run `python3 tests/split_capture.py build-ot-radio --seeds 100` and
repeat with `build-ot-return` for TREL. The return-path suite includes
five seeds per selected build. In `--split-wire`, the two clients register
with the proxies off. The LAN node sends nine fresh PTR queries across
startup, disable, restart, pre-removal and post-expiry. The right client
removes its host and releases its key. The final pair starts 182 simulated
seconds later. The Ethernet verifier requires a goodbye, expiry of every
observed departing record and a fresh complete answer for desk alone.
A paired replay removes the departing gateway's packets after removal.
Even with the same post-expiry answers, it must yield no scheduling
deadline and fail the final withdrawal check.

On 23 December 2026 all 100 seeds per build passed again with cache
deadlines carried across captures and full SRV comparisons. The runner
also passed 48 simulated Thread queries against the four retained
`3a9048f` images. No physical DNS traffic was collected. Times below are
simulated milliseconds from the first query in each window to the last
required PTR, SRV, TXT or AAAA record. They exclude the five-second
startup wait and the cache expiry wait.

| Nexus build | Both after restart, min / median / max | Desk after expiry, min / median / max |
| --- | ---: | ---: |
| Radio only | 36 / 97 / 120 | 20 / 68.5 / 120 |
| TREL enabled | 28 / 92 / 120 | 20 / 66 / 120 |

The test retains the Nexus IPv6 addresses, UDP checksums and DNS payloads.
It wraps packets in synthetic Ethernet headers and changes the simulator's
generic UDP hop limit from 64 to 255 for replay. Only a physical tap can
verify actual Ethernet headers and hop limits. This run does not exercise
the ESP lwIP sockets, console commands or a physical service lifecycle.

### Missing the removal announcement

Use `OT_NEXUS_SEED=1 build-ot-radio/openbr-srp-split --miss-goodbye`
for the matched loss case. It shares the 180-second lease setup and
renewal check. Starting at explicit removal, the simulator drops the
right gateway's multicast and browser-directed mDNS responses. The
observer checks for zero-TTL PTR, SRV, TXT and AAAA records in those
dropped responses. It retains each last positive TTL from before the
loss. The right server must be empty after one second, while the LAN
browser still lists both services.

Run `python3 tests/split_expiry.py build-ot-radio` or substitute
`build-ot-return` for TREL. The runner pairs 100 seeds with
`--miss-goodbye` and `--miss-goodbye-30`. Only the right client's
requested TTL changes. Both cases keep the SRP lease at 180 seconds
and the key lease at 900 seconds. Times below start at the explicit
removal command. The PTR count includes positive lamp records observed
from the start of LAN browsing until removal.

| Configuration | Lamp TTL | Stale LAN entry, min / median / max (s) | Positive PTR records per run |
| --- | ---: | ---: | ---: |
| Radio only | 180 s | 98.102 / 100.969 / 103.593 | 4 |
| Radio only | 30 s | 20.075 / 20.135 / 20.229 | 11 |
| TREL enabled | 180 s | 97.954 / 101.168 / 103.633 | 4 |
| TREL enabled | 30 s | 20.051 / 20.138 / 20.229 | 11 |

The browser still listed `lamp` one millisecond before its observed
PTR deadline and removed it exactly at that deadline in all 400 runs.
With either TTL, a fresh Thread browse at +1 s through the left gateway
returned both services. The right gateway, which owned the removed
registration, returned only `desk` at +6 s. With a 180-second TTL, the
left gateway still returned both at +16, +31, +61 and +91 s. Its
ten-second cap limits each answer. A new query can obtain another
answer from the same cached LAN publication. The runner checks the
returned lamp PTR TTL against both the cap and remaining LAN lifetime
rounded up at query time. After LAN expiry both Thread queries returned
only `desk` with the impairment still active and its SRP grant live.

The shorter TTL reduced stale time for each paired seed but generated
more positive records. Compare actual traffic on the isolated bench
before considering a default change. The observed intervals depend on
the last refresh relative to removal.

This measures natural LAN browser PTR expiry after explicit server
removal. The earlier `--bounded-lease` case delivers the goodbye and
checks continued absence. Neither establishes silent SRP lease expiry
on hardware. Use the [separate lifecycle trial](discovery-trial.md)
for that evidence.

### Replay all five discovery phases

Use [split_trial.py](../tools/split_trial.py) from the process that
already owns all four isolated consoles. It issues address checks,
`lab srp status` and DNS queries through that process. It never opens
a port, changes the configuration or removes a service. Keep one private
trial directory with the four initial registration excerpts in
`registration/`. Use the same synchronized clock for the recorder and
Ethernet tap. Keep other DNS clients off the two Thread servers.

With `tools` on the Python module path, call the recorder once at each
checkpoint. Supply an `exchange(board, command)` callback that waits for
a complete response or raises on timeout. Return the decoded response
without prompt or command echo. Preserve `Done` on OT commands and all
five lines from `lab srp status`. Use board names `mp10`, `p4`, `s3` and
`waveshare`. Retain the raw console logs separately.

The recorder reads `lab group status` followed by `lab status` on each
board before and after each phase. Return both complete replies. The
40 pairs must match the original firmware, radio, role, channel, locator,
partition, boot ID and gateway prefixes. Replay lists the boards with
boot evidence in `boot_id_checked`. A legacy image without an ID cannot
exclude a reboot that returns to the same topology. Earlier transcripts
without the group and service rows need their original replay tool.

Require inactive group forwarding with no membership or pending standby,
both reverse echo modes off, manual service and reports off, and no active
Matter peers or remaining grant time. A closed group can retain its port.
Historical counts can be nonzero. Keep the group status and six permission
rows from `manual_reverse_echo` through `manual_service_reports` stable on
each board. Replay compares them across all five phases. A new Matter grant
can expire before a poll and still change the grant count. Ordinary
`lab enabled` echo and denial counters may advance. Sampling cannot rule
out a brief change that leaves no counter or state difference.

```python
from pathlib import Path
from split_thread import address
from split_trial import collect

servers = [address(mp10_mleid), address(p4_mleid)]
peers = [address(s3_omr), address(waveshare_omr)]
queries = collect(Path(trial_dir), phase, servers, peers, Path(build_root), exchange)
```

| Phase | State and capture order | Queries |
| --- | --- | ---: |
| `local` | Both registrations live, mDNS off | 8 |
| `both` | Enable mDNS on both. Capture one browser query and both fresh multicast answers in `both.pcap`. Stop capture before disabling mDNS. | 12 |
| `disabled` | Turn mDNS off, retain both registrations and wait for both sockets to close. Record the two probes in `disabled.pcap`. | 8 |
| `restored` | Re-enable both, wait for both sockets and record the same probes and both answers in `restored.pcap`. | 12 |
| `withdrawn` | After `restored` finishes, start `withdrawal.pcap`, refresh both publications, remove `lamp`, wait past expiry and run the two LAN probes above. Stop capture before calling `collect`. | 8 |

Use the same independent browser and tap for all four captures. For
`disabled` and `restored`, start a fresh capture once the corresponding
socket state settles. Send the pair of `discovery_trial.py browse`
commands above, three seconds apart, without known answers. Stop the
capture after the second query. Collect the phase's Thread results
before moving to the next state. Keep captures ordered and disjoint.
Each must start after the previous phase's console exchanges and end
before the next phase's exchanges. Start the withdrawal capture after
the restored console checks and capture finish. Send another pair of
fresh probes three seconds apart before removing lamp. The combined
replay checks both complete answers in this window and the 180-second
departing TTL ceiling in all three active captures. The LAN SRV records
must match the registered port and target with zero priority and weight.
For this combined trial, send the final probes strictly more than 180
seconds after the first pre-removal probe in `withdrawal.pcap`. Also wait
past the latest observed positive expiry, even when it is later. The
standalone one-file check does not establish this multi-phase timing.

For `both.pcap`, send one query five seconds after enabling both sessions.
Both gateways must provide their complete multicast answers within two
seconds after that query. Earlier announcements still count toward the
lamp lifetime budget. They cannot satisfy the fresh answer check. The
combined replay rejects a matching probe from another IPv6 source in
any of the four captures. The standalone publication-only check remains
available for historical captures without a browser.

Each later probe pair must contain exactly two matching queries two
to ten seconds apart. During the disabled window it rejects any observed gateway mDNS
traffic and any matching publication. After restart it needs multicast
PTR, SRV, TXT and AAAA records for both services within two seconds
after the first query, strictly before the second query and still live
then. The same timing applies to desk alone after expiry. A third probe
cannot rescue a missed first answer. Check for capture drops separately.
Two quiet probes alone cannot
prove that the gateways received them. Earlier two-capture recordings
lack these controls and cannot pass the combined check.

The recorder creates one private `PHASE.jsonl` per call and refuses
overwrites. Keep failed runs intact. For a fresh trial use a new directory.
Use the checkout containing the four matching Backbone TMF build trees
as `BUILD_ROOT`. Run the combined check before teardown.

```sh
python3 tools/split_trial.py "$TRIAL_DIR" "$MP10_MLEID" "$P4_MLEID" \
  "$S3_OMR" "$WAVESHARE_OMR" "$MP10_LINK_LOCAL" "$P4_LINK_LOCAL" \
  "$BROWSER_LINK_LOCAL" --build-root "$BUILD_ROOT" --report-sha256 "$EXPECTED_REPORT_SHA256"
```

Use the independently recorded qualification digest for both collection
and replay. The driver checks the report and local images before opening
the session and again before it removes the disposable registration.
Replay checks them at both ends and returns the selected `candidate`.
Legacy replay without the digest omits this field.

For a five-phase runner session, append `--preflight "$PREFLIGHT_DIR"`
to the replay command. Use the same four attachment logs supplied to
the runner. This also requires the second set of publisher and server
logs in `prewithdraw/`. To require that set without checking attachment
logs, use `--require-prewithdraw`. The runner always requires the second
set during final replay.

Replay revalidates both client registrations and both server records,
including the live leases, addresses and selected ports. It compares
all four identities and both SRP ports with the initial registration.
The report lists `prewithdraw_checked` and, when supplied, `preflight_checked`.
Standalone phase captures without a second registration can still be
read without either option. They lack this evidence. Any existing
`prewithdraw/` is checked even when the options are omitted. The logs
establish consistency, not freshness. Retain the raw console transcripts.

The checker matches every response to the requested server and observer.
The selected gateway must record DNS successes, with SRP answers for
local data and none for remote-only lookups. The other gateway's DNS
counters must stay fixed. The checker requires a new socket opening
on each enable, stable gateway MACs and VLAN across captures, and a
second matching LAN probe at least two seconds after the answered probe.
At both initial enable and restart, require each gateway's OpenThread
multicast transmit and receive counters and lwIP transmit and receive
counters to advance. Check them again after the live LAN probes before
removing the disposable service. Across the withdrawal capture require
at least two transmissions and one reception at each layer on both
gateways. Both publish before removal, then P4 sends a goodbye and
MP10 answers after expiry. Background traffic can add counts. Reject
decreases and retain the packet captures for attribution.

These checks rely on the console mapping and clock synchronization.
They cannot establish which packets an independent browser used or
replace the rename, natural lease expiry and power-loss trials.

For a software-only rehearsal, `python3 tests/split_trial.py --fleet
"$BUILD_ROOT"` uses actual build artifacts and synthetic replies and
captures in a temporary directory. It never accesses a console.

### Run all five phases from the console owner

After the four-board setup above, the process that owns the consoles
can use [split_run.py](../tools/split_run.py) to collect the registration
excerpts, exercise both mDNS sessions, remove the disposable Waveshare
`lamp` host and check the combined evidence. Use a new private session
directory. Keep the original add receipts from this session, each as
a tuple of the exact command and the corresponding `Done` response.
The runner never resends the add commands. Each gateway has four seconds
from the end of its toggle command to show that its socket opened or
was released. Time spent on the other console counts against this
window, including during cleanup. Both shutdowns are attempted even
when a command times out.
This covers the firmware's three-second opening window. Keep a separate
timeout on each exchange. Before removal the runner allows two extra
seconds for the tap to deliver buffered probes without resending them.
Every live capture check rejects packets dated at or before that
capture's opening timestamp. Both pre-removal flushes use the same
start time so earlier packets from that capture remain valid. A stale
capture stops the runner before it removes the lamp registration.
On live status reads the runner rejects pending boot restore, incomplete
route withdrawal and failed cleanup before saving the identity excerpt.
A completed automatic restore followed by a clean stop is valid. Keep
the full console logs because replay cannot reconstruct the omitted rows.
The runner compares forwarding permissions and counters from the initial
registration through the final phase, including the second registration
check and the final group and host status reads on all four boards.
After reading the lamp client, it checks Waveshare identity and
forwarding again before removal. A changed boot or permission aborts
removal even if the preceding service reply was valid.
The standalone registration excerpts preserve their earlier format.
Only the five phase logs retain the paired status samples for replay.

For an owner using pySerial, [split_console.py](../tools/split_console.py)
supplies the bounded exchange callback. Pass four distinct, already
open ports keyed by board name. Match each physical identity before
use. Require exclusive ownership, command echo, a consumed
`open-br> ` prompt, no unread input, nonblocking reads and a write
timeout of at most one second. Set up the ports before registration.
Do not reopen them or toggle reset lines for this adapter.

The adapter accepts only the runner's commands for each board and
the two specified DNS servers. It checks ownership again immediately
before the one allowed lamp removal. It writes raw received bytes
to per-board files in a new private directory, separate from the
session directory. Keep the preflight and service-add logs separately.
The deadline is 15 seconds for DNS queries and three seconds for
other commands. Fully framed command errors allow the runner's
cleanup to proceed. After a timeout, partial write or wrong echo,
the adapter refuses further commands on that port. Check the affected
board and reconcile its mDNS and registration state under exclusive
control before resuming. Never retry an uncertain removal.

In a simulated timeout on either gateway just before withdrawal, the
runner left the lamp registered and verified mDNS shutdown on the
responsive gateway. The other gateway remained enabled in the simulation.
An unsynchronized console error during cleanup can follow an earlier
timeout. Check the full error chain and both gateway states.

#### Connect the separate wired browser

On the independent browser host, use the same tools revision and run
the [stdio worker](../tools/split_browser_worker.py) through the lab's
existing remote process transport. Choose the browser's isolated
Ethernet interface and its unscoped link-local address.

```sh
python3 -u tools/split_browser_worker.py "$BROWSER_INTERFACE" "$BROWSER_LINK_LOCAL"
```

On the tap host the console owner supplies the transport's stdin and
stdout as separate, unbuffered binary pipes. For a Python subprocess
use `stdin=PIPE, stdout=PIPE, bufsize=0`, with no terminal and with
stderr separate from the protocol. Keep that process open during the
entire trial, including the cache expiry wait. The worker opens no
listener. It sends one fixed IPv6 mDNS browse per command on the
specified interface. Start it only for the attended isolated trial.

[Browser](../tools/split_browser.py) checks the source greeting within
five seconds and allows two seconds per numbered acknowledgement.
The nine commands cover initial publication, disabled and restored
sessions, and the pairs before removal and after expiry. A stale or
missing acknowledgement stops the session. Do not resend a command
or reuse its pipes. The tap must independently show the actual probes
and required answers. The acknowledgement confirms a local send only.

```python
from split_browser import Browser
from split_console import Consoles
from split_run import run
from split_tap import Tap

# worker is the console owner's process transport to the separate host.
with worker.stdout, worker.stdin:
    send_remote_browse = Browser(worker.stdout, worker.stdin, browser)
    exchange = Consoles(owned_ports, servers, new_raw_directory, owns_lamp=still_own_lamp)
    result = run(new_session, servers, peers, build_root, gateway_links, browser,
                 exchange=exchange, adds={"s3": desk_receipt, "waveshare": lamp_receipt},
                 capture=Tap(tap_interface), browse=send_remote_browse,
                 owns_lamp=still_own_lamp, report_sha256=expected_report_sha256,
                 preflight=attachment_log_directory)
```

The owner must also reap the transport on every exit and check for a
successful worker exit after a complete trial. Close the pipes on an
abort so a waiting worker sees EOF. Keep failure logs private.

Use the same four attachment logs as the fleet preflight. With
`preflight` supplied, the runner checks firmware, radio, Thread role,
channel, locator, partition and boot ID against the initial registration
before querying DNS or enabling mDNS. The returned `preflight_checked`
lists the boards compared. Omitting the directory skips this comparison.

Use the same ordered IPv6 address lists and bounded `exchange` callback
as for `collect`. Supply the MP10 and P4 link-local addresses in that
order and the browser's link-local address as unscoped strings.
`still_own_lamp()` must check the live exclusive console assignment and
ownership of the disposable registration, returning `True` only while
both hold. The runner repeats registration and firmware checks before
withdrawal, then requires two fresh probes and complete answers before
issuing `ot srp client host remove 1`. After the probes it checks all
four identities again, reading Waveshare last. It checks the Waveshare
client address, state, server, host and complete service list again,
then checks the latest tap frames and confirms ownership. The live
checks compare browser and gateway Ethernet addresses and VLAN tags
across captures before allowing removal. Host removal
affects every service on that client. Any extra service stops the run.
These checks cannot detect a change after the last read and before the
command. Within 30 seconds Waveshare must
report a removed host, an empty service list and an enabled SRP client.
A lost acknowledgement can leave the client retrying even after a
server goodbye. The runner never repeats the removal. It checks the
captured PTR goodbye and schedules the final probes after the latest
positive lamp record expiry across `both.pcap`, `restored.pcap` and
`withdrawal.pcap`, including unicast refreshes. A browser may have missed
a later, shorter advertisement. A departing TTL over 180 seconds blocks
removal if observed beforehand and aborts the wait if seen afterward.
The 180-second minimum covers a full-lifetime refresh just before the
continuous withdrawal capture, assuming the configured TTL ceiling.
It cannot exclude packet loss or a longer unobserved lifetime.

In the withdrawal capture, a zero TTL for any surviving desk PTR, SRV,
TXT or AAAA record invalidates the trial. This includes a reply directed
to the browser after its final probe. In a synthetic five-phase replay,
each of the four directed goodbyes used to pass while all four multicast
goodbyes failed. Both forms now fail. Positive refreshes in both forms
still pass. Only multicast responses can satisfy the browse requirement.

Use UTC and monotonic clocks on the tap host. The runner samples their
offset before opening the withdrawal capture and checks it again before
removing the host and during the wait. An offset change over 100 ms or
a sleep that returns over 1 ms early invalidates the run. Both clocks
must pass the deadline. Do not suspend the tap host.

After the goodbye the runner sleeps at most 30 seconds at a time. After
each sleep, including the last partial wait, it flushes the tap, checks
group and host status on all four boards and reads both SRP sessions.
Keep the consoles reserved through the final queries and cleanup.
These intermediate checks run live. Retain their raw console replies
separately because the phase logs cover only the phase boundaries.
A transient failure between samples may go undetected.

Run the recorder on the dedicated receiving tap. `send_remote_browse()`
must issue one empty-known-answer query from the independent browser
using `discovery_trial.py browse`, wait for the send and raise on failure.
Keep all clocks synchronized. The [tap adapter](../tools/split_tap.py)
requires existing tcpdump access. It captures the entire isolated link
and rejects inconsistent packet counts, drops, incomplete frames and
captures over 64 MiB per phase. Keep the directory private. Retain
failed sessions separately and inspect the original console logs.

The runner attempts to close both mDNS sockets on exit. The console
owner still handles the client, SRP server and routing cleanup above,
including checking whether removal succeeded after a lost reply.
Keep all four consoles reserved until cleanup finishes.

`python3 tests/split_run.py --fleet "$BUILD_ROOT"` rehearses the driver
with the four Backbone TMF builds, simulated consoles, a virtual clock
and generated packets. This command does not open the tap or the boards.

## Service discovery across a router outage

For an isolated automatic-routing trial with **two** working unicast
SRP servers, `lab srp mdns require` starts Ethernet publishing and
requests withdrawal of the local lab SRP server if publishing fails.
Run `lab srp on` first. Verify `mdns_required=1`, `socket=1` and a live
registration on the selected server. Verify the alternate is advertising
an SRP endpoint in Thread Network Data and can publish on Ethernet.
Starting this mode can remove existing registrations if the bind fails.
The routing worker catches an asynchronous socket failure on a
subsequent poll. It leaves automatic routing running. Recovery requires
explicitly starting SRP and mDNS again.

The lwIP adapter also verifies local membership in `ff02::fb` on
inspection and during traffic. The sanitized host test removes that
membership with carrier and routing unchanged. The adapter stops on
idle inspection, rejects queued traffic and preserves another user's
join made after detecting the loss. Explicit restart restores reception.
During a delayed close, rejected packets can still reveal that the
original membership disappeared. Both the mDNS and Backbone TMF sockets
record that loss before checking whether traffic is still allowed. This
keeps cleanup from leaving a replacement group joined by another user.
Loss and rejoin between inspections may go unseen.

The option applies to that server session only. `lab srp mdns on` returns
to independent operation. Explicit `lab srp mdns off` clears the
requirement and retains local SRP. For planned maintenance use
`lab srp off` to withdraw both. Check registration on the replacement
and verify a fresh LAN browse before cutting power. The policy detects
loss of the local binding. Packet loss downstream, a filtered multicast
group or a silent Ethernet peer can leave the socket open. No standby
health check or automatic synchronization of server databases occurs.

If the lab SRP server was disabled outside the lab command handler,
a fresh `lab srp on` first retires the orphaned lab mDNS publisher,
even if the worker has yet to observe the disable. Recheck ownership
and explicitly request the desired Ethernet publication mode again.
A healthy, already-owned SRP server keeps its existing registration
when the start command is repeated.

### Follow a replacement Thread prefix

Use this experiment on an isolated automatic router with the mDNS
profile. A cable cut on **another** router can change the survivor's
favored Thread /64 while its own Ethernet link stays up. Once the
survivor has installed routes, save a complete `lab status` record.
Check that the running image matches the intended candidate. Use the
survivor's build directory in place of `build-btmf-s3`.

```bash
python3 tools/verify.py build-btmf-s3 --require-follow --status-log private/survivor.log
```

The optional flag requires the follow command help, pending and release
status strings and the linked socket, release and ownership checks.
With a status log it also checks the saved identity. On December 23,
all four candidate builds at `bc63cd7` passed the artifact check.
The retained S3 build at `9d7f142` lacked the release check. Host tests
covered delayed and stalled shutdown, 48 simulated discovery queries
and 48 simulated handoffs with four restorations. Physical follow
testing is still open.

Use the following commands on the survivor to exercise the feature.

```text
lab srp on
lab srp mdns follow
lab srp status
```

Wait for `state=running owned=1`, `socket=1`, `mdns_required=1` and
`mdns_follow=1 pending=0`. The socket opens asynchronously. Follow
includes the failure behavior of `require`. The additional permission
exists only in RAM and only for the current automatic session.

When one installed OMR /64 directly replaces another on the same
Ethernet /64, the worker checks that the previous socket was usable.
It withdraws the lab server and publisher. During `mdns_follow=1 pending=1`
both are off. The worker observes the new routes for at least three
seconds before attempting one fresh start. If the previous socket has
not reported release at that attempt, follow disarms and the services
stay off. Applying routes releases the OpenThread lock. After taking
it again on the initial swap and
each pending poll, the worker rechecks the favored Ethernet and OMR
prefixes and neighbor eligibility. It also compares the sampled Ethernet
link-local address with the address at opt-in. A single different sample
cancels follow even if carrier stays up and the original address returns
before the restart deadline. If the address changes after the last
worker sample, lwIP checks it again before opening the replacement
socket. A mismatch prevents the socket from opening and the worker
withdraws the required SRP service on its next poll. Changes entirely between checks
can still escape observation. On success follow stays armed for later independent
changes. Clients must register again. No old registration database,
Matter grants, reverse forwarding or multicast permissions are restored.

If the operator starts SRP and arms follow after the new routes are
installed but before the worker regains the OpenThread lock, the grant
belongs to the new prefix. The worker ignores the preceding swap for
that grant. The host worker test issues both commands in this window,
using separate lock acquisitions, then changes the OMR again.
It forces this ordering without measuring its frequency on hardware.
The second swap withdraws discovery and
the three-second qualification runs before restart. A second swap
while restart is pending still cancels it.

During the wait, an external SRP enable or an SRP or mDNS automatic
enable through the wrapped APIs cancels the pending restart, even if
the controller releases the service before the next poll. A manual
mDNS enable that reaches the listening callback also cancels it. The
pinned native core marks itself enabled before the lab refuses the
socket. Returning both services to idle does not restore permission.
The worker and native simulation tests cover transient takeovers.
Internal changes that bypass both the wrappers and the socket callback
still rely on the worker observing a change.

A route gap, local cable loss, partition change, socket failure or
second change during the wait cancels follow. The worker also cancels
if it observes another controller managing the service, a missing
neighbor or more than one second between pending checks. A failed
restart gets no automatic retry. The follow line disappears when
disarmed. `lab srp off` cancels pending work and stops lab discovery.
`lab srp mdns off` cancels follow and stops publishing, leaving an
already running Thread server alone. Choosing a different startup mode
or issuing `lab srp on` also clears follow.

For the [hardware trial and offline replay](follow-trial.md), record
status on both routers and the peer
before the fault and during recovery. Keep the LAN tap and the warm
browser running. Verify a fresh browse resolves the preferred NEW
address and test delivery independently. Repeat with `require` as the
control and verify that it stays withdrawn after replacement. Repeat
with the survivor's own cable disconnected during the wait and confirm
that reconnecting alone does not enable discovery.

### Nexus measurements

Run `tools/test-return-path.sh` in the pinned SDK shell. It builds
`openbr-srp-handoff` and runs seeds 1–100 in each of ten independent
scenarios. See `build-ot-return/srp-*` for the per-seed logs.
The client is the stable Thread leader. Two routers advertise distinct
unicast server addresses. A fourth simulated node uses native mDNS
on the shared infrastructure. The first three scenarios use one explicitly
supplied ULA. This exercises OpenThread protocol behavior. The ESP routing
worker and socket failure policy are tested separately with host mocks.

The client adds one service before the second server starts. After
the fault, it selects and registers with the replacement without
another add command. A new browser starts only after the replacement
holds a live host and service and the client reports both registered.
It must receive PTR, SRV, TXT and AAAA with the expected values.

| Time since fault in simulated seconds | Planned withdrawal | Power cut |
| --- | ---: | ---: |
| Old endpoint gone and replacement selected | ≤0.1 | 135.8–162.5 |
| Registration confirmed | 1.0–10.7 | 137.3–170.4 |
| Complete fresh LAN result | 2.0–11.7 | 138.3–171.4 |
| Median time to complete LAN result | 6.35 | 143.7 |

The table above uses TREL. On 23 December 2026 we also paired each
power cut with a planned withdrawal using the same seed. Run
`python3 tests/srp_handoff.py build-ot-return` and repeat with
`build-ot-radio`. The script subtracts the withdrawal time from the
power-cut time for each stage before taking medians across 100 seeds.

| Paired median difference in simulated seconds | TREL | Radio only |
| --- | ---: | ---: |
| Fault to replacement selection | +136.90 | +136.90 |
| Selection to confirmed registration | −0.45 | −0.90 |
| Registration to cold browse result | 0 | 0 |
| Fault to complete result | +136.55 | +136.80 |

The selection delay increased in every pair. Registration after selection
took longer in 45 of 100 pairs per build. Browse differences never exceeded
100 ms in either direction. Each pair's three stages sum to its total.
The separate medians need not add up. These measurements isolate the wait
for a new SRP server in this topology. They do not measure loss of the
Thread leader or hardware forwarding recovery.

Times are sampled every 100 ms. Removal and selection occurred in the
same sample in every run. A restarted node regained router status
20.0–140.2 seconds after power restoration using retained network
settings. The harness explicitly restarted its Thread interface,
server and mDNS. The client stayed with the replacement even after both
servers advertised again. The test updated the same service's port and
TXT, removed the host and services, then checked the active observer and
a fresh browser for stale records.

Stopping only mDNS left the client's selection unchanged and a fresh
browser without records for the entire 30-second observation in all
100 trials. Restarting mDNS restored the records on the original
server. This explains why a successful Thread registration alone is
insufficient for a LAN handoff. Physical tests must separately cover
router placement, client retry behavior, stale browser caches, duplicate
publishers and the application's actual connectivity.

### Radio-only discovery

Run `tools/test-return-path.sh --radio-only` to repeat the suite with TREL
compiled out, matching the four candidate router configurations. Logs go
to `build-ot-radio`. The [CMake setup](../tests/return_path.cmake) derives
the configuration from the pinned Nexus header. A [build-local header
correction](../tests/nexus_radio.cmake) omits a specialization that refers
to an absent TREL member. The SDK tree stays unchanged. The simulated
Ethernet link still carries mDNS and router advertisements.

Across seeds 1–100 a cold observer obtained a complete record set in
2.1–11.7 seconds after withdrawal and 138.4–197.5 seconds after abrupt
power loss. The respective medians were 7.3 and 143.65 seconds. After
power loss the original endpoint disappeared from Thread Network Data
at 135.9–187.7 seconds. Cold resolution took another 0.9–1.0 seconds
once the replacement registration was confirmed.

### Continuous observation through power loss

The `warm` scenario keeps the same LAN browser and its SRV, TXT and
AAAA resolvers running across the power cut. Both routing managers use
the same configured OMR /64. The publisher obtains a preferred address
through SLAAC and uses automatic SRP host address registration.
Once the replacement server holds the original registration, the client
changes the UDP port from 12345 to 12346 and the TXT value from 1 to 2.
The test requires matching PTR, SRV, TXT and AAAA records, a confirmed
registration and UDP delivery to that address and port. Explicit service
removal must clear all four records.

| Simulated time to first complete updated answer | Minimum | Median | Maximum |
| --- | ---: | ---: | ---: |
| From power loss with TREL | 135.5 s | 140.35 s | 166.2 s |
| From power loss without TREL | 135.0 s | 140.15 s | 165.3 s |
| From requesting the update, both builds | 0.1 s | 0.3 s | 0.6 s |

Across 100 seeds per build, every 100 ms sample contained a complete
old or new record set. The cache can mask server loss. Shorter gaps
between samples remain possible. The UDP sender was the surviving
Thread router, using its mesh-local address. The test checked delivery
before the fault and after the update. It does not establish uninterrupted
application access or Ethernet-to-Thread forwarding. This scenario uses
different routing and registration settings from the cold test, so timing
differences cannot be attributed to caching alone.

### Changing the service while the selected server is offline

Run `python3 tests/srp_pending.py build-ot-return --sweep` and repeat
with `build-ot-radio`. The [Nexus experiment](../tests/srp_pending.hpp)
starts with a continuous LAN browser showing port 12345 and TXT
`v=1`. Cut the selected gateway's power. Change the publisher to
12346 and `v=2` immediately while its SRP client still selects the
offline server. In the paired control, wait for the replacement to
accept the original registration before making the edit. A second
browser starts empty at the cut in both trials.

At the cut, the surviving Thread router sends one datagram to the
cached port and another to the other port at the same resolved address.
The listener receives only the datagram sent to its active port.
In the immediate-edit trials, the cached listing therefore looks
complete while pointing at the wrong port. In the deferred control
the cached port still works. These probes use Thread-local UDP.

On 24 December both browsers first showed the full updated record set
in the same 100 ms sample in every trial. Times below are simulated
seconds from the cut at the default 180-second TTL, with 100 matched
seeds per configuration.

| Configuration | Immediate edit, min / median / max | Deferred edit, min / median / max | Immediate edit earlier |
| --- | ---: | ---: | ---: |
| TREL enabled | 102.1 / 108.7 / 160.3 | 135.2 / 141.5 / 168.0 | 95/100 |
| Radio only | 102.3 / 108.05 / 136.6 | 134.9 / 140.25 / 168.5 | 100/100 |

At that TTL the continuous browser retained the complete old tuple until the new
one appeared. No sample showed missing or mixed records. Shorter
transitions remain possible. In both configurations replacement
selection coincided with removal of the old SRP server in Network
Data. Median selection times were 101.7 seconds for the immediate edit
and 134 seconds for the deferred edit. An edit also changes traffic
during the outage, so the paired difference cannot be attributed to
cache behavior alone.

The first observed registration at the replacement contained the new
port and TXT in every immediate-edit trial. After confirmation, a
datagram reached the updated service. Both browsers stayed current
over a further 180 seconds of sampling and cleared after explicit
removal. On hardware, check the actual service endpoint as well as
the browse result and record when each changes.

#### Shortening the cache lifetime

The same sweep repeats each cut with `--ttl-60`. Both gateways must
grant a 180-second service lease with the same key lease. Both observers
check the positive PTR, SRV, TXT and AAAA callback TTLs. The publisher
resets the service lease field to zero before reusing the entry so the
client applies its configured default. In the pinned stack the field
can still contain an internal flag after clearing a service. Before
this correction, seed 1 with TREL and an immediate edit produced a
97,200-second replacement lease and a PTR TTL of 2,147,482 seconds.
The table above uses the corrected runs.

These are median simulated seconds across the same 100 seeds per row.
Old and empty columns count 100 ms samples before the first complete
update. Empty means all four records were absent. The final column
counts seeds where the new answer appeared earlier at the shorter TTL.

| 60 s TTL | Old listing | Empty browser | First complete update | Earlier than 180 s TTL |
| --- | ---: | ---: | ---: | ---: |
| TREL, immediate | 52.1 | 55.55 | 107.75 | 54/100 |
| Radio only, immediate | 52.1 | 55.3 | 107.5 | 51/100 |
| TREL, deferred | 52.4 | 88.35 | 140.8 | 53/100 |
| Radio only, deferred | 52.4 | 87.3 | 139.8 | 53/100 |

The continuous browser had already cached records before the cut.
In every shorter-TTL trial this browser had empty samples and no
partial or mixed samples. Empty time can span multiple intervals. The shorter TTL reduced exposure to an
obsolete port after an immediate edit, but also hid the original
service in the deferred control while its port was still correct.
Neither transport showed a consistent improvement in discovery time.
These simulations leave firmware defaults unchanged.

#### Switching SRP servers during a service edit

On 24 December we replayed each radio-only edit against two SRP client
builds. Run `tools/test-srp-retry.sh --edits` in the pinned SDK shell.
The same publisher either waited for the old server to leave Network
Data or could switch after three response timeouts. Both used a
180-second service lease. Each row pairs seeds 1–100 across builds.
Times are median simulated seconds from the power cut to the first
complete updated listing in the continuous browser. The saving is the
median of paired differences.

| DNS TTL | Port and TXT edit | Stock | Timeout switch | Saving |
| --- | --- | ---: | ---: | ---: |
| 180 s | Immediate | 108.05 | 12.10 | 96.10 |
| 180 s | Deferred | 140.25 | 44.60 | 95.90 |
| 60 s | Immediate | 107.50 | 12.10 | 95.30 |
| 60 s | Deferred | 139.80 | 44.60 | 95.20 |

The experimental client recovered earlier in all 400 comparisons.
At a 60-second TTL the continuous browser had no incomplete samples
with this policy. The stock browser was empty for a median 55.3 s
after immediate edits and 87.3 s after deferred edits. A complete
listing can still contain the old port. The cut-time UDP check
confirmed that only the new port received traffic after an immediate
edit and only the old port received traffic in the deferred control.

The old server remained advertised for 257.8–323.9 s after the cut
with early switching. All stock selections coincided with removal
at 100 ms resolution. We tracked removal separately from delivery
to the updated port, checked the continuous and newly started browsers
for at least 180 more seconds and verified that both cleared after
explicit withdrawal. Delivery uses Thread-local UDP from the survivor.
The early switch depends on the publisher's configuration and can
also occur during transient reply loss. No gateway setting changed.

#### Returning after an immediate edit

The second sweep in `tools/test-srp-retry.sh --edits` compares three
radio-only Nexus runs per publisher and seed. The original router stays
off, returns after the updated service passes a three-second UDP check,
or returns 150 seconds after the cut. The fixed delay lets us compare
publishers at equal outage duration. All runs use a 180-second DNS TTL
and 180-second lease. The runner checks that the pre-return edit,
selection, registration and browser timings match the outage control.

Medians below use seconds across seeds 1–100 per row. Removal means
the old SRP endpoint disappeared from Thread Network Data. The last
column measures when the returning router advertised a new SRP port
after rejoining the same partition and explicitly restarting discovery
at the first usable route sample.

| Publisher | Power return | Old endpoint removed after cut | Router role after power | New endpoint advertised after power |
| --- | --- | ---: | ---: | ---: |
| Stock | After delivery | 101.7 | 85.35 | 96.75 |
| Stock | At 150 s | 101.7 | 78.10 | 88.90 |
| Three timeouts | After delivery | 15.5 | 0.40 | 12.00 |
| Three timeouts | At 150 s | 221.9 | 71.85 | 84.60 |

Stock clients had already observed removal before either restart.
With timeout switching, removal took a median 291.1 seconds if the
original router stayed off. Restoring it after delivery advanced
removal in all 100 pairs. Restoring it at second 150 advanced removal
in 98 pairs and delayed it by up to 18.7 seconds in two. The fast
rejoin after delivery therefore depends on the shorter outage.

In all 400 restarts the survivor kept the registration. Both browsers
retained the updated tuple at 100 ms samples through at least 180 seconds
after the new endpoint appeared. The test also rejected positive SRV
or TXT callbacks carrying the old version. Thread-local UDP from the
restored router reached the new port. Explicit withdrawal cleared both
browsers, and a five-second browse after clearing one browser's cache
found no service. This experiment did not test a physical Ethernet path.

#### Natural expiry after router return

The expiry comparison in `tools/test-srp-retry.sh --edits` pairs explicit
withdrawal with silent renewal loss after the fixed 150-second outage.
It uses the radio-only builds, an immediate edit and seeds 1–100 per
publisher policy. Both arms first verify delivery to the updated port
from the restored router. The test waits for both host and service to
finish any renewal before starting either departure. One stock pair
needed 100 ms and one timeout-switch pair needed 300 ms.

The expiry arm stops the publisher's SRP client. Its Thread interface
stays up and its SRP update count must remain unchanged. The two
gateways continue advertising their SRP endpoints. The survivor reports
the same remaining lease for host and service. The test checks that the
listing is live one millisecond before that deadline, then checks the
server's deletion flags and both browsers separately. The server still
retains the name reservation under its longer key lease.

| Publisher | Remaining lease at stop, min / median / max (ms) | Browser clear delay after deletion, max (ms) |
| --- | ---: | ---: |
| Stock | 90,063 / 137,883.5 / 179,994 | 0 |
| Three timeouts | 90,008 / 148,828.5 / 179,939 | 0 |

Both browsers had cleared PTR, SRV, TXT and AAAA records by the first
sample showing deletion in all 200 Nexus runs. Neither showed records
again during another 180 seconds sampled every 100 ms. Restarting one
browser also produced no listing over five seconds. Zero observed delay
means the same simulation sample. A physical trial still needs separate
timestamps for server expiry, Ethernet traffic and browser callbacks.

#### Missed goodbyes after natural expiry

The last sweep in `tools/test-srp-retry.sh --edits` repeats the fixed
150-second return with the same registration and expiry history. The
Nexus LAN hook selectively drops the first one, two or all three mDNS
responses containing zero-TTL records for the service or its host.
Both remote observers experience the same multicast loss. The hook
records positive responses separately for each observer and checks
that a dropped datagram carries no positive refresh for the four
records under test.

Across 100 seeds per publisher and four loss settings (800 runs),
both browsers cleared all records in the deletion sample with no
loss, one second later after one missed goodbye and three seconds
later after two. When all three were lost, each record disappeared
within one 100 ms sample of its last positive response plus its
180-second TTL. Times below are simulated seconds after deletion.

| Publisher | First record missing, min / median / max | All records absent, min / median / max |
| --- | ---: | ---: |
| Stock | 35.5 / 127.45 / 176.7 | 39.4 / 127.7 / 180.0 |
| Three timeouts | 37.7 / 131.4 / 179.1 | 37.7 / 131.4 / 179.1 |

Stock seed 46 was the only partial result. PTR, SRV and TXT were
144,547 ms old at deletion and disappeared together 35.5 seconds
later. AAAA had refreshed just 87 ms before deletion and remained
until the 180-second sample. A remaining host address alone does
not establish that the service is still discoverable. Repeat with
`OT_NEXUS_SEED=46 build-ot-radio/openbr-srp-handoff --pending-missed`.
This test models shared loss on a simulated LAN. It does not measure
how frequently the physical network loses withdrawal announcements.

### Reclaim after lost goodbyes

`python3 tests/srp_reclaim.py build-ot-radio build-ot-srp-retry --sweep`
simulates dropping all three goodbyes after v2 expires. Five seconds
later the same client key registers v3 on the pinned survivor with port
12347 and changed TXT. Across 100 seeds per build, both caches switched
in the same 100 ms sample as commit. Commit took 100–600 ms (median
300 ms) on stock and 100–500 ms (median 200 ms) on the retry build.
No mixed or missing samples appeared over 180 seconds. Thread-local UDP
from both simulated gateways and withdrawal passed. This experiment
leaves automatic server selection and physical LAN forwarding untested.

### Ethernet UDP after discovery

The `wired` scenario uses the same shared OMR and continuous observer.
It keeps UDP port 5540 and changes TXT from `v=1` to `v=2`. The simulator
waits for the new version and successful registration before sending
through the surviving router. The simulated LAN client uses its
advertisement-derived address and port 49153. The Thread publisher
echoes a distinct byte on its internal Thread socket.

Nexus fans a Thread-bound packet out to multiple simulated interfaces.
The [packet adapter](../tests/discovered_path.hpp) consumes these copies
and selects one entry router explicitly. The [lwIP adapter](../tests/discovered_transit.c)
runs the production forwarding and policy code for requests and replies.
Only packets emitted on the opposite interface proceed. The return router
is determined by OpenThread. The harness checks the peer's route lookup
against the router that actually receives the reply. It checks both
routers' favored prefixes at startup and the survivor's after handoff.
Each router has a separately linked copy of lwIP and the production
forwarding, neighbor discovery and policy code. The two libraries share
one process but expose separate entry points and keep independent state.
The adapter supplies routes and grants. Host route selection, Ethernet
drivers and the Matter protocol remain outside this simulation.

Across seeds 1–100 in each build, the initial reply used the other
router 49 times with TREL and 51 times without. Following power loss,
all 200 trials delivered the next request and reply through the survivor.
The radio-only build observed the updated record at 135.7–167.9 seconds
(median 141.2). The test rejects a request on port 12345, checks that
the original grant expires at 300 seconds even after the SRP update,
and checks revocation and fresh grants. The probes sample specific
points and do not establish continuous delivery.

### Cable loss with shared and changing prefixes

The [cable tests](../tests/srp_cable.hpp) disconnect only the selected
server's Ethernet. Its final LAN announcements are lost. The test runs
the OpenThread protocols and the firmware's route and discovery epoch
logic. The control scenarios model the worker's stop decision at
100 ms intervals and the operator's explicit restart. Both configurations below passed 100 seeds
with TREL compiled out and 100 with TREL disabled at runtime.

- In `cable-shared`, both gateways use the same configured OMR /64. The
  warm browser retains a complete answer. The client registers with the
  survivor in 0.9–10.9 s. A fresh browser also resolves the service.
- In `cable-renumber`, the survivor switches to a different /64. At the
  first 100 ms poll its old permission to publish has expired. Within
  200 ms both SRP endpoints are absent and the client has stopped. The
  warm browser still shows a complete stale answer for 171.9–172.1 s
  while offline. All four records disappear by 172.3 s. A new observer
  starting at 210 s sees nothing for five seconds.
- At 215 s the test explicitly starts discovery on the survivor. The
  original client registers without another add command. A complete
  answer with the preferred NEW AAAA arrives 1.2–14.0 s later, while
  OLD is still deprecated on the peer. Thread UDP delivery and final
  withdrawal both pass. This recovery required operator intervention.

On hardware, compare the two servers' Network Data entries, the client's
selected endpoint and a fresh LAN browse with the warm browser's cache.
Keep sampling through record expiry before re-enabling the survivor in
the renumbering case. Save the time of each `lab srp on` and
`lab srp mdns require` command. Measure recovery from those events
separately from the outage that began at cable loss. Verify the actual
preferred peer address against the [paired route trial](renumbering.md).

The separate `cable-rapid` scenario calls the [firmware decision
code](../main/discovery_follow.h) with the sampled routes and actual
OpenThread service states. It holds the survivor's link and session
constant and assumes a healthy socket. The first changed route sample
occurs at 100 ms. With 500 ms polls while pending, the decision requests
restart 3.1 s after the cut. In each of the same two builds, all 100 seeds switched
the warm observer directly from OLD to NEW. OLD remained visible for
another 1.968–13.908 s after restart (median 6.913 s). No callback
reported both addresses and no 100 ms observation lacked a complete
set. A fresh observer started after convergence resolved in 0.9–1.0 s.
Thread UDP and final withdrawal passed. Separate worker tests check
the input conditions including simultaneous Ethernet and Thread prefix
changes, ownership loss and cancellation.

The [native adapter test](../tests/native_mdns.cpp) injects a prefix
change while a live host and service remain registered. The client goes
silent without deregistering. The lab adapter disables the real pinned
SRP server, clears its host table and stops the publishing proxy. A
browse after restart finds no stale service. A new registration then
resolves with the expected host, port and AAAA. Run
`tools/test-native-discovery.sh` for this check. Its Ethernet boundary
is in memory. Neither simulation establishes physical LAN availability.

### Independent grants and delayed power loss

In `split-grants`, both gateways initially allow the same endpoint pair
for 300 seconds. At 294 seconds a probe identifies the return router.
The test renews only the opposite gateway at 297 seconds and sends
through it. At 300 seconds the original return router rejects an inbound
request. At 303 seconds the other gateway still delivers the request to
the peer, which sends a valid reply. The return router blocks that reply.
Renewing its grant restores the round trip. Explicit revocation reproduces
the one-way failure and another grant restores delivery.

Before cutting power to the first SRP server at 315 seconds, the harness
revokes the standby's grant. After the browser learns TXT `v=2`, the
survivor still rejects the request while its revoked grant would otherwise
be valid. A fresh grant restores delivery. All nine probes check the
selected ingress, peer delivery, actual return path and LAN receipt
separately. The adapter validates addresses, ports, token and UDP checksum.
All 200 simulations passed these checks. Recovery required a new grant.

For a five-second outage with immediate or delayed discovery restart on
the returning router, see [SRP power return](srp-return.md).

The `aged` control uses the same 315-second delay after initial discovery
with no UDP probes or policy changes before the cut. It follows the
`warm` procedure for the service update and Thread-local delivery.
Both delayed scenarios check the cut time explicitly. Each row below
covers seeds 1–100. Times are simulated seconds after power loss for
the first incomplete sample and updated listing. Gap is the duration
of the consecutive incomplete samples at 100 ms resolution.

| Scenario | TREL | First incomplete | Gap (min / median / max) | First updated listing |
| --- | --- | ---: | ---: | ---: |
| Idle | Off | 109.7–120.9 | 62.2 / 76.45 / 100.3 | 181.4–215.4 |
| Independent grants | Off | 109.7–120.9 | 63.1 / 75.65 / 103.7 | 181.4–214.3 |
| Idle | On | 109.8–121.0 | 66.5 / 76.1 / 105.7 | 182.5–219.4 |
| Independent grants | On | 109.8–121.0 | 63.0 / 77.95 / 101.3 | 182.2–217.7 |

All 400 trials had one contiguous sampled gap with PTR, SRV, TXT and
AAAA all absent. The first incomplete sample matched exactly in each
of the 200 seed pairs. Grant changes and probe traffic are unnecessary
to reproduce this gap. The early power cuts therefore do not establish
continuous discovery. Repeat both cut timings on the bench with continuous
browser logs and multicast capture.

### Standby grant age at rediscovery

In Nexus, both routers initially granted the same UDP path for 300 seconds.
After a successful baseline echo, the first SRP server lost power exactly
150 seconds into the grant. In `--wired-fresh` the harness renewed only
the standby's permission just before the cut. In `--wired-aged` it left
both grants alone. Each seed used the same cut and service update in
both runs. The verifier compared the baseline path, pre-probe log,
server selection, registration, browser observations and request timing.

Across seeds 1–100, each pair rediscovered TXT `v=2` at the same time.
The browser retained its cache throughout. This tests an updated
listing without requiring the survivor to publish every record anew.
The table gives simulated seconds from power loss to rediscovery and
successful first round trips via the survivor.

| TREL | Rediscovery, min / median / max | Original grant | Refreshed grant |
| --- | ---: | ---: | ---: |
| Off | 168.0 / 173.2 / 222.8 | 0/100 | 100/100 |
| On | 168.4 / 173.7 / 196.7 | 0/100 | 100/100 |

Only 150 seconds remained on the original grant. Even the earliest
request arrived 18 seconds after expiry. All 200 failures occurred at
ingress, before the Thread endpoint saw a request. After explicitly
rearming the survivor, all 400 runs delivered a new echo and verified
service withdrawal. Record both grant age and the first successful
round trip during physical testing. A complete listing alone cannot
establish that the path works.

The separate `--wired-boundary` control uses the early cut from
`--wired`. After a successful echo on the survivor, the next request
arrives at grant age 299,999 ms. The peer waits until at least one
millisecond after the probe started before replying. This forces the
return check across expiry even with same-tick delivery. The same
router forwarded all 200 requests to the peer and blocked all 200
replies. Of those replies, 45 with TREL and 31 without arrived exactly
at 300,000 ms. The rest arrived one to three milliseconds later.
All 200 rearmed probes succeeded with the same response timing rule.

Run the full comparison after building both Nexus profiles. The routine
suite runs five pairs and a single boundary seed per selected profile.

```bash
set -e
for build in build-ot-return build-ot-radio; do
    python3 tests/srp_grant_age.py "$build" --seeds 100
    python3 tests/srp_grant_age_controls.py "$build"
    for seed in {1..100}; do
        OT_NEXUS_SEED=$seed "$build/openbr-srp-handoff" --wired-boundary
    done
done
```

These simulations use the production forwarding policy with grants
supplied by the harness. They do not enable automatic renewal or exercise
a physical Matter device.

### Cache expiry and client timeout switching

In `aged`, the [Nexus packet observer](../tests/srp_refresh.hpp) parses
the first router's mDNS responses before the cut. A refresh with an
unchanged TTL can leave the browser callbacks silent. Across 200 runs
the last response for each record was 59.085–70.333 seconds old at the
cut and advertised a 180-second TTL. Each of the 800 first missing
observations matched that record's projected expiry within 100 ms.
This explains the end of cache coverage in this test. It does not
measure application downtime.

Run `tools/test-srp-retry.sh` from the pinned SDK shell for a separate
radio-only build under `build-ot-srp-retry`. This changes the simulated
Thread publisher's OpenThread setting
`OPENTHREAD_CONFIG_SRP_CLIENT_DISALLOW_SERVER_SWITCH_WITH_REGISTERED_HOST`
to zero. The lease, TTL, three-timeout threshold and 315-second cut
delay stay unchanged. The stock client waits for removal of the selected
server from Network Data after a successful registration. The experiment
allows a registered client to try the other server on timeout.

| Radio-only power cut, seeds 1–100 | Stock client | Timeout switch |
| --- | ---: | ---: |
| Standby selected | 177.0–209.3 s | 91.1–93.2 s |
| New port and TXT observed | 181.4–215.4 s | 92.5–94.7 s |
| Median time to updated listing | 192.2 s | 93.6 s |
| Runs with an incomplete 100 ms sample | 100 | 0 |

Every early switch followed three response timeouts. The observer kept
a complete listing through removal of the obsolete entry at 177.0–326.3
seconds. The test then checked Thread-local UDP delivery and withdrawal.
When both routers lost power, the records disappeared in 109.7–120.9
seconds and stayed absent through 360 seconds in all 100 runs.

**A timeout can also trigger a false switch.** In three further groups
of 100 runs, a UDP receiver consumed only the first one, two or three
replies from the original server while both servers stayed online.
One or two missed replies kept the original selection. With three,
every publisher tried the standby, received one duplicate-name error
and recovered on the original server. The auto-start callback captures
short selections between samples. No 100 ms sample showed simultaneous
live registrations or a missing listing over 360 seconds. Explicit
removal then cleared the service on both servers and the LAN observer.

Keep this option experimental. A gateway cannot change a third-party
publisher's selection policy. Different renewal schedules, partitions
and record lifetimes can change the result. No board firmware setting
was changed.

### Shorter renewal intervals during silent loss

Run `tools/test-srp-retry.sh --leases` in the pinned SDK shell. This uses
two radio-only Nexus builds with the stock registered-host policy and
the experimental three-timeout policy above. Both use the same 900 s
key lease and the same 60 s DNS TTL. The test checks the server grant
and positive PTR, SRV, TXT and AAAA callback lifetimes. A 60 s lease
normally renews every 30 s here, a 180 s lease every 90 s. The client
remains Thread leader. Both gateways advertise before the selected one
loses power. The observer keeps its existing cache.

On 23 December 2026 we tested 100 matched seeds per row. Cut timing is
seconds after the initial browse check. The two lease columns show median
simulated seconds from loss to the first complete listing with the new
port and TXT. Delta is the median of per-seed differences, short minus
long. The last column counts pairs in which the short lease won.

| Cut | Client policy | 60 s | 180 s | Delta (s) | Faster with 60 s |
| ---: | --- | ---: | ---: | ---: | ---: |
| 315 | Stock | 131.05 | 192.40 | −61.35 | 100/100 |
| 330 | Stock | 115.55 | 174.70 | −58.50 | 100/100 |
| 375 | Stock | 132.30 | 130.05 | +1.95 | 36/100 |
| 315 | Three timeouts | 35.60 | 93.60 | −58.00 | 100/100 |
| 330 | Three timeouts | 20.60 | 78.60 | −57.90 | 100/100 |
| 375 | Three timeouts | 36.05 | 33.70 | +2.50 | 0/100 |

On 24 December a repeat of all 1,200 simulated cuts reproduced the
six rows above. In seed 40 with the three-timeout policy, a 60 s lease
and a cut at 330 s, the updated listing appeared at 20.4 s. When the
old server left Network Data at 292.6 s, the client was preparing to
renew the replacement registration. It confirmed renewal 100 ms later.
The check retains the original removal time and samples every 100 ms
for up to five seconds if a renewal is pending. The updated listing
and registration must stay live, the replacement must remain selected
and the renewal must succeed. The test also rechecks the granted
service lease, key lease and TTL after the edit.

The two earlier cuts occurred shortly after both leases renewed. At
315 s the first post-cut SRP transmission took a median 23.5 s with
the short lease and 81.6 s with the long one. At 375 s the corresponding
medians were 24.1 s and 21.6 s, near the same renewal deadline.
A fixed 60 s improvement would overstate the benefit. Different update
schedules can also change simulated packet timing and random draws even with the same seed.

For the 315 s cut, the stock client's leader first reported outbound
link quality zero to the old router at 34.4 s and 92.3 s respectively
(medians). From that sample to disappearance of the old SRP endpoint
the paired intervals were 90.0–115.8 s for both leases. Each replacement
selection coincided with disappearance at 100 ms resolution. The pinned
OpenThread leader can release a router ID after 90 s of age with no next
hop and an unusable direct route. The observed interval is consistent
with that check. The probe reads `otThreadGetRouterInfo` and Network
Data, so it cannot identify the specific MAC frame that caused the loss.
The first zero outbound quality sample is distinct from the first
invalid or absent neighbor entry (`link_lost`).

All stock cases had a missing or incomplete listing in at least one
100 ms sample. With the experimental policy the short lease avoided
sampled gaps at 315 and 330 s, while the long lease had gaps in every
run. At 375 s, 63 short and nine long runs had gaps. A complete old
listing can mask an outage. Every trial also required delivery to the
updated UDP endpoint and removal of the service. This checks Thread-local
delivery from the survivor, not a physical Ethernet return path.

The healthy windows cost 11 successful renewals (4,004 UDP payload bytes)
at 315 and 330 s and 13 (4,732 bytes) at 375 s with the short lease,
versus four (1,456 bytes) throughout with the long one. Each client
transmission matched a server success with no timeout, address change
or reselection. These counts exclude initial setup and link overhead.
With both routers healthy and the short lease, dropping two replies
produced zero switches in 100 trials. Dropping three triggered a false
switch in all 100, a duplicate-name rejection and recovery on the
original server without a sampled gap or simultaneous live ownership.
Keep the physical acceptance profile at 180/900. Neither the lease
change nor the experimental client switch is a gateway firmware fix.

### Physical discovery and UDP evidence

Use an isolated bench outside endurance testing with a dedicated Thread
test peer. Keep other UDP 5540 traffic off this network. Use the existing
[two-server discovery procedure](#service-discovery-across-a-router-outage)
with a `_demo._udp` service on port 5540. Use a dedicated listener on
the peer and no active Matter device on this socket. In its console
substitute the preferred published OMR address for PEER.

```text
ot udp open
ot udp bind PEER 5540
```

For each stable phase start a fresh classic Ethernet pcap on an independent
tap before the multicast announcements or queries. Save all files privately.
Capture full frames with intact checksums and verify zero capture drops.
All IPv6 traffic in the file must be untagged or share one VLAN tag stack
with identical tag types and IDs. Priority may vary. Use a separate
continuous capture across the fault to measure interruption.

Record the cut time as Unix nanoseconds on the tap clock and document
the uncertainty. End the continuous capture before restoring the old
server. For a fixed host name, inspect the multicast timeline
with the two link-local publisher addresses. Each publisher needs a distinct,
stable Ethernet source MAC. Multicast frames must also use the
corresponding multicast Ethernet destination.

```bash
python3 tools/discovery_gap.py private/transition.pcap "$FAULT_NS" "$OLD_ROUTER" "$NEW_ROUTER" bench lab-node v=1 "$PEER" --updated-txt v=2
```

For a two-publisher cut with a simultaneous port and TXT edit, use
`--port 12345 --updated-port 12346 --updated-txt v=2` for the bench
service. The diagnostic expects zero SRV priority and weight.
`first_complete_replacement_ns` counts an intact original or updated
version from the survivor. Use `first_complete_updated_ns` for the
first live set with all requested edits. A new port paired with old
TXT, or the reverse, sets `first_mixed_replacement_ns` when PTR and
AAAA are also live. Such a set cannot establish recovery. A positive
rollback of either edited field fails even after its withdrawal.
An old-value goodbye can share a timestamp with the new value.
Conflicting positive versions at the same timestamp are ambiguous.

For renumbering, keep the original address in `PEER` and append
`--new-peer "$NEW_PEER"` with the preferred address on a different /64.
The old publisher's goodbye must still name OLD. A positive AAAA for
OLD from the new publisher fails replay. The `expect_prefix_change`
field describes the input. Check for an observed replacement separately.
After the survivor advertises the updated TXT, a positive answer with
the old TXT fails replay, even if the update expired or was withdrawn.

The JSON uses signed nanoseconds relative to the fault. Check each
record's last refresh, projected expiry, goodbye and first replacement.
`old_service_records_expire_ns` projects when the last of the original
PTR, SRV and TXT records expires. `old_host_only_tail_ns` is the
additional duration for which just the original AAAA could remain.
Both projections ignore subsequent refreshes and goodbyes. A synthetic
replay of the [seed 46 timings](#missed-goodbyes-after-natural-expiry)
projected service expiry at +35.453 seconds and an address-only tail
of 144.460 seconds. The 100 ms simulation samples rounded the two
expiry observations up to +35.5 and +180.0 seconds.

A complete replacement requires overlapping live records from the new
router. Replay applies all frames with the same capture timestamp before
checking overlap. In a synthetic capture, the last missing AAAA arrived
with a PTR goodbye 20 seconds after the fault. Neither frame order gave
a complete set until a new PTR appeared at 25 seconds. A null value
means the event was unobserved. This diagnostic
excludes unicast responses. Compare with browser logs before inferring
a cache gap. Keep the stable-phase checks below separate.

On the Mac, browse and resolve the service independently. Record the
instance, SRV target and port, TXT and AAAA. Confirm that PEER is the
preferred address on the installed Thread OMR /64. ROUTER is the mDNS
publisher's link-local address. Choose a stable wired HOST on the
distinct installed LAN /64. The client uses the supplied address and
port 5540, so keep the port fixed across the handoff.

Once `lab auto` has installed both routes, run the following on **each**
router with the same HOST and PEER. Requests and replies can take
different gateways. Each [temporary grant](application.md#automatic-matter-pair)
expires independently after five minutes. Traffic cannot renew it.

```text
lab service matter HOST 49153 PEER
lab stats
```

Check `auto_matter=1`, `matter_peers=1` and sufficient `matter_remaining_ms`
for the whole phase. Record `matter_grants`, `service_requests` and
`service_replies` before and after each phase on each available router.
Correlate the deltas with the Ethernet gateway MACs in each direction.
Use the isolated Mac interface and a new log path for each run.

```bash
python3 tools/discovered_udp.py en0 "$HOST" 49153 "$PEER" private/before.jsonl --count 2 --timeout 30
```

Watch the private log from a second terminal. Only after matching the
peer's actual receipt to the logged nonce, issue the recorded `ot udp send`
command on that peer. Preserve the independent console transcript.
Each request keeps its entire observation window open for duplicates.
The example takes at least 60 seconds and includes operator delay.
Keep the client running until it exits successfully. Replay requires
monotonic timestamps and a `window_end` event for every full window.
Older logs without these fields cannot qualify. Stop the phase capture
after the client finishes. Use the actual router address, instance label,
host label without `.local`, and single TXT string.

```bash
python3 tools/discovered_wire.py private/before.pcap private/before.jsonl "$ROUTER" bench lab-node v=1
```

After handoff, confirm registration on the replacement, change TXT to
`v=2` and confirm the update. Keep the transition in the continuous
capture. Start a fresh stable capture before a new multicast browse
and repeat with the replacement publisher's link-local source and
fresh files. Check the survivor's original grant before sending.
A reboot or route change can
revoke a grant. Record any expiry, revocation and re-arm separately.
Report delivery after a new grant as assisted recovery.

#### Service edit during a guarded leader cut

For an offline check of saved [paired power evidence](../FAILOVER-PLAN.md#verify-the-original-leaders-automatic-return),
append these options to the existing `tools/power_return.py` command.
The power trial and the discovery trial must share the original cut
capture. The second capture still verifies cold return.

```bash
--btmf --build-root "$CANDIDATE" --report-sha256 "$PIN" \
--discovery-edit "$RUN/udp.jsonl" desk lab-node 12347 v=1 v=2
```

This specific experiment observes a `_demo._udp` instance. Before the
cut, the departing gateway must publish all four live records. After
the survivor's promotion is confirmed, it must publish a complete set
with the original port and TXT, then update the fields at distinct tap
timestamps. Replay requires an intermediate mixed version. A single
atomic update is outside this experiment. Use `discovery_gap.py` for
general transition analysis.

The saved `discovered_udp.py` log must contain one exchange to the same
Thread peer on UDP 5540. The UDP source and ICMP source must be distinct
existing addresses on the same LAN /64 and use the same Ethernet MAC.
This keeps the power trial's ICMP address pair isolated. Both publishers
must match the power trial's router addresses and MACs. Both UDP
directions must traverse the survivor. The complete edit must precede
the request and the reply must precede the last wired ICMP reply on
the cut tap. The returning gateway must later carry a full round trip.

Survivor status polls must show one active single-peer grant from
baseline through a poll after the reply. The grant count must remain
constant. Countdown observations must agree on one expiry within the
existing 100 ms clock margin and millisecond tick rounding. Require
one additional service request and reply, consistent with the wire
times, and no additional service errors. The status fields alone
cannot identify which tuple was granted. The tap and the logged
payload establish the observed exchange.

The synthetic MP10 and P4 trials reverse the gateway roles. Both use
a complete survivor announcement at +144 seconds, an SRV edit at +145,
TXT at +146, a request at +147 and a reply at +148. These times are
fixture inputs. The experiment checks evidence correlation and does
not measure firmware performance, SRP ownership or Matter control.

#### General transition capture

To correlate discovery and delivery across the cut, also retain one
continuous transition capture on the controller's Ethernet segment.
Start it after the baseline UDP exchange and before a fresh multicast
publication from the original gateway. Keep the fault timestamp on the
tap clock. Include the replacement publication and every post-fault
echo through the final observation window. End before the first router
returns. Reserve the controller-to-peer UDP 5540 tuple for this check.

```bash
python3 tools/discovery_gap.py private/transition.pcap "$FAULT_NS" "$OLD_ROUTER" "$NEW_ROUTER" bench lab-node v=1 "$PEER" \
    --updated-txt v=2 --echo-log private/after.jsonl --require-survivor
```

Use the post-fault log from `discovered_udp.py`. If the peer renumbered,
append `--new-peer "$NEW_PEER"` and use that address for the echo.
The final advertised service must use UDP 5540. The replay matches
each nonce on the tap and requires the final PTR, SRV, TXT and AAAA
to be live at every request. A later advertisement cannot validate
an earlier request. With `--require-survivor`, each request destination
and reply source must match the replacement publisher's observed MAC,
and the controller must use a single distinct MAC. Without that flag
the check permits asymmetric paths. Independently verify router identities
and counter deltas before attributing forwarding to either board.

The `echo` result separates time from fault to first request and reply,
time from first complete final publication to first request, and the
first request-to-reply interval. All use tap nanoseconds. These intervals
include operator delay. They do not establish when an application could
first have recovered. Synthetic two-request tests rejected an asymmetric
second reply, a mixed update, and records expiring exactly at a request.

The verifier requires matching, unexpired multicast records before each
request, then an exact request and reply in order on the same tuple.
It rejects duplicates, mismatched payloads and relevant announcements
or goodbyes tied with a request at the tap's timestamp resolution.
If the same record has conflicting lifetimes at a single timestamp,
replay rejects both packet orders. Identical repeats are allowed.
Replay alone cannot prove browser receipt, peer identity, gateway choice,
uninterrupted delivery or autonomous recovery. Review the browser and
peer transcripts, router counters and continuous capture separately.
Close the test socket with `ot udp close`,
remove the service and issue `lab service off` on each test router.
These tools have been exercised with synthetic captures and mocked
sockets only.

## Native mDNS simulation

`tools/test-native-discovery.sh` uses the pinned OpenThread SRP client,
server, routing manager and native advertising proxy with the firmware
SRP and mDNS adapters. An in-memory socket loops multicast back and
injects a PTR browse from a link-local address. The independent
[decoder](../tests/native_mdns.py) checks complete PTR, SRV, TXT and
AAAA responses against the registered OMR address. It also checks
goodbyes for the old name and expired replacement. Retained KEY and
NSEC records may outlive a removed service. The harness continues
routing through mDNS shutdown and restart, then browses after expiry.

The `--follow-pending` scenario interrupts an update after the native
advertising proxy receives it, while the server still lists port 777.
It injects the follow policy transition with the original client left
in auto-start mode. The proxy must reject the pending update and accept
one retry. A new browse must return the same host and instance with port
888 and TXT `v=2`. A conflicting live SRV or TXT record fails the check
even if the expected record is present too. This exercises restart
timing in simulation. The Ethernet and Thread prefixes do not actually
change in this scenario.

The companion `--follow-renumber` run changes the routing manager's
favored OMR while the update is pending. It verifies that the new
/64 replaces the original in Network Data and the Ethernet prefix stays
fixed. The old SLAAC address remains assigned but deprecated. The
retried registration must contain only the new preferred address.
The decoder checks this independently on both unsolicited answers and
a later browse. This uses one simulated OpenThread instance for the
leader, client and server, with successful ND sends on an empty LAN.

The [reverse test](../tests/native_reverse.cpp) runs a DNS client and
discovery proxy in one process and a native mDNS printer publisher in
another. They exchange mDNS datagrams over a local socket. A Thread
browse checks the instance, host, port, TXT bytes, IPv6 address and
record lifetimes. The test withdraws the old name, publishes a new one,
updates the same name in place and cuts communication for 125 simulated
seconds. It checks expiry, rediscovery, proxy restart and final withdrawal.

The [reverse lifecycle test](../tests/native_lifecycle.hpp) also runs
the seven DNS operations from the wired trial against a native OpenThread
publisher. It browses and resolves desk, updates only the TXT value,
repeats both operations, renames desk to lamp and repeats them again.
After removal it waits 245 simulated seconds and requires a successful
empty browse. Closing the simulated socket during this sequence fails
the test. The [replay](../tests/native_lifecycle.py) wraps both stacks'
DNS payloads in synthetic Ethernet frames and checks the same LAN
requirements as the [wired replay](discovery-trial.md#full-reverse-discovery-replay).
It uses the final client callback time as the query deadline. The
command transcript and physical socket counters remain separate checks.

The same simulation issues four cold `_matter._tcp` service-and-host
queries without browsing first. After 1.5 seconds the publisher changes
the port and TXT while adding the first host address. In another run it
withdraws the requested instance and publishes a different instance on
the same host. Stock OpenThread returns the old port and TXT with the
new address in both cases. The split responder returns the updated
service in the first case and no service in the second. This exercises
DNS-SD only. No Matter session is established.

Both tests simulate the LAN and radio. The reverse test accepts outbound
neighbor discovery without simulating competing routers. The lwIP socket
and automatic worker have separate host tests.

The [Mac LAN publisher and Thread transcript check](discovery-trial.md#lan-publisher-to-thread-client)
cover the reverse direction. The local-only test uses actual macOS DNS-SD
registrations with a simulated OpenThread proxy. Use the separate wired
mode only on an isolated discovery bench.

## Isolated manual bench procedure

Use the isolated manual publication procedure and wait for the
Ethernet address to pass duplicate address detection. Run `lab srp on`,
then `lab srp mdns on`. Socket creation is asynchronous. Check
`lab srp status` for `mdns_lwip` with `socket=1` before testing.
Run `lab srp mdns off` to stop Ethernet discovery while retaining the
Thread server. After link or gateway address loss, wait for address
readiness again and explicitly restart mDNS. Verify that returning to a
ready state alone does not resume Ethernet advertisements. The
worker polls at 100 ms in manual mode. Measure heap and stack headroom
with registered services before expanding the experiment.

Repeat the rename with an independent Ethernet browser. Record the PTR
instance set and resolve SRV, TXT and AAAA before and after each change.
Check for stale names and ports after cache expiry. For silent loss, stop
the client without deregistering and record the last renewal, granted
lease, goodbye packets and browser removal time separately. Verify name
conflicts on the isolated link before claiming LAN discovery. Reverse
DNS-SD discovery of LAN services is compiled into `--mdns` and still
needs [physical validation](../ROADMAP.md#3-make-services-discoverable).
The manual session signals link readiness to OpenThread only after
explicit mDNS startup. Automatic routing stays disabled. See the separate
[manual application test](application.md) for UDP and TCP transit.
