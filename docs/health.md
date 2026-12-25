# Milestone 5 Health Diagnostics (`lab health`)

`lab health` prints a read-only, non-secret runtime snapshot intended for
48-hour soak and 7-day endurance runs. The collector uses fixed-size storage. The command leaves counters and
watermarks intact and never prints Thread keys, datasets,
extended addresses, RLOC16s, or IPv6 addresses.

Run `bash tests/health.sh` after setting up ESP-IDF for standalone host tests
with and without sanitizers. The full `tools/test.sh` suite also runs them.

## Output Format

The following sample is illustrative. Each line uses `<section> <key>=<value> ...` so serial logs can be ingested
directly by line-oriented parsers:

```text
health uptime_s=3661 uptime=0d01h01m01s reset=poweron reset_code=1
heap_internal free=184320 min_free=162400 largest=131072 alloc=98304 free_blocks=12 alloc_blocks=245
stack_min_bytes caller=console_repl:1944 ot_main=4816 infra=2480 tcpip=1620 sys_evt=1412 w5500_tsk=1180 esp_timer=2704
ot_buffers total=65 free=60 used=5 max_used=19 ip6_mb=1/2 6lo_tx_mb=2/3 6lo_rx_mb=0/0 mpl_mb=1/1 mle_mb=0/0 coap_mb=1/1 coap_sec_mb=0/0 app_coap_mb=0/0
ot_children role=leader active=2 restoring=1 total=3 max=10 free=7 sleepy=2 queued_msgs=5
ot_counters ip_tx_ok=120 ip_tx_err=2 ip_rx_ok=118 ip_rx_err=1 mle_attach=3 mle_part_chg=2 mle_parent_chg=1 mle_detached=1 mle_child=0 mle_router=1 mle_leader=2 mac_tx=220 mac_rx=210 mac_ack_req=180 mac_acked=170 mac_direct_exp=1 mac_indirect_exp=2 mac_cca=3 mac_abort=4 mac_busy=5 mac_dup=6 mac_fcs=7 mac_unknown=8 mac_sec=9 rcp_timeout=0 rcp_reset=0 rcp_restore=0 spinel_parse=0 sample_s=3661
```

If OpenThread cannot be sampled (for example, the OT task is wedged during an
RCP/UART fault test and the 500 ms OT lock acquisition times out), system lines
(`health`, `heap_internal`, `stack_min_bytes`) are still emitted, followed by:

```text
ot_status state=unavailable reason=lock_timeout sample_s=3661
```

and `lab_health()` returns `1` instead of `0`.

The last line repeats the header uptime as `sample_s` from the same
snapshot. The analyzer rejects mismatches, mixed legacy and marked
snapshots, and firmware identity lines inside a snapshot. Matching
markers catch a lost tail joined to another sample's head when their
uptimes differ. They cannot detect equal-uptime splices or entire missing
samples. Set `--max-gap-s` to the expected polling interval plus measured
jitter. Use `--require-sample-uptime` for new runs. Unmarked legacy logs
remain readable by default with `sample_uptime_checked=false`.

## Metrics and Endurance Guidance

### Uptime and Reset Reason (`health`)

- **`uptime_s` / `uptime`**: Monotonic 64-bit microseconds from
  `esp_timer_get_time()` converted to seconds (does not wrap at 49.7 days).
  An unexpected drop in `uptime_s` between samples indicates an unnoticed
  reboot.
- **`reset` / `reset_code`**: Boot cause from `esp_reset_reason()`.
  - Expected on manual/bench actions: `poweron`, `usb`, `jtag`, `ext`, `sw`
    (when deliberately restarted via `reset-storage`).
  - Fault indicators during unattended endurance runs: `panic`, `int_wdt`,
    `task_wdt`, `wdt`, `brownout`, `pwr_glitch`, `cpu_lockup`, `efuse`.

### Internal Heap (`heap_internal`)

Sampled via `heap_caps_get_info(..., MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT)`.

- **`free` & `alloc`**: Watch the slope over 12–48 hours after steady-state
  warmup (~30–60 min). A monotonic downward drift in `free` (or upward drift
  in `alloc`) can indicate a memory leak.
- **`min_free`**: Lifetime low-water mark since boot. Note that ESP-IDF sums
  per-region lifetime minimums across matching internal heap regions, so
  `min_free` is a conservative lower bound rather than a single instant.
- **`largest` & `free_blocks`**: Fragmentation indicators. Even if `free` stays
  healthy, a shrinking `largest` block or steadily growing `free_blocks` can
  cause lwIP, SPI Ethernet, or TLS allocations to fail late in a soak. Keep
  `largest` comfortably above maximum single allocations (e.g. >16 KB).

For a mixed four-board capture, run
`python3 tools/soak_memory.py soak private/soak --progress` after at
least 25 polls. Omit `--progress` for a completed run, use `endurance`
for the week and add `--btmf` for those firmware builds. The tool
replays the traffic, board identities and health checks first. It
requires unchanged health logs and one continuous observed segment per
board. A missing host boot ID leaves continuity inferred from telemetry.

The diagnostic skips the first 12 polls for warmup. It fits each field
against elapsed board uptime by least squares, in bytes or blocks per
hour. `median_change` compares the last 12 readings with the first 12
remaining readings. These windows overlap on short runs, as indicated
by `median_windows_overlap`. The hourly medians end at the latest poll
and count samples from zero. Check whether a decline reverses as
allocated block counts fall, and whether the largest block shrinks.
A changing lifetime minimum records a new low. Neither a fitted slope
nor a recovery establishes the cause. These diagnostics do not change
the endurance acceptance checks.

For a failed capture with a corroborated mesh timeout, add
`--progress --diagnose-loss` to the memory replay. It independently
checks boot segments with the same duration and gap limits. Each
`loss_intervals` entry includes the direction and the two health
samples around the failed round. The lists for free heap, lifetime
minimum and largest block contain bytes before and after that
five-minute interval. A short allocation between polls can escape
detection. A new lifetime minimum records a low reached somewhere
in the interval. This mode cannot supply an endurance handoff.

### Task Stack Headroom (`stack_min_bytes`)

Sampled outside the OT lock via `uxTaskGetStackHighWaterMark()` (bytes on
ESP-IDF Xtensa and RISC-V ports, where `sizeof(StackType_t) == 1`).

Each entry is labeled by its exact FreeRTOS task name:

- **`caller=<name>:<bytes>`**: The task executing `lab health` (normally
  `console_repl`, 4096 B stack).
- **`ot_main`**: OpenThread main loop (`CONFIG_OPENTHREAD_TASK_NAME`, 8192 B).
- **`infra`**: Shared routing worker (`main/infra.c`, 5120 B). It can be
  `inactive` until manual publication or automatic routing starts.
- **`tcpip`**: lwIP TCP/IP thread (`TCPIP_THREAD_NAME`, `"tcpip"` in IDF 6.2,
  3072 B). Runs the forwarding hooks and ND address management.
- **`sys_evt`**: Default ESP event loop (`2304 B`). Handles Ethernet up/down.
- **`ch390_tsk`** is the MP10 Ethernet MAC receive task.
- **`w5500_tsk`**: W5500 Ethernet MAC RX task. W5500 boards only.
- **`emac_rx`**: Internal EMAC receive task (4096 B). P4 only.
- **`usb_events`**: USB host library event task (4096 B). P4 only.
- **`USB-CDC`**: CDC-ACM class driver task (4096 B). P4 only.
- **`esp_timer`**: High-resolution timer callback task (`3584 B`).

#### Board profiles

The watchlist is selected at compile time. Field order is fixed per profile:

| Profile | Selected by | Board-specific entries |
| --- | --- | --- |
| MP10 | `CONFIG_ETHERNET_SPI_DEV0_CH390` | `ch390_tsk` |
| C3, S3, Waveshare | `CONFIG_ETHERNET_SPI_DEV0_W5500` | `w5500_tsk` |
| P4 with IP101 and USB Spinel | `CONFIG_ETHERNET_INTERNAL_SUPPORT`, `CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM` | `emac_rx`, `usb_events`, `USB-CDC` |

A P4 line looks like this:

```text
stack_min_bytes caller=console_repl:1944 ot_main=4816 infra=2480 tcpip=1620 sys_evt=1412 emac_rx=3100 usb_events=2900 USB-CDC=2200 esp_timer=2704
```

The P4 names are the literals in the pinned sources:

- `emac_rx` comes from `esp_eth_mac_esp.c` in ESP-IDF. The IP101 PHY driver
  and `ethernet_init` create no task, so the MAC task is the only
  Ethernet driver stack to watch.
- `usb_events` comes from `usb_rcp_start()` in `esp_thread_usb_rcp`. It
  runs `usb_host_lib_handle_events()` and parks in `usb_rcp_halt()` after
  a fatal host error, so it stays present.
- `USB-CDC` comes from `cdc_acm_host_install()` in `usb_host_cdc_acm`. It
  is deleted only by `cdc_acm_host_uninstall()`, which the firmware never
  calls, or when installation fails, which aborts the boot.

The USB host library itself creates no task. All three entries read
`inactive` until `ethernet_init_all()` and `usb_rcp_start()` have run.
A wedged radio owner shows as `ot_status state=unavailable` while these
stacks remain readable.

Watchpoints for endurance runs:

- Treat any task below ~512 B `min_free_bytes` as high risk (especially `tcpip`,
  `sys_evt`, and `ot_main` during fault recovery bursts).
- Compare headroom before and after fault injections (cable pull, RCP reset,
  leader election, Matter/SRP bursts), since stack watermarks only drop when
  the deepest call path executes.

### OpenThread Message Buffers (`ot_buffers`)

Sampled via `otMessageGetBufferInfo()` under a single short OT lock window
(in-memory copy only; zero formatting or I/O while locked).

- **`total`, `free`, `used`, `max_used`**: Default pool is 65 buffers
  (`CONFIG_OPENTHREAD_NUM_MESSAGE_BUFFERS`). If `max_used` approaches `total`,
  or `used` climbs monotonically across hours without returning to baseline,
  suspect a queue stall or indirect-message buildup.
- **`*_mb=msgs/bufs`**: Per-queue message and buffer counts (`ip6`, `6lo_tx`,
  `6lo_rx`, `mpl`, `mle`, `coap`, `coap_sec`, `app_coap`). If `used` exceeds
  the sum of queued buffers, remaining buffers are held outside those queues
  (e.g. active child indirect frames or in-flight/SRP/DNS messages).

### Thread Child Capacity (`ot_children`)

Sampled via `otThreadGetMaxAllowedChildren()` and `otThreadGetChildInfoByIndex()`.

- **`role`**: Current Thread role (`disabled`, `detached`, `child`, `router`,
  `leader`). Child slots are only occupied in `router` or `leader` role.
- **`active`, `restoring`, `total`, `max`, `free`**: Default `max` is 10
  (`CONFIG_OPENTHREAD_MLE_MAX_CHILDREN`). Persistent `restoring > 0` indicates
  children that have not finished re-attaching after a router restart. Keep
  headroom (`free > 0`) for Matter/end-device growth.
- **`sleepy` & `queued_msgs`**: Sleepy end devices (SEDs) and indirect frames
  currently queued for them. Sustained `queued_msgs` growth correlates with
  `ot_buffers` pressure and sleepy poll/link issues.

### Thread Packet and Stability Counters (`ot_counters`)

Sampled via `otThreadGetIp6Counters()` and `otThreadGetMleCounters()`.

- **`ip_tx_ok`, `ip_tx_err`, `ip_rx_ok`, `ip_rx_err`**: Mesh-side IPv6
  transmit/receive success and failure totals since boot. Track deltas between
  samples alongside `lab stats` (`requests`, `replies`, `denied`) and `ND`
  counters to quantify packet loss.
- **`mle_attach`, `mle_part_chg`, `mle_parent_chg`, `mle_detached`,
  `mle_child`, `mle_router`, `mle_leader`**: Role and topology churn counters.
  Steady growth during quiet periods indicates RF instability, RCP resets, or
  partition flapping.

The host copies MAC counters with `otLinkGetCounters()` under the same
OpenThread lock. This adds no radio transactions. A missing counter
block prints `mac_counters=unavailable`.

- `mac_tx` and `mac_rx` count transmitted and received frames. Subtract
  the change in `mac_acked` from the change in `mac_ack_req` to see how
  many requested acknowledgments were missing. Busy channels and aborted
  transmissions can contribute to this difference.
- `mac_direct_exp` and `mac_indirect_exp` count exhausted retry budgets.
  Radios can retry internally without incrementing the host's retry
  counter, so the snapshot omits that counter.
- `mac_cca`, `mac_abort` and `mac_busy` track channel assessment failures,
  aborts and busy channels. These categories can overlap. `mac_dup` and
  `mac_fcs` count duplicates and frame check failures visible to the host.
- `mac_unknown` counts received frames from unknown neighbors and
  `mac_sec` counts receive security errors. Both are host MAC counters.
  A change can involve unrelated frames during the interval. Neither
  counter identifies a particular packet. Fleet replay checks the two
  fields against the selected ELF and preserves older logs without them.
  Allow at least 1,536 bytes including CRLF for a full counter line.
  A radio can discard corrupt frames before the host sees them.

### Receive errors across failover

Use the [four-board checklist](four-board-failover-checklist.md) with
the selected firmware ELFs. A populated MAC sample must match the
image's counter layout. An explicit unavailable reading supplies no
delta. A wrong layout at the opening check stops the planned handoff,
cable or cold-start collector before it signals readiness or acts.

| Trial | Report field | Observation window |
| --- | --- | --- |
| Planned handoff | `radio_health[board].pass_mac_errors` and `gap_mac_errors` | Each pass and each gap separately |
| Cable loss | `console.boards[board].mac_errors` | Opening to closing poll on each gateway |
| Leader power loss | `errors.cut_mac` | Survivor before the cut through promotion and stable traffic |
| Power return | `errors.return_mac` | Survivor's closing cut poll through the gap and both return polls |
| Cold start, UART or USB recovery | `probe_traffic.mac` | Ready to final poll on the recovered host |

The power matrix omits unobserved MAC totals. The returning leader
has no same-boot baseline during the cut. Never subtract a counter
on its previous boot. For handoffs and cable loss a null delta also
means no usable measurement. Compare interval changes with the
independent tap, console and peer evidence before attributing loss.

On 24 December, offline replay against each retained fleet (`f9d7002`
and `1ab817e`) passed 48 planned handoffs, four restorations, 24 leader
power cycles, four cold starts and six UART recoveries. Injected receive
errors stayed in the correct pass or gap on the newer images. The older
images left the extra counts unavailable. The separately rebuilt P4 USB
recovery profile passed simulated idle and active recovery. These tests
verify the reports. The installed boards lack the extra counters, so
the replay cannot explain the physical soak's missed mesh reply.

### Local route advertisements

In automatic mode, `lab status` reports multicast Router Advertisements
to all nodes carrying a /64 Route Information Option (RIO). The
`rio64_positive` and `rio64_zero` counters advance on successful local
lwIP output, once per advertisement per lifetime class. A single
renumbering packet can increment both. These cover all advertised /64s,
including old prefixes, and do not identify the current OMR.
`rejected` counts packets refused before dispatch due to stale state,
allocation or enqueue failure, or a positive route during manager
shutdown. `failed` counts queued packets that later failed the link,
session or [route readiness check](../FAILOVER-PLAN.md#delayed-advertisements-during-recovery)
or local output. Each failure counts
once even for mixed lifetimes.

`soak_report.py` reports `rio64_delta` between the first and last status
polls, including any advertisements during the health queries. A null
value means no counters were recorded for that board. A partial series
or a counter decrease invalidates the comparison. An increase in zero
lifetimes warrants checking the packet capture for the affected prefix.
Local output cannot prove reception. Compare the
[sampled host table](../FAILOVER-PLAN.md) with the capture before
attributing a gateway change to withdrawal or expiry.

### Neighbor Discovery during endurance

`soak_report.py` reports `neighbor_discovery` by board. The changes in
`sent`, `received` and `dropped` span the first opening status poll to
the last closing poll. The first two measure successful local output
and messages passed to the routing manager. A drop can occur locally
before transmission. Neither direction identifies a particular peer
or message type. A null entry means the series was unavailable.

`sent_quiet_intervals` and `received_quiet_intervals` count intervals
between consecutive closing polls with no increase. The first opening
poll is excluded from this comparison. Inactive routers can legitimately
be quiet. Inspect the tap for advertisements and test the alternate
gateway before concluding it can take over.

Paired soak and endurance replay requires unchanged coverage of each
ND and RIO counter series and rejects decreases across the gap. Boot,
panic and fatal UART messages invalidate the run from its first status
poll through the end of the log, including after the last closing poll.
A UART failure can disable forwarding before the restart banner appears.
The same checks apply before the first follow-up poll in a paired run.
Standalone runs can still begin with a boot preamble.

### Local mesh echo observations

`echo32_req` and `echo32_reply` count unicast ICMPv6 echo requests and
replies with code zero and exactly 32 payload bytes observed by the
local OpenThread receive handler since boot. The handler runs after
checksum verification and normal request processing. It leaves echo
mode unchanged and stores no addresses, ICMP identifiers or payloads. A missing
field pair means the observer was unavailable or the image predates it.

For each slow or missing probe, `interval_mesh` compares the commands
sent and replies received by the CLI with the destination's request
count and the sender's reply count. A normal five-minute interval has
ten probes in each direction. For example, ten requests and nine replies
at the callbacks warrant checking the return path. Ten replies with only
nine CLI successes warrant checking late delivery and CLI matching.
These counts include unrelated unicast echoes of the same size.
Processing errors can prevent callbacks and late packets can cross
sample boundaries. Use a packet capture to locate an individual loss.

#### Local echo reply outcomes

BTMF builds generate an instrumented copy of the pinned OpenThread
ICMP handler in the build directory. The SDK stays unchanged. For
each validated unicast code-zero echo request with 32 payload bytes,
the handler records its result before returning to the dispatcher.
The 52-byte history stays under the OpenThread lock. Health copies
it under that lock and prints it after release.

Keep both fields after `router_log`. The cumulative `echo32_attempts`
counts matching requests. `echo32_outcomes` is `-` when empty, otherwise
it holds the last 16 entries, oldest first. Each entry contains four
lowercase hex digits for the sequence followed by one result letter.

| Letter | Local result |
| --- | --- |
| s | OpenThread skipped automatic handling. The host stack may still reply |
| a | Reply allocation failed |
| p | Reply preparation failed |
| f | IPv6 submission returned an error |
| q | IPv6 accepted the reply into its local queue |

A queued reply can still fail on the radio. The history contains no
peer identity. The timeout report correlates sequences across the
affected and following poll with boot continuity checks. Duplicate
matches or contradictory callbacks make `reply_submission` ambiguous.
Missing coverage or legacy images leave it unknown. Preparation and
submission errors bypass the normal request callback. For those cases
the report requires the entire interval in order and successful
neighboring probes. A confirmed local failure or ambiguous submission
rules out a retry match for that probe. Raw interval expiration counts
remain available.

The pinned ESP-IDF netif glue selects `RLOC_ALOC_ONLY`. OpenThread
handles locator addresses and can pass a request for a non-locator
address to the host. The report's `target_iid` classifies the destination
using OpenThread's locator bit pattern without disclosing the address.
An `s` with a matching request callback is compatible with a later
reply at the sender. If the reply is absent, a matching destination
retry expiration remains possible. The skip alone establishes neither
host submission nor radio transmission.

Run `OT_NEXUS_SEED=1 build-ot-return/openbr-echo-metrics --host-echo`
after building the Nexus tests. Seeds 1–100 passed with and without
TREL. Each run used the firmware's generated ICMP handler. It logged
`s` for a mesh-local EID both when the host callback stayed silent
and when a stub sent a reply through OpenThread at 250 ms. Only the
latter reached the sender. A router locator produced `q`, no host
request callback and a successful automatic reply. The stub bypasses
lwIP and the ESP queues. A separate synthetic replay against retained
fleet `344a4d6` accepted a late reply with `s` and checked the missing
reply case with and without a direct expiration.

Both physical timeout destinations were non-locators. This held for
all 11,960 mesh commands in the first 1,160 and 4,820 rounds of the
22 and 23 December captures. Neither installed image history can
establish what happened to the missing replies.

Run `python3 -B tests/timed_fleet.py --local-builds` to check the four
incremental BTMF images and replay synthetic 48-hour and seven-day traces. This
exercise does not qualify a clean build or a physical endurance run.

#### Distinguishing a rejected host reply from a late one

The [lwIP echo test](../tests/host_echo_lwip.py) uses Nexus for
OpenThread and the pinned lwIP IPv6 and ICMPv6 input paths, including
OpenBR's local destination hook. The same lwIP interface stays up
throughout each trial. The adapter checks the addresses, checksum,
identifier, sequence and payload even when the output callback returns
`ERR_MEM`. The pinned ICMPv6 responder consumes the request in both
cases. Success from `ip6_input` alone does not establish output.

Six consecutive commands start 30 simulated seconds apart. The first
five target a mesh-local EID. The host processes each request 250 ms
after the ping starts. The final command targets a router locator.
Each command has a one-second deadline. The table covers 100 seeds with
TREL and 100 without. Times are measured from ping start to the sender's
OpenThread reply callback.

| Step | Host output | OpenThread result | On time | Callback range (ms) |
| --- | --- | --- | ---: | ---: |
| Baseline | Accepted | s | 200/200 | 250–252 |
| Reject | Driver returns ERR_MEM | s | 0/200 | Absent |
| Recover | Accepted | s | 200/200 | 250–252 |
| Delay | Accepted, held 950 ms | s | 0/200 | 1,200–1,202 |
| Recover again | Accepted | s | 200/200 | 250–252 |
| Locator | Host bypassed | q | 200/200 | 0–4 |

The same `relative_delay` function used by the physical soak report
returned no estimate for the missing reply. For the delayed reply it
estimated 947.0–953.5 ms of excess return time with a median of 950 ms
in each profile. The test requires an estimate within 10 ms of the
injected hold. It uses shared virtual time and does not measure drift
between physical boards.

After building both Nexus targets, run the following commands.

```sh
python3 tests/host_echo_lwip.py build-ot-return --seeds 100
python3 tests/host_echo_lwip.py build-ot-radio --seeds 100
```

The test injects refusal at lwIP output and holds the lwIP-generated
reply for 950 ms before calling `otIp6Send`. Nexus advances the clock
with lwIP timers disabled. The test does not run the ESP task scheduler,
fill the device transmit queue or reproduce the cause of either
physical timeout. A future bench capture needs host output and queue
observations to distinguish rejection from loss after submission.

#### ESP transmit queue and missed wakeups

The [queue test](../tests/esp_echo_queue.py) compiles the pinned
`openthread_netif_transmit`, `notify_packets_pending` and
`process_thread_transmit` functions from ESP-IDF. The [build rule](../tests/esp_echo_queue.cmake)
checks the source digest and the firmware's ten-entry queue setting.
The [host adapter](../tests/esp_echo_queue.c) substitutes single-threaded
queue, lock and eventfd operations. OpenThread allocates, copies, frees
and submits real messages. The lwIP responder supplies the reply bytes.
The test bypasses the ESP driver wrapper and calls the transmit function
directly after capturing each reply.

In `--queue-echo` one eventfd write fails **after** the reply enters
the queue. The SDK returns an error and leaves that message queued.
With no intervening traffic, the next probe 30 seconds later triggers
a successful write. The queue drains both replies. In all 200 runs
the old sequence appeared in the sender's history 30,250–30,252 ms
after its original command started. The CLI credited only the new
sequence. The following mesh-local ping and locator control succeeded.

Three separate saturation controls defer queue service while Nexus
continues processing Thread traffic. Twelve probes start 1.3 seconds
apart. The SDK retains ten replies and frees the next two when enqueue
fails. Those two attempts do not reach the notification step. The
first service opportunity is at 15.6 seconds.

| Mode | Successful writes | Result when service resumes |
| --- | ---: | --- |
| `--coalesced-queue` | 10 | A single eventfd read drains the queue |
| `--pending-queue` | 1, on the tenth reply | The single pending wake also suffices |
| `--full-queue` | 0 | All ten remain queued for another second, then the test injects a wake |

Each row passed 100 seeds with TREL and 100 without. In all 600 runs,
the sender observed all ten retained sequences exactly once after
drain, neither rejected sequence and no CLI credit for the late
replies. A fresh ping then succeeded. The zero-write control needed
external intervention. It provides no evidence of autonomous recovery.

The pinned VFS implementation normally accepts an eight-byte task
write to a valid eventfd. Queue saturation alone does not explain a
failed write. These failures are injected. The tests do not model
ESP scheduling or establish why the physical probes timed out. On
hardware, distinguish admission, notification, dequeue and the return
from `otIp6Send` before attributing a timeout to a missed wake.

After building both Nexus profiles, reproduce the full comparison with

```sh
python3 tests/esp_echo_queue.py build-ot-return --seeds 100
python3 tests/esp_echo_queue.py build-ot-radio --seeds 100
```

#### Reading the host echo queue on a candidate

On BTMF images built with queue instrumentation, run `lab echoqueue`
on the **replying** board. Save the single line beginning with
`echo_queue total=` separately from the normal health capture. Read it
before a trial and promptly after a timeout. The command takes a
snapshot without clearing it. Standard health polls do not collect
this line. Legacy images lack the command.

```sh
python3 -B tools/echo_queue.py < private/echo-queue-line.txt
```

The firmware records direct IPv6 unicast ICMPv6 echo replies with
code zero and 32 data bytes at the ESP Thread netif. The filter checks
header shape and length. It does not recompute checksums or parse
extension headers. The ring stores no addresses or packet contents.
Each entry contains four hex digits of sequence, eight of boot-relative
milliseconds modulo 2³² and a stage letter. The most recent 32 events
appear oldest first. The total saturates at 2³²−1 and the ring keeps
advancing. Readings from different boots cannot be combined.

| Stage | What the SDK observed |
| --- | --- |
| `u` | The transmit queue was unavailable |
| `a` | OpenThread message allocation failed |
| `p` | Copying the reply into the message failed |
| `f` | The queue was full and the new message was freed |
| `w` | The queue took ownership but the notification failed |
| `e` | The queue took ownership and the notification succeeded |
| `q` | After dequeue, `otIp6Send` accepted the message |
| `d` | After dequeue, OpenThread returned `OT_ERROR_DROP` |
| `x` | After dequeue, OpenThread returned another error |

For one retained `e → q` or `w → q` pair the decoder reports
`submission_ms` from the end of the notification attempt to the return
from `otIp6Send`. It excludes the initial task lock wait, lwIP processing
and subsequent radio delivery. A missing or repeated stage, a reversed
pair or a measured interval of at least 2³¹ ms leaves the estimate null.
The calculation assumes no unseen clock periods. A lone admission
cannot establish a stall. A failed attempt to signal remaining work
after a dequeue error does not produce a new admission event.

Check boot continuity, the command sequence and both boards' callback
histories before interpreting the result. Other senders can reuse a
sequence. A queued reply is no proof of delivery. The independent
OpenThread handler's `s` result is compatible with all host stages.

The Nexus queue trials use the same generated SDK hooks, firmware
ring and decoder. They check the original order and simulated clock
of every event. The single missed notification gave `w → q` at
30,000 ms in all 200 trials. All 600 saturation trials recorded two
`f` events and no submission for either rejected sequence. Separate
host fault injection exercised all nine stages, including a failed
drain notification. These tests do not establish physical timing or
stack headroom on a board.

#### Collecting queue records on future soaks

Use [QueueSampler](../tools/soak_capture.py) inside the existing serial
owner on a BTMF run. Construct one sampler per board from its retained
ELF before starting the clock. Use the same verified fleet for replay.
The owner still checks board identity, network membership and route
state around each sample. Keep the serial read bounded and use the
existing 30-second slots. Do not open a second console.

```python
from fleet_endurance import build_directory
from soak_capture import QueueSampler

image = fleet_root / build_directory(board, btmf=True) / "open_br_ping.elf"
sampler = QueueSampler(board, image.read_bytes())

# In every poll, including the opening and closing polls
opening = checked_status(board)
health = sampler.poll(opening, lambda command, delay: get(board, command, delay))
closing = checked_status(board)
if sampler.error:
    record_diagnostic_error(board, index, sampler.error)
```

Here `checked_status`, `get` and `record_diagnostic_error` are callbacks
provided by the collector. Save opening, health and closing in order.
Keep diagnostic errors outside the qualification timeline. The sampler
checks the opening ELF hash before reading health. Only MP10 and P4
images with both command and response markers get one additional
`lab echoqueue` request with a 200 ms read delay. A malformed or missing
reply leaves health unchanged. Flag that board's queue series as
incomplete for the run. Never retry it against a later poll. A health
read exception still propagates. The separate handoff and power
procedures keep their existing six-section health format.

#### Correlating queue snapshots with a mesh timeout offline

Keep the original soak directory and console transcripts immutable.
Use a separate private working copy of the complete run. The optional
queue analysis needs a snapshot from **every** health poll on each
instrumented gateway, including the opening poll. Two isolated readings
can be decoded individually with `tools/echo_queue.py` but cannot supply
this history. Standard soak logs remain usable without queue evidence.

For a gateway with a complete, independently recorded series, use
the poll order in the original transcript to place each raw
`echo_queue total=...` line directly after the matching `ot_counters`
line in the copy of `mp10.log` or `p4.log`. The reading must have been
taken immediately after health and before the closing status on that
same board. Include only the response line. Keep the other records
unchanged. Never fill a missing poll by repeating a previous reading
or assigning an untimed snapshot to the nearest timeout.

```sh
python3 -B tools/soak_echo.py soak private/soak-queue-copy --btmf \
    --build-root "$RETAINED_FLEET"
```

Use the matching retained fleet directory containing the board builds.
The replay checks the BTMF image markers and boot identity. Missing,
duplicate or misplaced reports in a recorded series, decreasing totals,
altered retained entries and inconsistent event clocks invalidate replay.
Ticks can wrap. The upper bound allows two seconds for whole-second
uptime and snapshot timing. More than 32 new entries, a saturated total
or a sampling gap leave the affected interval unknown.

Check `queue_available` per gateway first. For each timeout, `host_queue`
uses the replying board's interval and the following one. A match needs
an inferred sequence, a non-locator target, a timed request callback,
OpenThread outcome `skipped` and an unambiguous stage history. For
example, `stages="wq"` means the initial wake failed and OpenThread
later accepted the reply. Only a successful submission supplies
`submission_ms`. A null `host_queue` cannot establish where a packet
was lost.

When the sender observed a reply, attribution also requires bracketed
callback timing. The last queue event must occur within
`reply_offset_ms - request_offset_ms + 3300` milliseconds of the
receiver's request callback. The allowance covers the neighboring
successful ping and clock uncertainty. This is a consistency check
across two local clocks. It cannot measure one-way transit time.
With queue coverage, a reply-side `retry_pattern` requires a successful
submission in the timeout interval itself. The interval's MAC counters
remain aggregate evidence. When the firmware records OpenThread outcomes,
incomplete outcome history also suppresses retry attribution. Older
images without this feature retain the original counter comparison.
This diagnostic cannot turn a failed probe
into an endurance pass.

#### Router neighbor history

The FTD host registers one OpenThread neighbor table callback under
the OT lock before normal operation. The pinned host port has no other
owner of this single callback slot. A later registration replaces it.
The callback copies router additions and removals into a 44-byte ring
and ignores child events. It does no logging or neighbor queries during
the update. Health copies the ring under the same lock and formats it
after release. These records do not capture link quality or next hops.

Keep the complete `ot_counters` line, including `router_events` and
`router_log` between `reply_ms` and `sample_s`. Allow at least 1,536
bytes for this line. The unsigned event count starts at zero. The log
is `-` when empty. Otherwise it concatenates up to eight entries in
arrival order. Each entry has a sign (`+` for addition or `-` for removal),
two lowercase hex digits for the temporary Thread router ID and eight
for the local millisecond tick. Router IDs can be reassigned. Do not
use a router ID as a permanent device identity.

`tools/soak_echo.py` reports `peer_router_events` for each timeout,
filtered to the opposite gateway's stable sampled router ID. Times
are offsets from the opening poll's whole-second uptime on that board.
They are approximate and clocks on different boards have independent
origins. An empty list means no matching change was observed. Null
indicates missing boot or history evidence, an unstable peer ID,
overwritten entries or unusable timing. More than eight events between
polls prevents a complete comparison. Replay checks the retained
entries across polls and rejects missing fields on a capable image.

On 24 December both Nexus builds repeated the 100-seed
[four-router trial](#direct-radio-link-recovery-with-four-routers).
In seed 23 B recorded A's removal 44,784 ms before B started the
missed probe and addition 43 ms after it started. A recorded no
router changes during observation. The next round passed. These
are simulator timings. The active lab images had no such fields in
either physical timeout interval. On the next attended hardware trial,
check the console stack watermark and full line capture with both
echo histories and the router ring populated.

#### Match echo sequences across polls

The candidate appends `req_seq` and `reply_seq` to the same
`ot_counters` line before `sample_s`. Each field lists the last 16
local observations in arrival order, oldest first, with four lowercase
hex digits per sequence and `-` for an empty history. The corresponding
`req_ms` and `reply_ms` fields store eight lowercase hex digits per
callback from the local 32-bit OpenThread millisecond clock, in the
same order. An empty clock history also reads `-`. Each history
snapshot uses 64 bytes for sequences and 128 for timestamps. Health
copies it under the OpenThread lock and formats it after releasing
the lock. Older images may supply sequences alone or neither pair.
Allow more than 1 KiB per counters line in external readers. Check
the console stack watermark with full histories on the next attended
hardware trial.

Run `python3 tools/soak_echo.py soak private/soak --btmf` against the
retained builds. Omit `--btmf` for baseline builds. The diagnostic uses
closed poll intervals and checks the firmware hashes, image markers
and boot IDs. It infers a timed-out sequence only when successful CLI
replies bracket the gap and agree across 16-bit wraparound.

For each timeout, compare the destination's request and the sender's
reply. A single matching callback in the timeout interval gives
`current`, and one in the next interval gives `following`. A second
match makes the result ambiguous. Wait for another poll if either
result is pending. More than 16 arrivals between polls can overwrite
evidence. A counter reset, sampling gap or missing boot evidence
also prevents a reliable comparison.

In the [synthetic replay](../tests/soak_echo.py), two consecutive
polls each added ten requests. Replacing sequence 9 with 42 left the
totals unchanged but produced `not_observed`. Swapping the arrival
order of 9 and 10 across the boundary produced `following`. Including
9 in both intervals produced `ambiguous`.

#### Compare retry exhaustion with the missing callback

`direct_expirations` gives the change in `mac_direct_exp` on each
gateway during `sample_bounds`. Zero means no direct retry budget
expired. A null value means the interval lacks valid MAC counters or a
confirmed boot identity. Multiple timeouts in one interval share these
counts. Never add them together.

`mac_context.current` and `mac_context.following` cover the same two
intervals as the callback search. Each gateway reports direct retry
expirations, unknown-neighbor errors and receive security errors when
available. A null following window means the next poll has yet to
close. A null board means missing counters or unconfirmed boot identity.
Older MAC records can lack individual fields. The following interval
does not contribute to `retry_pattern`. In a synthetic replay, one
expiration, three unknown-neighbor errors and two security errors on
P4 in that interval left the original timeout unclassified.

`callback_gap` checks for a missing request or reply independently of
the MAC counters. It requires the same stream totals and sequence
checks as `retry_pattern`. A missing request also implies no observed
reply. A missing reply requires a request in the current interval.
`no_direct_expirations` is true for two verified zero deltas, false
if both are available and at least one is positive, and null if either
is unavailable. Successful retries can occur without any expiration.

A synthetic 48-hour replay against retained fleet `a4313ea` identified
a missing reply with zero expirations. Changing one adjacent request
sequence without changing totals removed the classification. Both
historical hardware timeouts returned null for both fields.

`retry_pattern` requires one timeout across both directions, matching
stream totals and the expected ordered sequences in the affected
stream, including across 16-bit wrap. The next poll must be complete.

| Pattern | Request at destination | Reply at sender | Single direct expiration |
| --- | --- | --- | --- |
| `request` | Absent | Absent | Sender |
| `reply` | In the timeout interval | Absent | Destination |

Other combinations leave the pattern null. Other traffic can exhaust
retries and unrelated echoes can reuse sequence numbers. Even a match
cannot identify the packet that exhausted its retries. A timeout still
fails acceptance.

On 24 December the [48-hour synthetic replay](../tests/timed_fleet.py)
tested P4 sending to MP10 across a clock wrap with retained fleets
`f9d7002` and `1ab817e`. The request-loss case matched P4's expiration.
The reply-loss case matched MP10's. A reply delayed by 1,200 ms
produced no pattern. Both physical timeouts remained unclassified
because their captures lack MAC and callback histories.

In a second synthetic case both directions timed out in round 14
using the same sequence. P4 missed the MP10 request. MP10 observed
the P4 request, but P4 missed the reply. Replay of both retained fleets
kept the request histories separate and left both delay estimates
and retry classifications unset. One MP10 transmit expiration in
that interval could correspond to either missing callback.

#### Check retained histories across recovery and endurance polls

Fleet health, guarded power cuts, cold-start trials and handoff replay
check the history fields against the selected ELF. Keep the entire
`ot_counters` line even when both rings are empty. A sequence-only
capture can still match a sequence-only image. Dropping both timing
fields from every poll of a timed image fails the check.

Within a boot, each pair of samples must preserve the sequences and
ticks still present after new arrivals. At ten arrivals per poll, six
of the previous sixteen entries remain. Sixteen or more new arrivals
leave no retained entries to compare. A cold start begins a new history.
The surviving gateway keeps its history through promotion and the
other gateway's return.

Rehearse a timed candidate offline from the updated tools checkout.
Use a previously verified fleet and its independently retained digest.

```sh
python3 tests/timed_fleet.py --fleet "$BUILD_ROOT" --report-sha256 "$EXPECTED_REPORT_SHA256"
```

The standalone fixture generates 577 polls per board and 5,760 rounds in temporary
files. It crosses the 32-bit millisecond wrap, removes all timestamps
from one gateway, and independently alters a retained timestamp.
A separate case injects a CLI timeout with a late reply. The test
requires normal acceptance to fail before measuring the delay.

The paired fixture carries boot IDs, forwarding counters, mesh sequences
and echo histories across a 44-second gap into 2,017 polls per board
and 20,160 additional rounds. It uses the same four ELF identities in
both stages. Boot-aware replay checks both stages and the handoff.
On 25 December retained candidate `a261523` passed this simulation with
51,840 mesh and 103,680 wired replies across the pair. These generated
captures give no physical soak credit.

#### Estimate extra delay after request reception

For a timeout with both callbacks, `timing.return_excess_ms` estimates
how much later the sender received the reply than expected from the
destination's request timestamp. The previous and next successful
probes define the reference. On each clock, subtract the previous
tick from the middle tick (offset) and the next tick (span), allowing
32-bit wrap. Subtract the request offset scaled by the reply span
divided by the request span from the reply offset. This cancels
independent clock origins and constant clock rate differences.

The diagnostic leaves `timing` null without unique ordered observations
of all three sequences on both devices, including when a neighboring
probe failed. It also skips an estimate if the reply appears in an
earlier poll than the request. New ticks must fit their local uptime
interval with two seconds of tolerance for whole-second timestamps
and collection time. Retained records must keep their original ticks.
Both successful reference callbacks must first appear in the health
interval covering their respective probe rounds. Their 30-second slots
start 60 seconds apart, so the replay allows 28 to 92 seconds between
reference callbacks on each clock, including two seconds of tolerance.
The spans must agree within 3.3 seconds (one CLI collection wait plus
the same tolerance). A failed timing check preserves the raw callback
observations and leaves the delay estimate unavailable.
A large positive residual points to extra time between the callbacks.
A near-zero value can occur when a delayed request gets a prompt reply.
Neither result measures absolute one-way latency. Unrelated echoes can
reuse a sequence, and variation in the reference replies can bias the
estimate. The zero-loss requirement still applies.

On 24 December the [offline replay](../tests/echo_timing.py) used
100 Nexus seeds per build in both directions. For each trace it
shifted the clocks, crossed a millisecond counter wrap and applied
0 or ±100 ppm to the reply clock. In each build, 600 estimates per
case ranged from −2.2 to 3.1 ms with a 1,200 ms request delay and
1,198.5 to 1,203.0 ms with a 1,200 ms reply delay. The clock variants
reuse the same simulated packets. All four Backbone TMF builds
contained the timing fields. The active lab images lack them, so this
test cannot locate the delay or loss in round 2762.

#### Distinguishing a timeout from a missing packet

On 24 December, the [Nexus echo test](../tests/echo_metrics.cpp) ran
100 seeds per build with the pinned OpenThread ping sender. Both
builds used only the simulated 802.15.4 link for fault injection.
The test disables TREL at runtime when compiled in. Every five-minute
interval contained ten 32-byte probes per direction, one pair every
30 seconds. The hook dropped or delayed ACK-requested data frames
in one direction for one probe, including retries. Each case ran with
either endpoint as sender. All ten reverse probes and the subsequent
healthy probes succeeded.

| Condition in the affected direction | Ping sender successes | Destination request callbacks | Sender reply callbacks |
| --- | ---: | ---: | ---: |
| Drop request | 9 | 9 | 9 |
| Drop reply | 9 | 10 | 9 |
| Delay request by 1.2 s | 9 | 10 | 10 |
| Delay reply by 1.2 s | 9 | 10 | 10 |

The one-second timeout expired in all four cases. At 1.05 seconds
the delayed request had reached neither callback and the delayed
reply had reached only the request callback. By 1.5 seconds both
callbacks had run in each delay case. A sample boundary between those
times can make delay look like loss. Inspect the following interval
as well. In a separate stress case a new ping started at 1.05 seconds
with its own reply suppressed. The old reply incremented the local
counter while the new ping was active. The reply ring retained the old
sequence while the destination recorded the new request sequence.
Neither ping received credit.

Run `tools/test-return-path.sh` and `tools/test-return-path.sh --radio-only`
in the pinned environment. Each includes five echo seeds. To repeat the
full fault sweep after building, run the following in Bash.

```sh
for build in build-ot-return build-ot-radio; do
    for seed in {1..100}; do
        OT_NEXUS_SEED="$seed" "$build/openbr-echo-metrics" --loss >"$build/echo-loss.log" || exit 1
        python3 tests/echo_timing.py "$build/echo-loss.log" || exit 1
    done
done
```

The simulation has two nodes and no simultaneous wired traffic.
The two physical soak timeouts occurred on older images without
these callbacks. Their cause remains unknown.

#### Direct radio link recovery with four routers

On 24 December the [Nexus radio trial](../tests/echo_edge.hpp) kept
four Thread routers powered in one partition. A and B started ten units
apart. X and Y stayed within six units of both. After B received the
second request from A, the simulation reduced the transmit range of
A, B or both from twelve to six units. This also affects radio ACKs.
The control kept the original range. TREL was disabled, the radios
used the ideal disc model and there was no LAN traffic.

Each 30-second round sent a 32-byte ping from A and another from B
1.5 seconds later. The CLI deadline was one second. The test checked
the sequence and local request and reply callbacks over 1.5 seconds
per ping. The table covers seven rounds starting with the triggering
probe, 1,400 probes per row across 100 seeds per build. The two
builds agreed. The control delivered all 3,000 probes over 15 rounds.

| Range reduced | Request absent | Request seen, reply absent | Successful probes with a retry expiration | First round after last miss, seconds from trigger round |
| --- | ---: | ---: | ---: | ---: |
| A | 208 | 223 | 230 | 90–180 |
| B | 212 | 314 | 130 | 90–180 |
| Both | 567 | 100 | 0 | 90–120 |

By the last restricted round all seeds delivered both probes with
relay next hops selected at both endpoints. The retry column counts
successful probes with at least one direct retry expiration at either
endpoint in the observation window. An expiration alone cannot tell
whether an echo was lost. Next hops are routing table samples before
each probe and do not trace individual frames.

At the start of round 8, 210 seconds after the trigger round began,
one arm restored radio range and the other kept the restriction.
The [paired test](../tests/echo_edge.py) required identical observations
through round 7. The restricted arm returned all 4,200 subsequent
probes across the three scenarios. Restoration returned 4,199 of
4,200. Both directions used direct next hops again by round 14 in
every restored trial.

In seed 23 after restoring A, B selected Y and reported no direct
link to A. A reported an established link and selected B directly.
A received B's request at 3 ms. B recorded one unknown-neighbor error,
no reply callback and no receive security error. Neither endpoint
reported retry exhaustion. Leaving the restriction in place yielded
a 5 ms reply with Y selected at both ends. Both restored probes in
the next round succeeded. Across the 4,200 restored probes, endpoint
link states disagreed 396 times. Only this probe combined an
unestablished link at the sender with a direct return next hop.
These observations cannot identify which frame raised the error.
The physical captures lack equivalent per-probe neighbor observations.

After building the Nexus targets, run
`python3 tests/echo_edge.py build-ot-return --full` and
`python3 tests/echo_edge.py build-ot-radio --full`. The regular host
suite runs seeds 1 and 23.

#### Probe spacing during direct link restoration

The [dispatch test](../tests/echo_dispatch.py) changes only the start
of B's probe in round 8 after restoring A's radio range. The next
round starts on the original schedule. It samples A's return next
hop before B sends and again in A's local request callback. These
are routing decisions observed at two times. Neither identifies the
actual path of a particular frame.

In seed 23 each Nexus build tested every integer spacing from 1,300
through 1,560 ms after A's probe. All 261 requests arrived.

| Spacing (ms) | Return hop before send | Return hop at request callback | Replies credited |
| --- | --- | --- | ---: |
| 1,300–1,430 | Y | Y | 131/131 |
| 1,431–1,432 | Y | Direct | 0/2 |
| 1,433–1,541 | Direct | Direct | 0/109 |
| 1,542–1,545 | Direct | Direct | 4/4 |
| 1,546–1,560 | Direct | Direct | 15/15 |

B still selected Y for the outbound request through 1,545 ms.
Each miss coincided with one unknown-neighbor increment on B.
The addition of A on B moved between 1,543 and 1,551 ms after
the round began as dispatch time changed. A successful reply can
arrive after the addition even if B sent its request before it.

Across 100 seeds at each of 1,300, 1,400, 1,500, 1,560, 1,600, 1,800,
2,000 and 2,500 ms, only seed 23 at 1,500 ms missed the shifted probe.
Both builds agreed. The two sweeps share cases. The result does not
establish a safe delay for hardware. Host console wait time alone
cannot locate firmware dispatch at this resolution. Reproduce with
`python3 tests/echo_dispatch.py build-ot-return --full` and repeat
with `build-ot-radio`.

#### Echo delivery during router promotion

On 24 December 2026, each Nexus build ran the same 100 seeds with
TREL disabled. Each sweep used 57 probes in each direction, 1.5 seconds
apart. The delay hook held ACK-requested data frames in the reply
direction for 988–1,002 ms in 250 µs steps. The request reached the
destination in every trial. Counts below are per build. The two builds
produced identical results.

| Mode | Reply callbacks before 1 s | At 1 s (credited) | After 1 s | Absent at 1.5 s | Destination promotions |
| --- | ---: | ---: | ---: | ---: | ---: |
| Immediate delivery | 11,400 | 0 (0) | 0 | 0 | 72 |
| Delayed | 7,852 | 810 (3) | 2,685 | 53 | 72 |
| Delayed after 120 s settling | 7,948 | 774 (1) | 2,678 | 0 | 0 |

All 53 absent callbacks coincided with the destination changing from
child to router and one new unknown-neighbor error at the sender.
The controls separate the effects of delay and promotion. The counter
alone cannot identify the rejected frame. The ping sender credited
all early replies and no late ones. A 1,000 ms callback timestamp alone
cannot establish which event ran first. Keep the actual CLI outcome
and apply any strict subsecond deadline separately.

Before each sweep, a 1.2-second delay affected one request or reply
in each direction. The retry started at 1.05 seconds. All 400 retries
per build per mode completed in under 100 ms with the correct sequence.
No delayed original reached the affected ICMP callback by 2.15 seconds.
The receiver recorded a MAC security error in 399 of the 400 trials.
Seed 87 had one missing request without such an increment. This stress
test uses a shorter interval than the lab's 30-second probe cadence.

We repeated all 600 runs with role and neighbor callbacks. The original
output matched each baseline after excluding the two new observation
lines. In all 72 delayed promotion intervals per build, the first
matching frame entered the hook while the transmitter was a child.
The sender removed the child and added the router at the same simulated
timestamp. In the 53 missing cases the frame was due 6.73–982.25 ms
after removal. In the other 19 it was due 15.28–442.32 ms before removal.
The hook can also delay control traffic. It observes the first matching
frame's scheduled delivery and cannot identify a particular rejected
packet.

We then held the delay constant for all 114 probes in each run. Each
column below covers the same 100 seeds, 11,400 probes and 72 promotions
per build. All received replies arrived before the one-second deadline.
The builds agreed on outcomes. For seed 72 the role and neighbor events
were 42.4 ms later in the radio-only build at 50, 100 and 250 ms.

| Added delay (ms) | 0 | 10 | 25 | 50 | 100 | 250 | 500 | 750 | 900 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Absent callbacks | 0 | 1 | 2 | 4 | 5 | 14 | 29 | 39 | 45 |

Seed 44 isolates why the scheduled arrival alone is insufficient.
At 7 and 8 ms the first frame entered the hook **after** the transmitter
became a router. Both replies arrived. At 9 and 10 ms it entered as a
child and was due after replacement. Both callbacks were absent with
one unknown-neighbor error each. At 6 ms the role callback occurred
1,499.2 ms into the preceding 1,500 ms interval. Neither neighbor event
was observed in that interval. Keep the transmitter role and the
observation window alongside any timing comparison.

The [single-frame comparison](../tests/echo_boundary.py) repeated
all 53 missing cases per build. Each replay kept the original delay
schedule up to the affected probe and changed only the first matching
frame's hold in that slot. Reapplying its original hold reproduced
the baseline output. Moving delivery a millisecond earlier could
shift the promotion itself (seed 16), so the matched comparison
used the adjacent microsecond ticks in the Nexus event queue.

| Scheduled delivery relative to child removal | Reply callback and ping credit | Unknown-neighbor increments |
| --- | ---: | ---: |
| 1 µs before | 53/53 | 0 |
| Same tick | 53/53 | 0 |
| 1 µs after | 0/53 | 53 |

Each arm had one matching frame, unchanged request sequence and
millisecond timestamp, identical frame send time and identical router,
child removal and router addition timestamps. No receive security
counter increased. Both builds agreed. The same-tick result reflects
simulator event ordering. These selected cases isolate a timing
boundary in Nexus and cannot establish a hardware timing threshold
or identify the packet that caused a counter increment.

To repeat after building, run the following in Bash. The regular
`tools/test-return-path.sh` also runs a subset including seed 44 and
checks altered logs for inconsistent evidence.

```sh
for build in build-ot-return build-ot-radio; do
    for seed in {1..100}; do
        for mode in immediate deadline settled; do
            OT_NEXUS_SEED="$seed" "$build/openbr-echo-metrics" --"$mode" >"$build/echo-$mode-$seed.log" || exit 1
        done
    done
    python3 tests/echo_promotion.py "$build" --prefix echo- --require-promotion || exit 1
    python3 tests/echo_fixed.py "$build" --full || exit 1
    python3 tests/echo_boundary.py "$build" --full || exit 1
done
```

These are two-node simulations. The December 23 physical run had stable
sampled router roles and lacked these receive counters. The experiment
does not explain the timeout in round 2762.

#### Four-node forwarding load and mesh latency

Run `tools/test-return-path.sh --radio-only` in the pinned environment.
For the full sweep use `python3 tests/mesh_load.py build-ot-radio --sweep`.
The [timed Nexus test](../tests/mesh_load.hpp) puts two gateways and two
Thread peers in a square, with TREL disabled and the mutual interference
model's shadow and time fading disabled. A simulated host provides the
LAN address. The test chooses ingress explicitly, injects IPv6 packets
into OpenBR and lwIP and checks the peer's route selection and the
actual returning gateway. It checks echo ID, sequence, payload, addresses
and checksum. Delivery ends at lwIP's LAN output.

Each run has ten 30-second rounds. The two mesh probes use the same
one-second timeout as the physical soak. Either gateway can send first.
Loaded rounds include two wired requests per peer, one second apart.
The first peer gets 1,232 payload bytes in even rounds and eight in odd
rounds. The second peer gets the other size. The table shows the four timing controls.

| Control | Wired request times in seconds | First mesh probe | Second mesh probe |
| --- | --- | --- | --- |
| Idle | None | 4 s | 5.5 s |
| Serial | 0, 1, 2, 3 | 4 s | 5.5 s |
| After reply | 0, 1, 2, 3 | Within 1 ms of final wired reply | 5.5 s |
| Overlap | 1, 2, 3, 4 | 4 s | 5.5 s |

The overlap control starts two commands together. Actual radio airtime
can differ. On 24 December 100 seeds per configuration gave 44,000
successful mesh probes and 74,400 wired replies across 2,200 simulated
runs. This includes a shared idle control for both fixed paths and a
separate idle control with route changes. The wired total includes 2,400
extra full-size probes just after demotion. The first mesh probe's median
was 8 ms for every idle, serial and after-reply configuration. Maximum
RTT in those groups was 42 ms. The maximum with overlap was 185 ms.

The table gives the median change in first mesh RTT in milliseconds
for overlap minus serial, matched by seed, round, path and sender.
Each cell lists the change with an eight-byte final payload followed
by the change with a 1,232-byte final payload. Payload order also
changes with round parity. B is the leader.

| Wired path | B sends first | A sends first |
| --- | ---: | ---: |
| B both ways | 7 / 89 | 8.5 / 85 |
| In through A, out through B | 8 / 85 | 7 / 90 |
| Planned change and restoration | 7 / 87 | 8 / 85 |

The [route observations](../FAILOVER-PLAN.md#two-peer-return-selection-under-load)
cover promotion and demotion separately. Aggregate MAC retries and
channel assessment failures include all four radios and background
traffic. No direct retry budget expired. This setup omits physical
interference sources, host scheduling and Spinel transport. It did
not reproduce either bench timeout.

#### Short one-way radio interruptions under load

After the radio-only run above, use the same pinned environment.
The [experiment](../tests/nexus_fade.py) compiles a temporary variant
of the two-gateway fixture against its existing Ninja build.

```sh
python3 -B tests/nexus_fade.py build-ot-radio --offset 0 --sweep
python3 -B tests/nexus_fade.py build-ot-radio --offset 70 --sweep
```

Each trial runs two rounds with B as the wired gateway in both
directions. In the second round the last wired payload is 1,232 bytes.
The [radio hook](../tests/nexus_fade.hpp) drops ACK-requested data
frames on one link, including retries, starting at the first mesh
probe's dispatch or 70 ms later. The probe goes from B to A. Each cell
gives timeout counts out of 100 seeds for request-side and reply-side
interruptions respectively, tested separately on 24 December.

| Start | Duration | Serial | After reply | Overlap |
| ---: | ---: | ---: | ---: | ---: |
| 0 ms | 80 ms | 0 / 0 | 0 / 0 | 0 / 0 |
| 0 ms | 180 ms | 100 / 100 | 100 / 100 | 0 / 0 |
| 0 ms | 300 ms | 100 / 100 | 100 / 100 | 99 / 99 |
| 70 ms | 80 ms | 0 / 0 | 0 / 0 | 0 / 0 |
| 70 ms | 180 ms | 0 / 0 | 0 / 0 | 13 / 5 |
| 70 ms | 300 ms | 0 / 0 | 0 / 0 | 100 / 100 |

All 4,200 simulated trials, including the no-drop controls, retained
eight wired replies and the next reverse mesh reply. Each timeout
coincided with one direct retry exhaustion across the four radios.
The 612 missed requests each exhausted retries on B, the sender.
The 604 lost replies each exhausted retries on A, where the request
callback fired. Neither gateway exhausted retries in the 2,984
successful trials.

The timing matters. Starting the interruption at dispatch can exhaust
retries even after the wired reply has arrived. Starting 70 ms later
missed the serial and after-reply transmissions entirely. The physical
collector waits for wired replies and probes both ways in fixed order.
This simulation perturbs only the first direction. Neither physical
loss interval (polls 98–99 and 276–277) has MAC samples on any board.
The experiment identifies a signature to check on a future run with
callback histories and retry counters. It cannot attribute either miss.

#### Second mesh probe in a five-minute interval

Run `python3 -B tests/nexus_interval.py build-ot-radio --sweep` after
the radio build. The [ten-round fixture](../tests/nexus_interval.inc)
models the order between physical samples 276 and 277. B represents
MP10 and carries wired traffic both ways. At round index two, two
1,232-byte payloads to the S3 role precede two eight-byte payloads to
the Waveshare role. Each pair starts its second ping one second after
the first. The next operation waits for the second reply. B probes A
(P4), then A probes B. Each mesh command has a one-second timeout.
The fixture uses 1,300 or 1,531 ms between command starts. This assigns
either zero or approximately all of the observed 231.263 ms overhead
to that gap. The physical dispatch times are unknown.

For seeds 1–100 at each spacing, interrupt one radio direction for
300 ms starting at the second mesh dispatch. Drop ACK-requested data
frames including retries, or delay their delivery by 1,200 ms. Repeat
with the interruption starting 70 ms later and include a clean run.
On 24 December all 1,800 simulated intervals retained 40 wired replies,
ten B-to-A replies and the subsequent healthy round. All 800 late-start
controls missed the transmission and matched their clean IP counters.

Each dispatch-time case below covers 200 intervals. Counts are per
interval. The callback columns count the A-to-B stream only.

| Perturbation | CLI replies | Requests at B | Replies at A | Direct retry expiry and IP TX error |
| --- | ---: | ---: | ---: | --- |
| Drop request | 9 | 9 | 9 | One each on A |
| Drop reply | 9 | 10 | 9 | One each on B |
| Delay request | 9 | 10 | 10 | None |
| Delay reply | 9 | 10 | 10 | None |

No IP receive errors occurred. All eight IP success deltas (TX and RX
on four nodes) matched the clean run in 118/200 request delays and
200/200 reply delays. Each radio drop changed at least one delta.

Across the first 403 complete physical intervals there were zero IP
errors on all four boards. In interval 276 P4 reported 46 TX and 82 RX
successes, MP10 reported 85 and 123. Each value also appeared in at
least 16 of the 402 other intervals when considered individually.
The recorded counters lack the TX failure seen in both simulated
retry-exhaustion cases. Delayed delivery remains consistent with the
observations, as do other faults after successful transmission. These
aggregate counters cannot identify the packet or prove late delivery.

#### Suppressing one mesh reply

The responder comparison adds 400 intervals to the original 1,800
in `tests/nexus_interval.py`. In the additional trials, disable
only B's automatic ICMPv6 echo responder for 300 ms at the second
mesh dispatch in round index two or 70 ms later. The receiver's
registered request callback stays active. Restore and verify its
original echo mode before the next round. There is no radio fault.

All 200 dispatch-time suppressions had ten requests at B, nine
replies at A and nine CLI successes. None recorded a direct retry
expiration or an IP error. The delayed-reply arm also reported
nine CLI successes with no such errors, but all ten reply callbacks
eventually fired. The 200 late-start controls matched clean counters
and had all ten replies. Every run retained all 40 wired replies
and ten first-leg mesh replies.

| Simulated second probe | Intervals | B TX / A RX pair seen in any clean run | Both one higher in any clean run |
| --- | ---: | ---: | ---: |
| Suppressed reply | 200 | 140 | 187 |
| Delayed reply | 200 | 200 | 126 |

Each row counts trials against 100 clean seeds at the same spacing,
including the matching seed. Columns can overlap. With suppression,
108 of 200 trials differed from their own clean run only by one
fewer B TX and A RX. None matched all eight clean IP success counts
at any seed for that spacing. Background traffic makes two-counter
matches less specific. These are controlled alternatives to compare
with [physical endpoint totals](#compare-ip-activity-across-complete-poll-intervals).
They do not establish why a physical reply was missing. The next
instrumented soak needs the request and reply callback histories.

#### Did OpenThread submit the reply?

Run `python3 -B tests/nexus_interval.py build-ot-radio --sweep`.
The interval fixture compiles temporary copies of the pinned OpenThread
ICMP and message pool sources, checking both source digests. It follows
the second mesh request in round index two by receiver instance and
ICMP sequence. It counts handler entry, allocation attempt and failure,
then submission to IPv6 and its return status. Submission success
means local queue acceptance. A later radio failure is still possible.

For 200 additional trials the simulator returns null at the heap
allocation site only during B's attempt to create this echo reply.
OpenThread runs its normal buffer reclamation and failure handling.
This is an injected allocation failure. It does not measure memory
pressure or change any installed image.

| Fault at dispatch | B entered echo handler | B tried allocation | IPv6 accepted reply | A observed reply callback |
| --- | --- | --- | --- | --- |
| Dropped request | No | No | No | No |
| Automatic responder disabled | Yes | No | No | No |
| Allocation failure | Yes | Yes | No | No |
| Dropped reply | Yes | Yes | Yes | No |
| Delayed request or reply | Yes | Yes | Yes | Yes |

In all 200 matched comparisons with the responder disabled, the
allocation failure had identical request and reply callback sequences,
millisecond timestamps and eight IP success deltas. Both had zero
IP errors and zero direct retry expirations. The dispatcher still
reported the received request in each case. With a radio drop of the
reply, the same callback gap occurred alongside a direct expiration
and a TX error on B.

The simulator also compiles the BTMF generator output and checks its
record against the observed handler stages. In 200 trials per fault it
substitutes an error at the header append or IPv6 submission call site.
These injections skip the respective call, so they test the error paths
without exercising a failure inside the callee or transferring ownership
to IPv6. Both callbacks were missing, yet the receiver recorded `p` or
`f`. A dropped request left no entry. A dropped reply left `q`.
All 2,800 simulated intervals retained 40 wired replies and ten
first-leg replies each. Neither physical soak captured these outcomes.

### P4 USB transport during endurance

On P4, the `heap_internal` line also carries a host-side USB snapshot.
This keeps the system diagnostics available when the OpenThread lock
times out. The firmware reads the driver's cached statistics before
trying that lock. It sends no command to the radio.

```text
usb_ready=1 usb_fault=0 usb_halted=0 usb_disconnects=0 usb_errors=0 usb_overflows=0 usb_tx_failures=0 usb_attempts=0 usb_reopens=0 usb_restore_requests=0
```

For steady operation, require a ready link with neither a fault nor a
halt. The seven counters cover disconnects, USB errors, receive overflows,
transmit failures, recovery attempts, successful reopens and radio
restoration requests. An increase or decrease during a run fails the
health check, including across the gap between the soak and the week.
The initial readings can reflect earlier activity on the same boot.
The driver reads link state and counters separately, so a transition
can straddle a poll. A successful reopen alone cannot prove attachment
or forwarded traffic.

`endurance.py` records `usb_start` and `usb_delta` per boot.
`soak_report.py` reports `p4_usb_intervals_observed` and `p4_usb_delta`.
Older images have zero observed intervals and a null delta. Gaps and
counter resets invalidate the total. Mixing old and new formats within
one run fails replay. In separate cold-start and reconnect trials,
`lab usb` and the subsequent health snapshot must agree when both
are present. Check the console stack watermark again on the next
sample because task sampling precedes the USB statistics call.

### P4 USB write timing

On a supporting P4 image, `lab usb timing` reads the driver's
boot-lifetime maximum blocking CDC transmit duration in microseconds,
failed write count and successful byte count. Both successful and
failed calls contribute to the maximum. The 32-bit byte count can
wrap. A new peak bounds a write to a poll interval. A flat peak can
hide shorter stalls. It does not time radio delivery.

The existing console owner can create `UsbSampler("p4", image)` from
`tools/soak_usb.py` using the retained ELF bytes. Call
`collect(opening, read)` with the opening status and the same bounded
console reader after health and any queue and fragment reports. Append
the returned line with a newline immediately after those records before
closing status. Unsupported images return `None` without sending a
command. Preserve failed reads as missing evidence. The wired and
Thread probes continue to use their existing deadlines.

```sh
python3 tools/soak_usb.py soak private/soak --btmf --progress
```

Replay checks the mixed capture first, then checks both P4 status
records per sample, boot continuity, ELF identity, timing placement,
failure count agreement with health and nondecreasing peaks. It lists
zero-based samples with a higher maximum than the preceding poll.
The first value is the baseline. If a fault occurs between health
and the timing read, counter disagreement invalidates the comparison.
The result is diagnostic only.

In the host test with the cached CDC driver, a successful 999 ms
write raised the maximum to 999,000 µs with zero failures. Reopening
the transport retained that maximum. A separate 1,000 ms reset-write
timeout raised the failure count to one and parked the transport.
Both times were injected with the mock clock. The 23 December soak
images do not provide this command.

### Spinel faults and restoration

The firmware copies four 32-bit counters from the host's RadioSpinel
driver while holding the same OpenThread lock. A generated copy of the
pinned ESP-IDF adapter exposes the cached values without sending anything
over UART or USB. The SDK checkout stays unchanged.

| Field | Event counted by the host |
| --- | --- |
| `rcp_timeout` | RadioSpinel response timeout |
| `rcp_reset` | Unexpected coprocessor reset |
| `rcp_restore` | Start of a restoration attempt, including failed attempts |
| `spinel_parse` | Parse error counted by RadioSpinel |

Record a baseline before a fault. After a reset, require new bidirectional
traffic on the intended route before declaring recovery. The counters
alone cannot show whether the radio restored its state. A wedged owner
may prevent sampling until the next host boot. Preserve the serial log
and reset reason separately.

The endurance analyzer flags increases during a run and treats decreases
within one boot as a discontinuity. The fleet and soak reports give
`rcp_intervals_observed` and `rcp_coverage_complete`. A capture from an
older image can pass the original checks with zero Spinel coverage.
An incomplete or changing counter format in a single stream is rejected.
Use a separate fault trial for expected increases.

### Interruption during an outstanding query

Run `bash tests/spinel_live.sh` in the pinned SDK environment. The
scripted RCP drops a transmit-power response or replaces it with an
unsolicited reset while the radio is receiving. In each case the
driver restores channel 20 and raw receive and issues the GET again.
The caller receives the second value and a success code. A subsequent
read succeeds without another reset. The timeout and reset cases each
increment their own counter once and `rcp_restore` once.

A timeout while idle also produced a successful retry. The pinned
driver enabled the simulated PHY as part of restoration but left raw
receive off and reported the host radio as disabled. An unsolicited
reset received while idle between requests behaved differently and
left the PHY disabled. These host observations do not measure RF
activity. For physical recovery, preserve the transport trace and
compare the counter deltas with both directions of traffic after the
interruption. Never infer an uninterrupted exchange from GET success.

### Responsive UART radio recovery on the same host boot

Use an isolated sole gateway after the endurance campaign. Run separate
trials on S3, Waveshare and MP10 with the matching verified Backbone TMF
image. Keep the original dataset and automatic startup settings. Wait for
`boot_restore=armed`, stable routes and an attached Thread peer. Disable
all service and reverse grants before the trial. Retain the continuous
console and independently timestamped fault and traffic observations
privately.

1. Save one unprefixed `lab status`, `lab boot`, `ot txpower` and
   `lab health` sequence in `before.log`. Keep the `ot txpower` command
   itself, its dBm result and `Done` directly between the boot setting
   and health output. This read tests the radio before the counter poll.
   The version string alone comes from a cache.
2. Observe one unexpected RCP reset or one Spinel timeout followed by
   restoration. Leave the host powered and the boot policy unchanged.
   Capture the same sequence in `ready.log` once routing is usable again.
   Keep earlier polls and the transport trace separately. A reset or
   timeout during a power read can still return a successful value.
3. Run `ping6 --apple-time -n -B "$INTERFACE" -c 2 -s 1232 "$THREAD_PEER"`
   from the wired Mac and save the complete output as `wired.txt`. Save
   the same console sequence again as `after.log`.
4. Run `python3 tools/uart_trial.py s3 "$DIRECTORY" --fault reset`.
   Substitute `waveshare` or `mp10` for the board and `timeout` for a
   separate timeout trial.

The three records must agree on the host boot ID, automatic startup
record, firmware, radio version, transmit power, partition and routes.
The checker allows a new router locator during recovery. It requires
one matching fault and restoration attempt, no parse errors added,
then two full-size echo pairs through that gateway without another
radio fault. The observation window bounds the time between polls.
Measure the actual outage separately. A host restart requires the
separate procedure below.

### Silent UART radio

If the pinned driver receives no reset notification after both waits,
the UART callback disables forwarding and invalidates the current link.
It waits 30 seconds before restarting the host on a factory image or
a confirmed OTA slot. On an unconfirmed slot the owner parks and leaves
the existing trial deadline in control. Without a verified fallback
the host can remain parked. A permanently silent radio can cause repeated
host restarts on factory or confirmed images. The firmware does not
toggle a physical reset pin. Normal restoration of a responsive radio
remains with OpenThread.

A radio that completes the initial handshake but fails RadioSpinel's
compatibility check triggers the same delay and OTA restart rules. Its
warning starts with `UART RCP incompatible`. The restore checker rejects
this warning in missing-radio trials, even alongside a reset failure.
Before the SDK launches OpenThread, the UART build also registers an
exit handler. A protocol version mismatch early in SpinelDriver uses
the same incompatibility diagnostic. Generic OpenThread startup failures,
including silent property reads, print `UART OpenThread startup failed`
and use the same restart rules. This cannot identify a particular
property or establish that a radio was absent. Successful initialization
clears the handler under the OT lock. Other exit codes remain unchanged.

For an isolated trial retain the console through the outage. Compare
the boot digest, dataset and boot policy, then verify the partition,
routes and fresh traffic in each direction. An idle boot stays idle.
The host simulation uses two 2-second waits and a virtual backoff clock.
It cannot verify physical reset timing or reattachment.

For a positive automatic recovery trial on a Backbone TMF UART build,
follow the [cold-start procedure](#automatic-startup-after-a-reset)
with a silent radio in place of the power cycle. Keep a separate router
on the same partition and ensure only the tested host can forward to
the wired client. Restore the UART connection during the 30-second
wait. Save continuous console output between the before and ready
snapshots as `fault.log`. Retain both the failure line and the final
`uart_restart` line with the old boot's monotonic start and elapsed
microseconds. Capture the new boot with software reset reason `sw`.
The initial failure line may follow the idle `open-br> ` prompt on
the same line. The failure handler writes directly to the USB Serial
JTAG driver without waiting for a console lock or free queue space.
A busy or absent console can lose either line. After queuing the
restart decision the firmware allows up to 50 ms for the driver to
drain. A timeout still
permits restart. A missing or truncated decision cannot qualify the run.

Run `python3 tools/restore_trial.py s3 "$DIRECTORY" --uart-restart`
or substitute `waveshare` or `mp10`. This requires one restart decision,
at least 30 seconds of measured delay, unchanged partition and complete
MAC and Spinel coverage. Review the continuous log for extra restarts
or manual intervention. The reported wait ends at the restart decision.
Measure total service interruption separately on the host clock.

## Automatic startup after a reset

`lab status` starts with the boot worker's record. `boot_restore=not_started`
means the task has not run. This includes idle boots, a task that could
not be created and failures before the task started. Check the startup
console to distinguish them. A running worker reports `pending`.
After it exits the result stays fixed until reboot. For example, a host
test produced the following line.

```text
boot_restore=armed started_ms=234 finished_ms=2234 role_waits=1 link_waits=0 role_retries=1 link_retries=0
```

- `armed` means the worker applied the profile and entered automatic
  mode. `unarmed` includes cancellation and startup errors. A later
  manual start or stop does not change this history.
- Both timestamps are milliseconds since startup. The interval covers
  the worker only. Partition qualification, Ethernet address validation
  and the first forwarded packet can happen later.
- Waits count polling iterations without an eligible Thread role or
  Ethernet link. Retries count activation attempts returned to the
  waiting state because the role changed or the link wait expired.

### Cold-start replay on one gateway

Run separately on each candidate after endurance, using the verified
Backbone TMF builds. The tested board must be the sole active gateway
on an isolated Ethernet link. Keep a Thread neighbor and a wired host
running. Use the same Ethernet and OMR /64s throughout. This trial
requires both directions through the tested router. Measure multi-router
handoff separately.

1. [Save automatic startup](../README.md#unattended-lab-startup).
   Wait for steady routing. Record one complete `lab status`, `lab boot`,
   `lab boot check`, `lab usb` (P4 only) and `lab health` in that order
   in `before.log`. Require `boot_check=match` directly after `Next boot`
   before cutting power and in both post-boot samples. For legacy images
   without the command, omit it consistently. The report then records
   `boot_check=false`.
   Use unprefixed output starting at `boot_restore=`. Preserve the
   original console and host timestamps privately. Allow more uptime
   here than the expected duration of the post-boot capture.
2. Power-cycle only the gateway. Record power return on the host clock.
   Leave the dataset, preferences and routing controls untouched. Save
   the same command outputs in `ready.log` when automatic
   routing is armed and both prefixes are ready. Keep earlier polls
   separately. Require the power-on reset reason. Compare the dataset
   privately and check for any unexpected manual intervention.
3. Run `ping6 --apple-time -n -B "$INTERFACE" -c 2 -s 8 "$THREAD_PEER"`
   on the Mac. Save its output alone as `wired.txt`. Collect another
   snapshot as `after.log`. Use quiet links. The checker requires two
   additional requests and replies, no denials or route update failures,
   and a stable post-boot router identity.
4. Run `python3 tools/restore_trial.py s3 "$DIRECTORY"` from the project
   root, substituting `waveshare`, `mp10` or `p4` as needed. The report
   compares the running ELF identity with the local build, checks the
   RCP version, boot settings and health sample, and reports the first
   supplied ready snapshot's uptime and both RTTs. It cannot identify
   the precise first usable route or prove that no console commands
   were omitted. Review the continuous records as well.

For the attended collector, use the exclusive console owner on the
isolated bench. Call `cold_start.collect(path, board, builds, pin, host,
peer, exchange=exchange, power=power, ping=ping)` with a new private
JSONL path, the qualified fleet checkout, its independently recorded
report SHA-256 and the two expected unscoped IPv6 addresses. The
collector requires boot IDs, profile checks, MAC and Spinel counters.
It brackets each snapshot with two matching status replies and checks
the live profile before handing control to the operator.

- `exchange(board, command)` returns a complete reply without prompt or
  echo. Use bounded reads. The default queries cover status, boot,
  boot check, USB and health. The optional timing check adds `lab rio`.
- `power(board)` coordinates the attended cycle. Return a dictionary
  with `cut_ns` and `return_ns` from independent power observations in
  Unix nanoseconds on the collector's clock. Prepare the operator before
  collection. Cut within three seconds of the final pre-cut status reply
  to keep the same time bound as the console checks. Wait for the console and
  automatic routes before returning. Preserve initial polls separately.
- `ping(host, peer)` returns the complete two-probe output from step 3
  on the same Mac, using the Los Angeles time zone. The collector checks
  the reset, boot ID, routes and profile before requesting these probes.

Replay without device access from the tools checkout.

```sh
python3 tools/cold_start.py s3 "$TRANSCRIPT" --build-root "$BUILD_ROOT" \
  --report-sha256 "$EXPECTED_REPORT_SHA256" --host "$HOST" --peer "$THREAD_PEER"
```

Repeat for Waveshare, MP10 and P4 with distinct transcripts. The
`return_to_ready_health_ns` interval ends at completion of the supplied
ready health command. Operator delay can inflate it. Check the power
instrument and continuous console records separately. Keep partial
transcripts on failure and use a fresh path for a new trial.

Once all four transcripts are available, replay them together using
the same wired host and independent Thread peer. Use a common wall clock
and separate trial windows from the first status through the final
status on each board. The verifier rejects overlapping windows and
reused files. All four trials must use a common Thread channel. Distinct
boots may have different partitions or router locators. Keep the raw
console and instrument records private.

```sh
python3 tools/cold_fleet.py --build-root "$BUILD_ROOT" --report-sha256 "$EXPECTED_REPORT_SHA256" \
  --host "$HOST" --peer "$THREAD_PEER" --s3 "$S3_LOG" --waveshare "$WAVESHARE_LOG" \
  --mp10 "$MP10_LOG" --p4 "$P4_LOG"
```

#### Local advertisement and route timing

For a build supporting `lab rio`, pass `rio=True` to `cold_start.collect`
and add `--rio` to either replay command above. This also works with
delayed carrier. Fleet replay requires the added evidence on every
board. Keep the flag off for legacy transcripts.

The read-only command reports one automatic routing interval in
microseconds since boot. `installed_us` follows installation of the
Ethernet and Thread /64s after address validation. `advertised_us` follows
successful local output of an all-nodes advertisement carrying a positive
Route Information Option (RIO) for that Thread prefix. The first matching
timestamp survives refreshes. A matching withdrawal clears it.
Before installation, multiple distinct positive /64s cannot identify
the eventual route. Conflicting lifetimes for the same prefix also
discard the timing. A later unambiguous advertisement can start a new
observation. Unicast advertisements and failed sends are excluded.

The command returns `rio unavailable` until a matching pair exists.
The collector reads it before each post-boot health poll, verifies
the same route epoch and event times across the two wired probes,
and checks the board clock against health, restore and host observations.
A missing pair fails the requested timing check. A positive
`rio.gap_us` means local output preceded route installation. A negative
value means installation came first. Preserve an independent tap to
establish when the host received the advertisement and which gateway
carried each probe. See the [first-probe experiment](../docs/logs/failover-simulations-2026-12.md#first-probe-after-route-advertisement).

On the experimental Backbone TMF build, expect `gap_us <= 0` for the
first matching announcement after manager startup. Record elapsed time
to advertisement as well. The [startup check](../docs/logs/failover-simulations-2026-12.md#first-advertisement-after-route-installation)
can add several seconds while the manager waits to evaluate policy again.
The check repeats after a [synchronous enqueue failure](../docs/logs/failover-simulations-2026-12.md#failure-to-enqueue-the-first-advertisement).
If the queue accepts the packet but [local output fails](../docs/logs/failover-simulations-2026-12.md#local-output-failure-after-successful-enqueue),
the timing pair can remain unavailable until a refresh succeeds. The
manager rechecks readiness at the normal refresh time until lwIP reports
successful local output of a matching positive multicast /64. A manager
restart requires a fresh send even if an earlier timing pair survives
in the same route epoch.

Current images print a random diagnostic `uart_boot_id` on UART hosts
or `p4_boot_id` on P4 in `lab status`. The cold-start and silent-radio restart checks require
it to change once before the ready snapshot and remain unchanged
through the probes. Older images without the marker report
`uart_boot_id_checked=false` or `p4_boot_id_checked=false`. The ID is
generated in RAM and omitted from reports. In the P4 USB recovery
profile, the value must also match `usb_boot_id` from `lab usb`.
A CDC reconnect on the same host boot must preserve both values.

Cold start, UART recovery, UART restart and USB reconnect reports include
`probe_traffic` for the interval from ready to after. Two forwarded echo
pairs require at least two Thread IPv6 sends and two successful receives.
A missing link-layer acknowledgement can mark a delivered transmission
as failed, so inspect both send totals. When MAC counters are recorded
the checker also requires at least two frames in each direction and
consistent acknowledgement counts. Legacy logs without MAC counters
report `mac: null`. These totals include background traffic and cannot
identify the two packets on their own.

For a clean cold start, the two post-boot P4 samples must show zero USB
events. When Spinel counters are present they must also stay zero after
boot. Keep the same counter format throughout a trial. Legacy captures
without Spinel counters report `rcp_coverage_complete=false`. Use the
[separate USB trial](../experiments/p4-router/README.md#verify-a-single-live-usb-recovery)
to measure recovery while the P4 host remains running.

#### Correlate cold starts with an independent Ethernet tap

Use the attended single-gateway procedure above with `rio=True`. Start
an independent tap on the isolated wired segment before cutting power.
Save full classic Ethernet pcaps without FCS, after checksum offload.
Include IPv6 traffic on the trial VLAN before the cut, every advertisement
and both echoes through the last reply. Exclude other probes between
these endpoints. Preserve capture drop counters separately. The replay
cannot detect a missing packet that left no trace in the file.

Use one private directory per campaign. For each of `s3`, `waveshare`,
`mp10` and `p4`, use the board name as the stem of the console
`.jsonl` and matching `.pcap`. Use the [handoff inventory format](../FAILOVER-PLAN.md#replay-synchronized-captures-for-all-48-handoffs)
with independently observed identities. Use one wired client and one
independent Thread peer throughout. Measure a conservative bound on
the tap's clock offset from the collector in nanoseconds, up to 100 ms.
Run this offline after checking the retained fleet and its report digest.

```sh
python3 tools/cold_taps.py "$COLD_DIR" --inventory "$TAP_INVENTORY" \
  --build-root "$BUILD_ROOT" --report-sha256 "$EXPECTED_REPORT_SHA256" \
  --host "$HOST" --peer "$THREAD_PEER" --uncertainty-ns "$TAP_ERROR_NS"
```

For a separate delayed-carrier campaign, add `--delayed`. Gateway
transmissions during the outage or the uncertain power or carrier
edges invalidate the capture. The first observed positive OMR /64 must
agree with both board clock samples and follow route installation.
A single tap clock offset must explain the advertisement and the two
reply timestamps. The replay allows 5 ms of console timestamp skew
and 20 ms of RTT difference. It checks the gateway MAC in both directions,
hop limits, checksums, payloads and an uninterrupted advertised lifetime.

Read `wire.return_to_first_rio_lower_ns` and `wire.return_to_first_rio_upper_ns`
as the interval permitted by the observations and assumed clock bound.
`wire.return_to_first_rio_ns` is the raw difference before clock correction.
`wire.first_rio_to_request_ns` measures the gap on the tap itself. The
collector waits for ready status before starting the pair. A long gap
cannot establish that a request sent one millisecond after the advertisement
would work. A host may also have retained its route across the power cut.
Record host route changes separately when assessing automatic route learning.

#### Check for route learning after a cold start

For each attended trial, run the [passive Mac observers](../FAILOVER-PLAN.md#gateway-path-evidence)
on the collector's clock. Record the selected Thread OMR /64 on `en0`.
Keep the Mac's own Ethernet link up. Use a new private directory per
campaign. Replace `BOARD` with each of `s3`, `waveshare`, `mp10` and `p4`.
Start the table sampler first, then the event observer in another terminal
after the first table row. Both must begin before the cut and cover
the last probe. Allow the event observer to finish and write its end marker.
Choose observation durations long enough to include operator delays.

```sh
(umask 077; set -C
 python3 tools/route-expiry.py observe "$OMR" --interface en0 --seconds 360 \
   > "$ROUTES_DIR/$BOARD.routes.jsonl")
```

In the second terminal, use the same directory and board label.

```sh
python3 tools/route_events.py "$ROUTES_DIR/$BOARD.routes.jsonl" \
  "$ROUTES_DIR/$BOARD.events.jsonl" --seconds 330
```

Add `--routes "$ROUTES_DIR"` to the `cold_taps.py` replay above. Keep
both raw streams private. The replay requires continuous indexed samples,
the same interface index in both streams and the expected gateway in
the last pre-cut sample. It does not issue route lookups or modify routes.
Inspect each board's `learning.state` even when replay succeeds.

| State | Observations |
| --- | --- |
| `relearned` | The /64 disappeared after the cut and before the earliest possible advertisement. A single matching prefix addition arrived after the latest possible advertisement. The route appeared again before the probes and stayed present through the final bracket. |
| `retained` | All sampled tables showed the same gateway and the event stream showed no relevant change. |
| `inconclusive` | The observations cannot distinguish the two cases. Examples include overlapping timing bounds, a cached host entry for the peer, competing gateways, or static or redirected routes in the events. |

`add_after_rio_lower_ns` and `add_after_rio_upper_ns` bound the delay
to routing-socket receipt. `add_to_ping_ns` gives the minimum time from
that receipt to the start of the probe command. A table timestamp marks
completion of `netstat`. Neither stream records the exact instant the
kernel applied a route. A successful GET only describes a lookup.
Changes between polls or missing socket messages can escape observation.
Keep this classification diagnostic. It cannot prove which input caused
an addition or whether a cached host entry influenced forwarding.

### Delayed Ethernet carrier after a cold start

Repeat on the isolated bench with the same console owner, a new transcript
and an independent link monitor. This is an attended procedure. Never
interrupt a shared uplink or an endurance trial. Preserve the continuous
instrument record to check for intervening link changes.

1. Call `cold_start.collect` as above with an additional `carrier=carrier`
   callback. Prepare the isolated cable or switch so it will stay down
   through power return. In this mode `power(board)` also returns
   `link_down_ns` measured at or after the cut and before power return.
   Return control when the reattached Thread router or leader can answer
   the console while Ethernet is still down.
2. The collector reads `lab status` and requires a new boot ID,
   `boot_restore=pending`, forwarding off, zero traffic and no grants.
   It then calls `carrier(board)`. Restore the isolated link, record
   the first independently measured up edge and wait for automatic
   routes. Return `{"link_up_ns": timestamp}` in Unix nanoseconds.
   Arrange independent cleanup if the collector aborts before this call.
3. The same boot must reach `armed` with at least one link wait or link
   retry. The collector checks the ready snapshot before calling the
   two-probe callback. It rejects clock combinations that place the
   pending observation before boot or completion before link return.
   Health uptime has one-second granularity. Status-to-health checks
   allow 100 ms for clock disagreement.
4. Add `--delayed` to the single-board and fleet replay commands above.
   Keep the four delayed transcripts separate from the four ordinary
   ones. Inspect `return_to_link_ns` and `link_to_ready_health_ns`.
   The second interval includes operator and console latency.

The host regression drives the startup worker with simulated Ethernet.
At the final six-second poll a stable up reading confirmed immediately
allows activation. A falling edge at confirmation causes one retry after
a one-second delay, keeping the driver open. Adjacent reads cannot
guarantee continued carrier after activation.

Separately test cancellation during the
wait, opt-out on the next boot and an isolated leader without neighbors.
Expect no transit in those negative controls. An isolated leader can
reach `armed` without ready routes. The positive replay must reject
these cases. Restore the saved lab settings afterwards.

## Suggested Endurance Sampling Cadence

- Poll `lab health` (alongside `lab stats` / `lab status`) every **5–15 minutes**
  during 48-hour and 7-day runs. Avoid sub-second polling: `xTaskGetHandle()`
  briefly suspends the scheduler / takes the kernel lock while scanning task
  lists, and `uxTaskGetStackHighWaterMark()` scans stack canary bytes.
- Take a baseline snapshot 30–60 minutes after steady-state traffic starts,
  another immediately after each fault injection (cold boot, cable loss, RCP
  reset, UART interruption), and final snapshots at 48 h and 7 d.

## Offline endurance analysis

Keep a separate private log for each router and build. Start after warmup
and save complete, unprefixed `lab health` blocks in capture order. The
analyzer accepts CRLF and unrelated console lines between records. It
checks the W5500, MP10 and P4 USB profiles' field order, task list, counter widths
and uptime formatting. It rejects missing or duplicate sections, invalid
fields and changes to a recorded `app_elf_sha256`. Save `lab status` before
the first sample and after the last to check build identity. Two devices running the
same binary cannot be distinguished by the digest.

Run either command on the host with an existing capture. The first checks
48 hours and the second checks seven days. Both write JSON to stdout.

```bash
python3 tools/endurance.py private/soak.log
python3 tools/endurance.py private/week.log --min-span-s 604800 --max-gap-s 900
```

For a sustained bidirectional workload, set `EXPECTED_ELF` to the full
64-character lowercase `app_elf_sha256` from the independently verified
firmware artifact and run

```bash
python3 tools/endurance.py private/soak.log --expected-elf "$EXPECTED_ELF" --require-ip-progress
```

`--expected-elf` requires a matching digest before the first complete
sample and after the last. A missing endpoint, a mismatch or an identity
line inside a snapshot gives exit 2. This checks the recorded identifiers
only. It cannot detect a temporary swap between observations.

`bidirectional_intervals` counts adjacent samples in one boot with a
positive gap within the configured limit and increases in both successful
IP counters. With `--require-ip-progress`, a flat or decreasing direction
raises `ip_tx_ok_no_progress` or `ip_rx_ok_no_progress`. Missing readings
raise `ip_progress_unknown`. Gaps, restarts and duplicate timestamps
remain separate alerts. Leave this option off for intentional idle periods.
Background traffic can also advance these counters. Retain independent
end-to-end probes to measure delivery.

| Exit | Meaning |
| --- | --- |
| 0 | At least two samples, required continuous span and no configured alerts |
| 1 | Review the JSON for short coverage, gaps, restarts or health alerts |
| 2 | Invalid arguments, unreadable input or malformed capture. No JSON report |

- `segments` splits on decreasing uptime or a changed reset code.
  `longest_run_s` counts sampled uptime within one segment, breaking at
  intervals longer than `--max-gap-s` (default 900). A single excess
  interval still triggers an alert even if a later span meets the target.
  Equal timestamps trigger a duplicate warning. Reboots between polls
  that preserve the reset cause and increase uptime may go undetected.
- Each segment splits its uptime span into `sampled_s` and `gap_s`. A
  gap contributes its full duration to `gap_s`. Within `sampled_s`,
  `complete_ot_s` counts intervals with known buffer use and complete IP
  and MLE counters at both ends. A missing middle reading excludes both
  adjacent intervals from this total. These durations describe sampling
  coverage and cannot prove continuous traffic.
- `issues` counts observations by reason and `first_issue_sample` gives
  one-based sample locations. Insufficient coverage is assessed at EOF.
  After the first ELF digest or health header, a boot, panic or UART
  failure banner triggers `console_fault` even if no further sample
  arrives. Its location is the most recent sample header, or sample 1
  if the banner appears between the opening digest and the first sample.
  Review non-routing roles, unusual reset causes, missing OT samples,
  increasing IP errors, unavailable counters, buffer exhaustion and
  missing stack readings. Only the first sample of each boot segment
  may show an inactive `infra` without a missing-stack alert.
- `minima` reports internal heap and stack bytes and free buffers.
  Watchpoints are below 512 bytes of stack and below 16 KiB for the
  largest free block. `heap_free_change` and `largest_change` are signed
  end-minus-start bytes per segment. Optionally set `--max-heap-drop N`
  to flag any sample more than N bytes below its segment's initial free
  heap. Choose N from a measured workload. There is no default drop limit.
- `worst_free_drop` and `worst_largest_drop` record the largest fall in
  bytes from a previous sampled peak within a continuous run. The
  corresponding `_sample` fields locate the first trough of that size
  or are null if no fall occurred. A gap, repeated timestamp or reboot
  starts a new peak measurement. A later recovery preserves the worst
  observed fall. Use `--max-largest-drop N` to flag each sample more than
  N bytes below the run's largest free block peak, even when total free
  heap stays steady. This optional threshold measures loss of contiguous
  space. It cannot distinguish a memory leak from a temporary allocation.
- `buffer_limit_reached` flags a newly observed maximum equal to the
  buffer capacity when free buffers remain at the poll. The event may
  predate the capture. Zero free buffers at the poll trigger
  `buffers_exhausted` instead. A maximum below current usage or above
  known capacity invalidates the record.
- `buffer_watermark_reset` flags a decrease in OpenThread's maximum used
  buffer count within a boot segment, even across unavailable readings.
  Check for a statistics reset or an unobserved restart.
- `peaks` reports sampled buffer use, the firmware's lifetime high-water
  mark, child count and queued child messages. `queue_buffer_peaks`
  tracks the buffer component of each queue independently.
- `counter_delta` is per segment. A missing reading or decrease makes the
  affected delta `null`. This avoids guessing whether a counter reset or
  wrapped. A one-sample segment has no deltas. OT lock timeouts still
  contribute heap and stack observations.
- `mac_delta` covers a whole boot segment only when every interval is
  usable. Missing readings, a counter decrease, inconsistent ACK deltas,
  invalid timing or a single sample give `null`. Older logs without MAC
  fields remain readable. Keep one output format per board log.

A clean summary cannot establish end-to-end delivery or physical endurance.
Correlate the capture with independent probes and the fault schedule.
The deterministic 48-hour and seven-day fixtures simulate timestamps only.

Within a boot, the analyzer flags `stack_watermark_reset` if a task's
minimum remaining stack increases. A recreated task can cause this.
Missing readings do not reset the baseline. Named callers are tracked
separately and an unknown caller is excluded from this check.

The analyzer labels the observed task list as `w5500`, `ch390` or `p4-usb` in
`task_profile`. Missing fields or a change of profile within one file
give exit 2, even across a reboot. An explicit `inactive` reading for an
Ethernet or USB task counts as a missing stack reading. Task names alone
cannot identify a firmware revision or distinguish the W5500 boards.

## Four-board replay

Collect a separate private log for each board. Bracket the complete
`lab health` readings with `lab status` from that same device. Keep
the verified ELF files used at installation under the corresponding
`build-s3`, `build-waveshare`, `build-mp10` and `build-p4-router`
directories. Use `--build-root` to select an archived directory tree.
Record a common start and end time outside these logs. Board uptimes
alone cannot prove the four recording periods overlap.

For isolated Backbone TMF captures add `--btmf` to either
`fleet_endurance.py` or `soak_report.py`. This selects `build-btmf-s3`,
`build-btmf-waveshare`, `build-btmf-mp10` and `build-p4-btmf` together.
The report records `build_profile` as `baseline` or `btmf`. Verify the
[builds and attachment](../README.md#four-board-backbone-tmf-preflight)
separately. Profile selection changes only the trusted ELF paths.

After warmup, sample every five minutes. Keep both IP directions active
on **each** device, including any standby router. Retain time-stamped
end-to-end probe results separately. For a 30-second sampling allowance
run the following from the repository root.

```sh
python3 tools/fleet_endurance.py --max-gap-s 330 \
  --s3 private/soak/s3.log --waveshare private/soak/waveshare.log \
  --mp10 private/soak/mp10.log --p4 private/soak/p4.log
```

The default minimum span is 172800 seconds. Use a fresh capture and
`--min-span-s 604800` for the seven-day run. Exit 0 requires clean
health reports for all four firmware identities with marked samples
and bidirectional IP progress. Exit 1 indicates findings or a diagnostic
run (short span requested, gap allowance above 900 seconds or
`--allow-idle`). Exit 2 indicates invalid inputs. A passing report
still requires a separate review of the workload, probe delivery,
recovery and wall-clock overlap.

## Mixed-traffic replay

Use this check for the fixed OpenBR-Lab bench on channel 20. It reads
private files only. Keep the four health logs above, `timeline.jsonl`,
`wired.txt` and `mesh.txt` in one directory per run. Every board sample
must contain a complete `lab status`, `lab health`, `lab status` sequence.
The opening status must include all recorded ND and RIO counters before
the health header. Both status polls must match the handoff bench wiring
at 460800 baud. The reference and Waveshare S3 use UART 1 with RX 17
and TX 18, MP10 uses UART 1 with RX 18 and TX 17, and P4 uses USB CDC
`303a:831a`.
Keep the same partition, router locators, roles, host and radio versions
and automatic route prefixes. Each locator must identify a router with
no child bits set. Router ID 63 is reserved.
MP10 and P4 are the only gateways.

Every 30 seconds the Mac sends two echoes each to the reference S3 and
Waveshare S3. Begin with 1,232 and 8 payload bytes respectively and
swap sizes every round. The wired source and Thread destination must
belong to different /64s and have nonzero interface identifiers.
Save unmodified numeric `ping6 --apple-time`
output on en0. Then MP10 and P4 each send a single 32-byte Thread echo
to the other's mesh-local address, in that order. Preserve the command,
reply, summary, completion and prompt. Collect health every 300 seconds
before the corresponding round, plus a final sample after the full span.

The timeline contains one JSON object per line, each with a UTC
`utc` timestamp. Record the mode, span and interval in seconds first.
Number both `sample` and `probes` events from zero. Record the latter
when all four commands finish and include their boolean `results`.
For example, the first round has keys `s1232`, `w8`, `m` and `p`.
End with `completed` true and a `probe_anomalies` count. The synthetic
[fixture](../tests/soak_report.py) shows the exact format.

```sh
python3 tools/soak_report.py soak private/soak --progress --wait-sample
python3 tools/soak_report.py soak private/soak
python3 tools/soak_report.py endurance private/endurance
python3 tools/soak_report.py soak private/soak --followed-by private/endurance --progress
python3 tools/soak_report.py soak private/soak --followed-by private/endurance
```

For candidates with host boot IDs, use the stricter combined replay
for final acceptance. Add `--build-root` when the retained images are
in a different checkout. Omit `--btmf` for the standard profiles.

```sh
python3 tools/soak_boot.py soak private/soak --btmf
python3 tools/soak_boot.py soak private/soak --followed-by private/endurance --btmf
```

This repeats the traffic and health checks and requires one matching
host boot ID after the router identity in both status polls around
every health sample. Each board must keep the same value through the
handoff. The report exposes only per-board `boot_id_coverage`. A
missing field from an image that prints it fails replay. Legacy images
without the field and `--progress` runs give diagnostics only and exit
1. The ordinary replay remains available for older evidence. A stable
host ID cannot establish that the radio stayed up between polls.

The `clocks` section reports whole-second uptime spans per board and
the minimum, maximum and last differences between elapsed uptime and
elapsed UTC. Uptime is rounded down at each sample. These offsets include
serial polling jitter. A negative `span_margin_s` indicates the duration
still missing on that board. `utc_span_margin_s` is the equivalent for the
host timeline. Allow a few extra seconds within the final 30-second
sample window and verify that all five clocks reach the target duration.

To inspect schedule margin without qualifying the run, use
`python3 tools/soak_clocks.py private/soak soak --final-delay 3`.
The last argument models the extra seconds before the final poll.
The report separates ordinary sample intervals from the delayed final
one. Whole-second quantization and variable console latency can both
produce a one-second step. Avoid projecting an oscillator rate from
a single step. For future collectors, completing the last sample at
least ten seconds later within its slot than the first sample completed
in its own slot covers the full permitted ten-second negative offset.
Completion must still occur before the 30-second slot closes. Verify
the actual UTC and board spans after collection.

For a timing sensitivity check, estimate how much the time between the
device read and host completion stamp could vary between polls. Try
several bounds, for example 250 and 500 ms.

```sh
python3 tools/soak_clocks.py private/current soak --final-delay 3 \
    --poll-skew-ms 250 --prior private/earlier
```

To see which polls set each bound, run the read-only diagnostic with
the same inputs. The poll skew argument is required.

```sh
python3 tools/clock_limits.py private/current soak --final-delay 3 \
    --poll-skew-ms 250 --prior private/earlier
```

Each board's `low.pairs` and `high.pairs` list the observations setting
the limits, including exact ties. Sample numbers start at zero in each
capture. `by_scope` distinguishes pairs within either capture from those
spanning both. A bound set by a pair spanning captures depends on the
same clock rate holding across the gap. Confirm that assumption before
using the projection. Only actual elapsed uptime counts for acceptance.

`--prior` is optional. Use it only for an earlier capture of the same
mode, same boots and polling order, with no host clock adjustment.
Check boot continuity independently for older images without boot IDs.
Even an interrupted run can supply complete timing observations. Its
traffic, sample count and duration never count toward the current run.

For every pair of ordinary polls, the model allows one second on either
side of the uptime difference for truncation, and the specified skew on
either side of the UTC difference. It intersects the resulting rate
ranges. `compatible=false` means no single constant rate fits those
assumptions. The rate is relative to the host clock. The range for
`modeled_margin_s` assumes the same rate over the planned duration
plus the final delay, equal first and last poll latency and no rounding
of the projected duration. A negative value warns of a possible short
run. The actual final whole-second readings decide the outcome.
Changing the final delay cannot correct an excessive difference
between host and board clocks during the run.

The `endpoint` section also accounts for whole-second readings. It
uses the first sample's actual lag plus the requested delay to predict
the final UTC stamp. `uptime_margin_s` gives the range of feasible
integer margins relative to the duration target. `allowed_margin_s`
retains only values compatible with the 30-second slot, duration and
ten-second clock agreement. The 330-second gap limit for a long run
is included once the penultimate sample is available. The separate
`seven_day` projection tests only clock agreement over 604,800 seconds
with unknown starting phase. For both projections `none`, `some` and
`all` describe the modeled values that fit. Neither qualifies a run.

### P4 duration shortfall

If the completed baseline soak failed, run
`python3 tools/soak_shortfall.py private/soak` to distinguish a P4-only
duration shortfall from other findings. It replays the original capture,
including the final footer and every probe. Exit zero identifies a
diagnostic case with P4 short by 1–10 seconds and no other findings.
The report always has `passed=false`. A passing soak, incomplete data,
lost traffic, another health issue or a clock difference outside the
permitted range will not match.

Preserve the original records and start a new 48-hour attempt in a
fresh directory if this occurs. Plan the final poll before collection.
For instance, delaying the sole terminal poll by 12 seconds leaves
two seconds beyond the allowed negative clock offset if the first
and last polls have equal latency. All original slot, interval, probe
and health gates still apply. Do not substitute a later reading for
the terminal sample. Start the week only after a full passing soak.

For a new collector, use [terminal_poll_ns](../tools/soak_capture.py)
to reserve time for the sole closing read. Record monotonic nanoseconds
at stage start, at completion of the first fleet sample and just before
the penultimate fleet read. Pass those as `start_ns`, `first_complete_ns`
and `previous_start_ns`. Supply `now_ns` and a positive `read_budget_ns`
covering all four consoles through the timeline stamp. Wait until the
returned monotonic time and recheck with a fresh clock before reading.
If the budget no longer fits, record a failed schedule. The helper
performs no I/O and leaves the existing collector unchanged.

The earliest start is the first completion plus the stage duration
and 12 seconds. With four-second reads this starts 16 seconds into
the last slot and finishes at 20 seconds. The budget must end before
30 seconds and within one interval plus 30 seconds of the prior
read's start. Replay still checks the actual UTC and device clocks.

An offline timing experiment used the 576 ordinary sample lags from
23–25 December as proxies for opening and closing read durations.
They ranged from 4.164703 to 4.459651 seconds. For each stage length,
all 331,776 ordered combinations fit the slot and interval with the
penultimate poll starting on schedule. At a hypothetical −10-second
device offset, the modeled margin was 6.165–6.460 seconds. Starting
12 seconds from the nominal slot instead gave 1.705–2.295 seconds.
Both schedules fit this sample. The lags include wake latency and
cannot bound future reads or clock drift.

### Progress and paired replay

The progress option reviews only closed health intervals. Wait until
two samples have completed. If a read overlaps serial writes, use
`--wait-sample` with `--progress`. After a validation error it waits
up to 31 seconds for a new complete sample marker, then retries once.
With `--followed-by` it watches the endurance timeline. An unchanged
sample count preserves the original error. Both progress and 60-second
`smoke` runs are diagnostic and exit 1 even when clean. A finished
`soak` requires 5,760 rounds and `endurance` requires 20,160. Exit 0
requires clean fleet health and complete matching traffic evidence.
An invalid or incomplete capture exits 2. Preserve failed attempts.

For a failed mesh echo, add `--diagnose-loss` to standalone
`--progress`. Each false mesh result requires a matching one-second
timeout in the CLI transcript. The report lists these in `mesh_losses`
with direction (`m` from MP10 or `p` from P4), round and surrounding
health interval. Only replies contribute to latency. Missing records,
mismatches and wired losses still fail replay. This option exits 1 on
valid diagnostic data and cannot qualify either stage.

#### First wired ping loss

For a live diagnostic when the first ping in a wired pair is lost,
run the following against the original capture.

```sh
python3 tools/soak_report.py soak private/soak --progress --diagnose-loss --diagnose-wired
```

Require the scheduled board and payload to be marked false, an explicit
sequence 0 timeout, a timed sequence 1 reply from that target, a 50%
loss footer and matching single-reply statistics. In each affected
interval the gateways must account for every request, zero denials
and exactly the corresponding reply shortfall. The report lists these
events under `probes.wired_losses`. Only received echoes contribute to
latency. A valid diagnostic exits 1 with `passed=false`. Incomplete or
contradictory evidence exits 2. This option cannot qualify a completed
run or supply the boundary for endurance.

On the physical soak started 23 December, Waveshare's 1,232-byte
payload in round 5259 produced that sequence. The second reply took
466.663 ms. Between samples 525 and 526, MP10 counted 40 requests
and 39 replies, P4 counted neither, and Waveshare's `ip_rx_err`
rose by one. In the local SDK, `otThreadGetIp6Counters` reads the
mesh forwarder counters. The receive failure increments at IPv6
reassembly drops, including timeout, list clearing or removal of an
unsecured message under buffer pressure. The five-minute counter
delta cannot identify the packet or distinguish these causes. The
interval had no MAC counter coverage. A future bench capture should
correlate fragment receipt and reassembly drops with the host sequence.

#### Fragment loss controls for wired echoes

The [timed Nexus experiment](../tests/nexus_fragments.py) sends two
1,280-byte IPv6 echoes one second apart after a short warmup echo.
It uses two border routers and two Thread peers. B forwards both
requests and both return paths point to B. The fixture injects at
the gateway's lwIP input and measures the reply at its OpenThread
callback. It checks that the reply also passes the lwIP forwarding
hook. It does not measure host Ethernet RTT or emulate the ESP peer's
host echo queue.

After building the radio-only return path, run the following from the
repository root with the lab environment loaded.

```sh
cmake --build build-ot-radio --target openbr-stop-path
python3 -B tests/nexus_fragments.py build-ot-radio --seeds 100
```

The runner adds observers to a temporary copy of the pinned SDK source.
It selects the first full-size echo by instance, ICMP type, identifier
and sequence, then follows the datagram tag and fragment offset. The
radio hook checks the MAC sequence through retries. The receiver records
the matching reassembly timeout before releasing the buffer. Only the
first full-size echo is impaired. Each row below covers 100 seeds in
each direction, with either request or reply selected.

| Selected fragment and action | First echo delivered | Sender IP errors | Receiver IP errors | Receiver MAC security errors |
| --- | --- | ---: | ---: | ---: |
| No impairment | Yes | 0 | 0 | 0 |
| Drop first transmission at offset 112 | Yes | 0 | 0 | 0 |
| Drop all 16 attempts at offset 0 | No | 1 | 0 | 0 |
| Drop all 16 attempts at offset 112 | No | 1 | 1 | 0 |
| Delay offset 112 by 1.2 s with link acknowledgment | No | 0 | 1 | 1 |
| Discard offset 112 at receiver before appending it | No | 0 | 1 | 0 |

Counts are per trial. In the last three rows one partial datagram
remained at both one and two seconds. It expired 2,007–3,001 ms
after request injection for request faults and 2,098–3,079 ms for
reply faults. Every second echo succeeded in all 1,200 trials,
149.600–173.920 ms to the gateway callback. No partial datagram
remained at four seconds.

In physical round 5259 all four boards had zero additional IP transmit
errors. Only Waveshare recorded a receive error. The two request-side
controls with link acknowledgment reproduce that pattern on the
simulated sender and receiver. Direct retry exhaustion also increments
the simulated sender's IP error counter. The physical closing poll came
27.254 seconds after round completion. Both bounding polls showed
zero reassembly messages and buffers on all boards. These snapshots
cannot rule out a temporary partial datagram. The missing MAC counters
and packet-level traces leave the physical cause unresolved.

For a future isolated pair, collect the sender's direct retry expiries
and the receiver's MAC security errors before and after the pair, if
the installed image exposes them. Sample reassembly depth before the
first request, near one second and after four seconds. Correlate the
peer and gateway traces by echo identifier and sequence. A security
error separated delay from discard in these simulations. A busy
network can add unrelated errors during the same interval.

#### Full-size peer output and fragment recovery

The [wired pair experiment](../tests/wired_echo.hpp) uses the same
four-node timed radio topology, with the request gateway and preferred
return gateway both B. After warmup the OMR peer uses locator-only
OpenThread echo handling. Each complete 1,280-byte request goes to a
separate lwIP instance. The output callback runs the pinned ESP netif
transmit code with simulated task locks, FIFO and wake notifications.
The fixture services host callbacks at millisecond boundaries. It checks
the peer's firmware trace and B's independent admission and return
traces, both checksums, and the complete echoed payload. The firmware's
32-byte echo queue history stays empty for these larger probes.

With the lab environment and radio build configured, run

```sh
cmake --build build-ot-radio --target openbr-wired-echo
python3 -B tests/wired_echo.py build-ot-radio --seeds 100
```

Each row covers 100 seeds. The second request starts exactly one second
after the first. Both requests passed gateway admission. Every second
reply reached B and passed the return hook. Times end at B's OpenThread
callback and exclude the host Ethernet path.

| First request or reply | Peer lwIP observation | First reply at B | Second RTT range (ms) | Peer IP receive errors |
| --- | --- | --- | ---: | ---: |
| Control | Output accepted | On time | 149.824–167.144 | 0 |
| Reject output before enqueue | Output error | Missing | 146.664–171.464 | 0 |
| Miss wake after enqueue | Output error | Late | 228.552–251.000 | 0 |
| Defer service after successful wake | Output accepted | Late | 228.552–251.000 | 0 |
| Delay request fragment 1.2 s | No request | Missing | 146.664–171.464 | 1 |
| Discard request fragment at receiver | No request | Missing | 146.664–171.464 | 1 |

For each seed the three missing-reply cases had identical second RTTs
to the microsecond. Only the last two produced an incomplete datagram
at one and two seconds and a matching reassembly timeout by four
seconds. The probes checked the first request's ICMP identity, tag,
and offset 112. The selected fragment completed successfully at the
sender on a single MAC attempt. Only delay added a MAC security error.
Neither node added IP transmit errors.
The five-minute polls in the physical soak cannot tie a receive
error to a specific request. These trials distinguish possible causes
under isolation and leave round 5259 unresolved.

A failed wake left the first reply in the queue. The second wake drained
both replies in order. The first arrived at B 1,146.664–1,171.464 ms
after injection. The ESP adapter maps notification failure to an lwIP
output error even though the queue retained the packet. This differs
from the forced pre-enqueue rejection, which never submitted a reply.

In a matched control the first notification succeeded, but the worker
waited until both replies were queued. Just before draining, this arm
had two pending wakes and the failed-wake arm had one. Both enqueue
times and both reply times matched to the microsecond in all 100 seed
pairs. A peer output result and wake count distinguish these two
simulated paths even when the gateway receives identical timings.

In physical round 5347, the first full-size Waveshare reply took
1,085.029 ms and arrived 74.884 ms after the timeout notice. The
second took 484.133 ms and arrived 409.149 ms after the first.
Between samples 534 and 535, MP10 forwarded all 40 requests and
40 replies. P4 forwarded none. All four boards had zero additional
IP transmit or receive errors. Both echoes arrived in order. The
physical timing falls outside the simulated missed-wake ranges and
the soak lacks per-packet output traces. This is a recovered timeout,
with no evidence establishing that a wake failed.

For a separate isolated two-probe capture, use
`tools/handoff_wire.py` with `--count 2 --size 1232`, the active
gateway in the new slot, `--return-router new`, and matching
`--ping`, `--peer-trace`, `--admit-trace` and `--return-trace` files.
For a late first reply with a peer error, add `--diagnose-peer-error`.
This requires a host timeout followed by both replies in order, a
first local output error, a second local success and both gateway
outputs. It always reports a diagnostic with `sustained=false`.
The normal check rejects this disagreement. A missing first reply
uses normal analysis and can have a macOS `nan` standard deviation
only with the first timeout and exact singleton RTT statistics.
The two capture cases were tested with synthetic Ethernet and
console evidence. No such synchronized capture exists for round 5259.

#### Recording full-size reassembly timeouts

On candidate Backbone TMF images, `lab fragtimeouts` reads an eight-entry
history without clearing it. The [firmware hook](../boards/frag_timeouts.cmake)
runs when OpenThread expires a partial IPv6 datagram, after removing the
reassembly metadata and before freeing the message. It reads 48 bytes
only if the filled prefix contains that much data. The
[recorder](../main/frag_timeouts.c) accepts a declared 1,280-byte
unicast IPv6 packet with a direct ICMPv6 echo request or reply, code
zero and an aligned incomplete offset. It stores no addresses or
payload bytes. The number of events saturates at 4,294,967,295.

The report is a single line. An empty history prints
`frag_timeouts total=0 entries=-`. Otherwise the entries run from oldest
to newest. Each starts with `r` for request or `p` for reply. The next
eight hexadecimal digits give milliseconds since boot modulo 2³².
Four digits each give the echo identifier, sequence, 6LoWPAN datagram
tag and next expected byte offset. Keep these raw records private.
The offline summary omits identifiers and timestamps.

```sh
python3 -B tools/frag_timeouts.py --before before.txt < after.txt
```

Verify image, board and boot continuity independently. The two files
must each contain exactly one report line. A decreasing or saturated
count, more than eight new events, or inconsistent retained entries
invalidates an exact delta. With no earlier reading the tool describes
only the retained events.

For the [isolated pair](#full-size-peer-output-and-fragment-recovery),
capture a baseline on the target peer and active gateway after warmup.
Take the closing readings at least four seconds after the second
request. Keep the route and trace windows stable until then. For a
missing first reply, use `tools/handoff_wire.py` with the same Ethernet
capture, host log, peer, admission and return traces plus
`--frag-snapshots BEFORE AFTER` from one board. Both requests must
have entered the new gateway. Only sequence 1 may have returned.
The diagnostic requires a single new expiry matching the ICMP
identifier and sequence 0. Interpret its direction as follows.

| Reading source | Expired header | Peer observation for sequence 0 |
| --- | --- | --- |
| Target peer | Request | No request observed at lwIP |
| Active gateway | Reply | Request received and local reply accepted |

The result includes the direction and next expected offset. This is
supporting evidence only. The partial message has no verified ICMP
checksum, unrelated traffic can reuse the identifier, and the log
does not establish the cause of expiry. A missing first fragment
can leave no history at all. A direct MAC retry failure, delayed
fragment and receiver discard can all leave a partial message.

For a future soak use `FragmentSampler` from
[soak_capture.py](../tools/soak_capture.py) on all four boards. In
the existing single console owner, initialize it once per retained ELF with
`fragments = FragmentSampler(board, image.read_bytes())`.
With the queue sampler above, call `fragments.collect(health, read)`
after successful queue sampling and before closing status. Without
queue capture use `fragments.poll(opening, read)`. Here `read` is the
same bounded board callback used by the queue sampler. Save the
returned text and check `fragments.error` every time. A supported
board adds one 200 ms read delay per poll. Do not retry a missed
sample on a later interval.

`soak_report.py` validates a complete series for each reporting board
and lists `frag_intervals_observed`. In a slow or missing probe's
`interval_frag_timeouts`, zero means no new matching header type in
a covered poll interval. A null value means unavailable evidence.
The standalone fleet report also lists covered intervals per board.
Paired replay checks retained history across the 48-hour to seven-day
handoff, including the wrapping timer. A falling total, incompatible
overlap or impossible timestamp invalidates the pair. The per-board
`handoff_frag_timeouts` and `handoff_queue_events` counts cover only the
interval between the last and first reads of each respective history.
One queue entry represents a processing step, so a single echo can
produce multiple entries. Queue-only captures are checked independently.
A count is null if either stage lacks that history or the interval is
ambiguous, including ring overwrite or counter saturation.
These counts cannot identify a particular probe or prove delivery during
the idle gap. Health counters and histories have different read times.

The 1,200 timed Nexus controls ran the firmware hook with a simulated
clock and an independent reassembly trace. All 600 partial losses
matched direction, time, identifier, sequence, tag and offset 112.
All 600 other trials left the history empty, including the first
fragment losses. Per-seed results and timing matched the previous
run. Synthetic captures separately exercised the two directions,
clock wrap, history rotation and rejection of incomplete records.
The physical 23 December soak ran older firmware and cannot supply
these records retrospectively.

#### Completed wired and mesh loss diagnosis

The paired-history watcher expects a single failed round. For a
completed 48-hour capture with a missing first wired echo, run
`python3 tools/soak_report.py soak private/soak --closed-loss --diagnose-wired`.
The replay requires a matching timeout, a successful second echo and
gateway reply counts consistent with the losses in each interval.
It also checks any mesh timeouts. The footer must count each failed
round once, including a round with losses on both transports. The
collector aborts on a fifth failed round. Extra records, a partial
capture or a handoff to another run invalidate this diagnosis.

A synthetic 5,760-round replay with a mesh loss in round 981 and a
wired loss in round 5759 produced a diagnostic report and exit status 1.
Changing the gateway reply deficit from one to zero or two invalidated
the evidence. The strict qualification check still rejects either loss.

#### Physical soak closure on 25 December

The 23 December baseline collector finished 5,760 rounds and 577
health polls per board. Strict replay rejected unsuccessful probes.
The completed wired and mesh diagnosis returned exit status 1 with
`passed=false`. The two failed rounds were 2762 (P4 to MP10 mesh
timeout) and 5259 (first full-size wired echo to Waveshare). MP10
counted 40 requests and 40 replies in the first interval and 40
requests and 39 replies in the second. P4 forwarded none in those
intervals. Four wired and four mesh replies took at least one second
and still counted as delivered.

| Clock | Observed span (s) | Margin over 48 h (s) |
| --- | ---: | ---: |
| Collector UTC | 172803.106804 | +3.106804 |
| Reference S3 | 172803 | +3 |
| Waveshare | 172804 | +4 |
| MP10 | 172803 | +3 |
| P4 | 172799 | −1 |

Waveshare recorded an increase in IPv6 errors. P4 failed the uptime
span. Progress replay uses a shorter minimum span, so it cannot
substitute for this closing check. The installed firmware supplied
neither P4 USB deltas nor complete Spinel counter coverage. Passive
routes covered 5,547 stable mesh windows and left 213 uncovered.
Both failed rounds had stable observed windows. Interface-index
verification was unavailable.

Replaying the two streams separately placed all the uncovered windows
at the beginning. The table bracketed rounds 2–5,759. The routing
socket bracketed rounds 213–5,759. Neither stream had an uncovered
window after its first covered round. Both losses therefore occurred
inside the common observation period. The missing interface index in
the legacy table still limits this result.

The original campaign stopped at strict replay. The separate clock
retry monitor rejected changed inputs before examining eligibility.
Five monitored analysis files changed during development. The
observer for the proposed week then exited because the monitor was
gone. Independent clock-only replay also rejected the two losses.
Neither retry nor seven-day collection started. Keep campaign tools
in a fixed checkout throughout future collections and run new
diagnostics separately on the saved data.

#### Compare overlapping route observers

The second observer stopped when the 48-hour campaign process exited.
Its intact partial event log has no closing marker. Its indexed table
has 606 samples over 630.088 seconds and one gateway throughout. The
table and events bracketed the last 20 mesh windows (5740–5759), all
stable. This short recording covers neither earlier loss.

```sh
python3 tools/route-expiry.py overlap "$TABLE1" "$EVENTS1" "$TABLE2" "$EVENTS2"
```

Replay compares decoded notifications in order, strictly within the
common span of both tables and both event streams. On 25 December all
40 matched over 620.141 seconds (19 host and 21 prefix lookups). The
largest receipt time difference was 325 µs. Only the second table
included the interface index. The two routing sockets observed the same
Mac. Repeated lookups can have identical fields, and both observers
could miss the same event. Keep the evidence diagnostic.

Check `same_ordered_payloads` in the JSON. A mismatch suppresses timing
and still returns a diagnostic report. Empty windows, duplicate streams
and invalid records fail replay. The `ended` flags distinguish complete
event files from interrupted recordings.

#### Isolate the campaign tools

Before a new run, export the reviewed revision once. Keep the retained
builds in their original location. Run this offline rehearsal with
the pinned SDK active and absolute paths for the build and evidence.

```sh
set -eu
umask 077
revision=$(git rev-parse HEAD)
mkdir -p build-host
frozen=$(mktemp -d "$PWD/build-host/soak.XXXXXX")
printf '%s\n' "$revision" > "$frozen/revision"
git archive -o "$frozen/source.tar" "$revision" tools tests
tar -xf "$frozen/source.tar" -C "$frozen"
(cd "$BUILD_ROOT" && python3 -EB tools/qualify_fleet.py --check)
python3 -EB "$frozen/tests/timed_fleet.py" --fleet "$BUILD_ROOT" \
    --report-sha256 "$EXPECTED_REPORT_SHA256"
```

Point the owner's imports, subprocesses and input checks at this same
frozen tools directory for the entire campaign. Keep the owner scripts
fixed too. An owner that derives `tools` from its own path still needs
the correct layout. Setting `PYTHONPATH` alone does not change an
explicit path. For the independent observer, use
`"$frozen/tools/watch_soak.py"` with
`--build-root "$BUILD_ROOT" --btmf --require-boot-ids` for the
BTMF candidate. Do not change the source of an in-progress campaign.

#### Completed mesh loss diagnosis

After a 48-hour collector closes with exactly one mesh timeout, run
`python3 tools/soak_report.py soak private/soak --closed-loss`.
This checks all 5,760 rounds, the closing sample and completion footer
with one anomaly. It requires the matching CLI timeout and rejects
extra probe records. Unlike a progress snapshot, it checks uptime
against the full 48 hours. Inspect `health_issues` and each board's
`clocks` entry for an additional duration shortfall. A valid diagnostic
exits 1 with `passed=false`. Incomplete or inconsistent evidence exits 2.
Keep this report separate from the retry and endurance handoff.

To compare losses across forwarding configurations, run
`python3 tools/soak_paths.py soak private/soak --progress --diagnose-loss`.
The `mesh_by_wired_target` table counts attempts and confirmed losses
by mesh destination. For example, a P4 CLI request goes in the MP10
bucket. Each interval uses the destination's wired forwarding counters.
`both` means it carried all requests and replies, `neither` means zero
of each, and `requests_only` and `replies_only` require all packets in
the indicated direction and none in the other. Any partial share goes
under `mixed`. A five-minute interval contributes ten attempts per
destination. The table cannot identify which leg of an echo failed
or demonstrate that forwarding caused a timeout.

For a completed failed 48-hour capture with verified wired losses run

```sh
python3 tools/soak_paths.py soak "$RUN" --closed-loss --diagnose-wired
```

The command checks the full collector timeline and requires the wired
reply deficit in the same interval as the lost probe. It reports
`passed=false` and preserves health issues. Exit zero means the
diagnostic ran. Never use it to authorize a seven-day run.
The lower bound counts replies that exceed requests on their gateway.
The upper bound matches as many replies as possible to requests on the
opposite gateway. Neither bound assigns an unanswered request a path
back. Intervals with missing replies are counted separately.

In the 23–25 December run MP10 counted all 23,040 requests and 23,039
replies. P4 counted neither. The bounds were both zero split pairs,
including the interval with one missing reply. The other 575 intervals
had complete same-gateway counts. In the earlier interrupted run both
bounds were 4,640 split pairs across the 116 complete intervals. These
counts assume isolated probe traffic. They cannot identify a particular
packet or establish the point of loss.

Use `--followed-by` to verify a handoff between completed runs.
Both stages must pass against the same four ELFs. The seven-day run
must start after or at completion of the 48-hour run. The last and
first health samples may be at most 330 seconds apart. Each board's
whole-second uptime must advance by 1–330 seconds and match that
interval within ten seconds. A same-second poll fails even if the
host clock advanced. Topology
and forwarding counts must hold steady across the idle interval.
Combined health replay checks reset history, counters and watermarks.
Steady fleet replay rejects increases in `mle_part_chg`, `mle_detached`,
`mle_child`, `mle_router` and `mle_leader` within or between stages.
This catches a temporary departure and return to the same visible
topology. An attach attempt or MAC retry alone is diagnostic. Standalone
recovery analysis permits expected changes during deliberate faults.
The controller address and all four probe destinations must match in
collector order across both stages. The report omits these addresses.
`mesh_sequences_continuous` indicates whether both 16-bit mesh echo
sequences continued across the handoff, including wraparound. A gap
warrants investigation. Other OpenThread echo requests can advance the
same counter between runs, so this flag alone does not determine a pass.
The output reports `unobserved_gap_s` separately. No traffic coverage
is inferred during that gap.

With both `--followed-by` and `--progress`, the soak must already have
passed. Only the seven-day segment may be in progress. The checker
evaluates the same boundary conditions after the first two follow-up
samples. It always returns diagnostic status, even if given two full runs.

For a running soak with at least two complete samples, an independent
file observer can check both the first handoff interval and final result.

```sh
python3 tools/watch_soak.py private/soak private/endurance private/paired-reports
```

For firmware with boot IDs, add `--require-boot-ids` to that command.
The observer uses `soak_boot.py` for the initial checkpoint, completed
soak, first follow-up interval and final paired replay. It stops before
publishing a checkpoint if any board lacks coverage or changes ID in
the observed span, including the handoff. Verify all four entries in
`boot_id_coverage` are true. Only the final report covers both full
stages. The [paired fixture](../tests/soak_report.py) also rejects
an altered router event retained across two independently passing
stages before publishing `handoff.json`. If the observer ran without
the flag, run the separate
paired boot replay above before accepting a boot-capable candidate.

Use a new report directory outside both capture directories. The observer
does not start either collector or contact the boards. It writes the
initial `checkpoint.json`, the independently qualified `soak.json`,
then diagnostic `handoff.json`. It writes `final.json` only after both
full runs pass together. It checks the completed soak again at the
handoff and at final replay. It checks each complete probe record for
both mesh results and the alternating wired payload sizes while waiting.
A result mismatch stops the observer with exit code 2 and identifies
the round, mesh direction or wired target and payload size. Check the
probe transcripts to distinguish a timeout from a collection error.
The collector can continue after the observer exits.
At replay boundaries it checks the file identities and SHA-256 digests
of previously observed bytes in the timeline, both probe transcripts and
all four board logs. Active files may grow. Once a stage finishes, its
files must remain unchanged. The observer keeps this history in memory
from launch, so restarting loses earlier comparisons. It stops on
invalid evidence, a stalled timeline or a missed deadline. Deadlines use the event
time so a later poll can still recognize an on-time marker. If replay
encounters a partial board write, the observer retries once after 31 seconds
only if another sample has closed. The observer cannot
interrupt the collectors. Keep the original logs for manual replay if
the observer exits during a write or the host restarts.

If one isolated mesh timeout has already invalidated the active soak
and a separate collector will retry it, monitor that retry independently.

```sh
python3 tools/watch_soak.py private/retry private/week private/retry-reports --after-loss private/prior
```

Start after a sample closes around the timeout. The observer records
`prior-checkpoint.json` and waits for the original completion marker.
It requires one matching timeout in the same direction and round, no
health issues, full UTC and board spans and a single anomaly in the
footer. It keeps this result diagnostic in `prior-failed.json`.
The new soak must start within five minutes of that marker in its own
directory. Only the new pair can produce a qualifying result. The
observer never launches a retry or changes the running workload.

The checker compares Mac reply times in America/Los_Angeles with UTC
round completion, checks both payload streams and matches the wired
endpoints to the announced prefixes. Both sequential mesh round trips
must fit after the last wired reply with 5 ms of clock tolerance.
It sums forwarding deltas across
the two gateways because requests and replies can use different paths.
The `wired_interim_timeouts` count flags a macOS timeout notice for the
first sequence followed by both replies. A recovered pair must have
consistent send and receive timing, both sequence numbers, matching
round-trip statistics and a final 2/2 summary. Such a pair counts toward
delivery and still indicates a delay of at least one second. Missing
replies or a loss summary invalidate the capture.

The live macOS capture included a `nan` standard deviation for a pair
of identical printed RTTs. The soak verifier accepts this literal only
when both measured RTTs, minimum, average and maximum agree exactly
and all packet, timestamp and delivery checks pass. It flags each such
pair under `wired_equal_rtt_nan_stddev` with the zero-based round,
payload size and RTT. The observed values feed the latency report.
No standard deviation is inferred for the original unrounded samples.
Recovery trial parsers still require numeric summaries.

The combined report also checks the order of the two wired commands
and the earliest permissible reply time against the scheduled round,
preceding completion and any health sample. It allows 5 ms of timestamp
skew when estimating send times. It rejects wired RTTs outside the
collector's 17-second process window and mesh RTTs over its 1.3-second
CLI wait. Both wired requests share one process. Even with an interim
timeout notice or reversed reply order, less than 17 seconds must
elapse from the inferred sequence 0 send to the last observed reply.
Synthetic captures passed at 16,999 ms and failed at 17,000 and
17,500 ms even when each individual RTT was under the limit.

Under `probes.latency`, each wired peer and payload size has its own
count, nearest-rank p50, p95, p99 and maximum RTT in milliseconds.
The two mesh directions are separate. Stream names depend on the fixed
collector order above. The `wired_at_least_1s` count includes delayed
second replies even when ping6 printed no notice. This is diagnostic
and does not impose a one-second delivery deadline.

`by_payload_order` separates rounds with the 1,232-byte payload on the
S3 from rounds with it on Waveshare. It counts all replies of at least
one second and all confirmed mesh losses before the detailed lists
are capped. Each round has four wired and two mesh attempts.
`wired_slow_rounds` counts rounds with at least one slow wired reply.
`shared_outlier_rounds` counts those rounds that also had a slow or
missing mesh reply. The payload order alternates every 30 seconds,
so this comparison cannot distinguish a size effect from timing or
device-specific effects.

#### Wired reply overlap

`tools/soak_deadlines.py` lists every pair containing an RTT of at
least 1,000 ms under `wired_slow_pairs`. The deadline bins separately
count replies strictly later than each deadline. `overlap_us` measures
the first receipt minus the second send, estimated by subtracting RTT
from the second receipt. Within ±5 ms the answer is uncertain. This
band follows the collector consistency check and does not guarantee
timestamp accuracy. A negative `receipt_gap_us` means sequence 1
arrived first. A changed hop limit cannot by itself identify a route.

Controls use the same board, payload and polling phase within the
selected rounds of that capture, with all four wired RTTs below one
second. `peak_other` compares the other board's larger RTT with the
same statistic in controls. The boards are probed sequentially.

On 24 December, replay with `--fixed-waits` gave the following results.

| Capture | First rounds | Slow sequence 0 | Slow sequence 1 | Other board above matched p95 |
| --- | ---: | ---: | ---: | ---: |
| 22 December | 1,160 | 3 | 5 | 0/8 |
| 23 December | 4,820 | 1 | 2 | 0/3 |

All four slow first replies arrived 14.040–89.325 ms after the
estimated second send. In the other seven pairs, the first reply
arrived at least 533.067 ms before that send. A ±10 ms band gives
the same result. All 11 pairs retained reply order and hop limit.
The closest two receipts were 25.378 ms apart. These host timestamps
cannot isolate a radio stall, buffering or a host scheduling delay.

#### Time after slow wired replies

Run `python3 -B tools/soak_gaps.py soak "$CAPTURE" --rounds 5560`
against the 23 December capture. This diagnostic replays the validated
progress prefix, retains health issues and cannot qualify a run. It
measures from the last receipt in each pair, even for reordered replies.
For S3 the endpoint is the first Waveshare send estimated from its
receipt and RTT. If that reply is lost the gap is unavailable. For
Waveshare the endpoint is round completion, including both mesh waits.

Controls within two hours on either side match board, payload and poll
phase. They require four subsecond wired replies and both mesh successes.
The table uses microseconds and nearest-rank p95. The final window
ends early at the selected prefix boundary.

| Round | Board | Outcome | Gap | Controls | Median | p95 |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 762 | S3 | Late | 34,514 | 47 | 39,868 | 43,267 |
| 1028 | S3 | Late | 39,580 | 47 | 38,200 | 53,734 |
| 1223 | Waveshare | Late | 2,825,150 | 46 | 2,833,607.5 | 2,842,213 |
| 5259 | Waveshare | First reply missing | 4,400,579 | 47 | 2,836,208 | 2,841,502 |
| 5347 | Waveshare | Late | 2,839,245 | 45 | 2,836,519 | 2,841,593 |

All four late pairs finished below the matched gap p95, as did all
eight in the first 1,160 rounds of 22 December. The single loss had
a 1,564,371 µs excess over its median. The interval includes time
waiting for ping6 to exit after partial delivery. Without a timestamp
for that exit, this excess cannot be assigned to the mesh or host.

#### Record collector call times

For a future capture the existing console owner can use
`tools/soak_calls.py`. Open a new private `calls.jsonl` in exclusive
creation mode once per run. With `tools` on the Python path, create
`timing = soak_calls.Round(index)` for each zero-based round. Wrap
the existing calls in order, preserving the route checks, arguments,
transcript writes and success criteria between calls.

```python
# Inside the wired loop, board is "s3" then "waveshare".
result = timing.run(board, subprocess.run, command, text=True,
                    capture_output=True, timeout=17)
# Inside the mesh loop, board is "mp10" then "p4".
response = timing.run(board, get, key, mesh_command, 1.3)
# After both transcripts are written, use the returned UTC value unchanged.
utc = timing.finish(calls_stream)
print(json.dumps(dict(utc=utc, probes=index, results=results)), file=timeline, flush=True)
```

The wrapper records UTC and monotonic times around each host call and
the wired return codes. It omits commands, responses and addresses.
Exceptions propagate and leave the round unfinished. A partial ping
can exit successfully, so keep the packet counts as well.

Run `python3 -B tools/soak_calls.py soak "$CAPTURE"` for diagnostics.
Replay checks each round through the last closed health interval.
It requires the exact timeline completion, ordered calls, clocks
agreeing within 5 ms per round, wired receipts inside the call and
enough time for each mesh reply or timeout. It reports slow or lost
rounds only. For Waveshare, `after_receipt_us` measures from the last
observed reply until the host receives the subprocess result. MP10's
`since_previous_return_us` measures the gap until the first mesh call.
These host observations include scheduling overhead.

Two synthetic controls kept the last reply and first mesh call 500 ms
apart. Replay distinguished a 100 ms wait followed by a 400 ms gap
from a 400 ms wait followed by a 100 ms gap. The 23 December capture
lacks this log, so its original delay remains unresolved.

#### Compare the elapsed time around mesh timeouts

For collectors with two fixed 1.3-second console waits, pass
`--fixed-waits` to `tools/soak_deadlines.py`. It rejects a window shorter
than 2,595 ms in any selected round, allowing 5 ms of clock skew.
This includes successful controls. Both physical captures passed this
check over the 1,160 and 4,200 rounds in the IP activity comparison.

Run `python3 tools/soak_deadlines.py soak private/soak --rounds 3600`
to compare a fixed prefix of a validated capture. Omit `--rounds` for
all closed intervals or add `--btmf` for retained Backbone TMF builds.
Each `mesh_timeout_windows` entry covers one round, even when both mesh
commands timed out. It measures microseconds from the last wired reply
to round completion. The two CLI commands each use a fixed 1.3-second
collection wait. Their RTTs and timeout periods fall inside those waits.
Subtracting them would bias the comparison.

Controls are successful mesh rounds in the same capture with matching
payload order, position in the health polling cycle and interim wired
timeout notices on each board. The summary is null without a match.
A normal window argues against an unusually long collection cycle.
It cannot rule out a stall within a fixed wait or distinguish a lost
request, lost reply or late delivery. These diagnostics do not change
the zero-loss requirement.

`preceding_wired` compares each of the four wired RTTs in the timeout
round against the same board and sequence in those controls. The
`peak` entry compares maxima across the four probes in each round.
`at_least_as_large` includes ties. The control group and RTT order
remain the same if the two replies arrive in reverse order.

Physical replay on 24 December used the first 1,160 rounds of the
22 December capture and the first 3,960 of the 23 December capture.

| Timeout round | Wired peak (ms) | Control median (ms) | Control p95 (ms) | Controls at least as high |
| --- | ---: | ---: | ---: | ---: |
| 981 | 458.590 | 435.514 | 454.036 | 3/115 |
| 2762 | 472.834 | 476.350 | 492.187 | 330/395 |

The Waveshare sequence 1 reply in round 981 took 458.590 ms.
Only one matched sequence 1 reply took as long or longer. All four
RTTs in round 2762 fell below their respective control medians.
The two losses therefore lack a consistent preceding wired slowdown.
This comparison cannot detect interference during the mesh probes.

#### Mesh timing around timeouts

Run `python3 tools/soak_deadlines.py soak private/soak --fixed-waits --rounds 4270`
to compare the previous, current and next rounds in `nearby_mesh`.
The replay on 24 December used 1,160 rounds for the 22 December
capture and 4,270 for the 23 December capture. Rounds are 30 seconds
apart. The adjacent peak is the maximum of the four mesh RTTs in the
previous and next rounds. The surviving probe in each timeout round
took 36 ms and is reported separately. A timeout has no measured RTT.

| Physical timeout | Adjacent peak (ms) | Control median (ms) | Control p95 (ms) | Controls at least as high |
| --- | ---: | ---: | ---: | ---: |
| 981, MP10 to P4 | 35 | 36 | 39 | 110/115 |
| 2762, P4 to MP10 | 47 | 36 | 42 | 19/425 |

Controls match polling phase, payload order and all six wired timeout
notice flags across three rounds. They exclude windows overlapping
a loss window. Missing neighbors or an adjacent loss give null context.
Without a match, the measured RTTs remain available with null controls.

The 47 ms reply was from P4 to an MP10 probe in the previous round.
Only 8 of 425 controls reached 47 ms in that slot (p95 37 ms).
The earlier loss lacked a comparable slowdown. This retrospective
comparison examines several slots and uses the following round, so
it establishes neither a predictor nor a cause of packet loss.

The `local_mesh` field uses the same matched controls within two hours
on either side of the timeout, measured between validated round
completion times. A side is marked `truncated` if the selected capture
does not extend that far. The two sides are reported separately.
With `--fixed-waits --rounds 4600` on the 23 December capture, the
47 ms observation before round 2762 exceeded the 40 ms p95 of 24
earlier controls and the 35 ms p95 of 23 later controls. One earlier
and no later control reached 47 ms. Both medians were 34 ms. The
previous-round MP10 probe before round 981 took 35 ms. Four of 23
earlier and four of 17 later controls reached that value in the
1,160-round replay. The later window there is truncated.

#### Compare IP activity across complete poll intervals

Run `python3 tools/soak_activity.py soak private/soak --intervals 420`
for the first 420 closed intervals. Omit the limit for all closed
intervals. Add `--btmf` for retained Backbone TMF builds. Each failed
interval appears once, including when several probes failed. Controls
must have no mesh losses, the same starting payload order and identical
request and reply counts on each gateway. A missing IP delta excludes
that board from the comparison. The fleet comparison requires all four.

On 24 December we compared the 22 December capture through round 1159
and the 23 December capture through round 4199. Each failed interval
had one of eight successful IP transmit or receive counts strictly
above its own nearest-rank 95th percentile. Neither had an IP error.

| Timeout round | Samples | High count | Observed | Control median | Control p95 | Controls at least as high on this counter | Controls above any of eight thresholds |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: |
| 981 | 98–99 | S3 transmit | 53 | 46 | 52 | 4/115 | 15/115 |
| 2762 | 276–277 | MP10 receive | 123 | 119 | 122 | 16/419 | 31/419 |

`fleet_counts_above_p95` compares the number of elevated counts with
that in each complete control using the same eight cutoffs. The two
elevations involve different boards and directions. Five-minute totals
include other traffic and cannot locate a packet or establish a cause.
Neither capture provided usable MAC counters in the affected or following
interval. Both remain failed runs.

For an interval with one timeout and both endpoint counters,
`reply_counts` pairs successful transmissions at the expected reply
sender with successful receives at the requester. `same_pair` counts
intact controls with both values equal. `both_one_higher` counts
controls with both values exactly one higher in the same interval.
Neither count assumes a particular cause of the loss.

| Round | Selected intervals | Expected reply | TX / RX | Controls | Same pair | Both one higher |
| ---: | ---: | --- | --- | ---: | ---: | ---: |
| 981 | 116 | P4 to MP10 | 92 / 121 | 115 | 0 | 0 |
| 2762 | 460 | MP10 to P4 | 85 / 82 | 459 | 3 | 1 |

The second capture includes both patterns in successful intervals.
The earlier capture has fewer controls and neither pattern. The
[responder experiment](#suppressing-one-mesh-reply) shows why aggregate
counters can overlap across different outcomes.

#### Compare passive route observations

Start both observers before the first round. For a new run, record
`started = time.time()` immediately before launching the table observer,
start the routing socket once the first table sample is complete and
wait for a heartbeat. Have the owner check both private files before
starting the workload. Use the expected lab OMR and unscoped link-local
gateway from the inventory. The following function only reads the logs.

```python
import socket
from soak_routes import observer_preflight

observer_preflight(table_path, events_path, started=started,
                   prefix=omr, gateway=expected_gateway, interface="en0",
                   index=socket.if_nametoindex("en0"))
```

The latest table sample must be at most three seconds old and the
heartbeat at most 15 seconds old. The check rejects ended captures,
conflicting lookups, mutations, a different interface index and
unexpected gateways. It checks startup only. Keep both observers
running past the final round and verify coverage on replay.

On 25 December the four USB serial identities matched the inventory
without opening a console. In a read-only rehearsal on `en0`, preflight
found 12 table samples and one heartbeat. The completed capture had
28 samples spanning 27.640 seconds, with a maximum gap of 1.040 seconds.
Three local route lookups for each saved peer selected MP10. All six
events matched the surrounding table samples and the interface index.
Darwin returned prefix records, so the event stream alone cannot tell
the two peers apart. No ping or withdrawal was attempted.

When the Mac runs one `route get` before each two-ping command, compare
the validated wired observations with the passive route table and routing
socket logs from the same Mac. Omit `--progress` for a finished run.

```sh
python3 tools/soak_routes.py soak private/soak private/table.jsonl private/events.jsonl --progress
```

The diagnostic reconstructs each send time from its own reply timestamp
and RTT, even when sequence 1 arrives first. It checks the 17-second
process window from the first inferred send. The lookup window begins
at the scheduled round or health completion for S3 and at the final S3
reply for Waveshare. It ends 5 ms after the estimated sequence 0 send.
The table must show a single unchanged next hop from the preceding
sample through the sample after the last reply. A recorded route
mutation during the reply wait also invalidates that comparison.

Each `lookup_pairs` entry counts commands. The latency groups count
individual replies. A sole successful matching GET can identify the
exact `host` or just the OMR `prefix`. The latter lacks the requested
peer address. Uncovered, missing, ambiguous, conflicting and unstable
observations stay separate. The socket log lacks caller identity.
Unrelated lookups may coincide with probes, and transitions between
samples can escape detection. Inspect `interface_index_verified` before
comparing logs across interface changes. Collect an independent Ethernet
tap to determine the actual packet paths.

### Inspect route observations around a failed mesh probe

For a confirmed timeout, use the standalone diagnostic on closed
intervals. The timeline and CLI transcript must agree on the missed
probe. By default, wired pairs require both replies. The tool checks the
complete latency summaries against the mixed traffic replay.

```sh
python3 tools/soak_routes.py soak private/soak private/table.jsonl private/events.jsonl --progress --diagnose-loss
python3 tools/soak_memory.py soak private/soak --progress --diagnose-loss
```

`mesh_windows` counts rounds from the final wired reply through
the recorded completion of both mesh commands. This window includes
collector overhead. Both passive logs must bracket it strictly.
A stable window has one unchanged sampled gateway, no observed route
mutation and no conflicting GET. A missing bracket is uncovered.
`mesh_coverage.table` and `mesh_coverage.events` give each observer's
covered and uncovered counts and first and last covered round (zero
based, null when empty). Coverage includes unstable windows.
`mesh_losses` includes each failed direction, the window classification
and the preceding lookup class for each wired pair. The wired lookup
classes apply to the whole command. The `by_sequence` arrays separately
count its first and second probes, even if the replies arrived in
reverse order. `over_500_ms` counts replies strictly beyond the
simulated slot deadline. A slow reply still counts as delivery.

The routing socket describes the Mac’s wired routes. A mesh-local
probe between two routers does not use that route. These observations
can identify coincident host route changes but cannot diagnose a
radio loss or establish which gateway forwarded a specific packet.

### Route and latency context for a missing first wired reply

For a corroborated sequence-zero loss, add the wired diagnostic flag.
The route replay checks the whole interval from the earliest possible
command start through the second receipt. For Waveshare this starts at
the last S3 receipt. The first send, lookup attribution and spacing
remain unknown. Only complete pairs enter lookup and spacing totals.
The second RTT appears in `wired_losses` and also in `slow_replies` if
at least one second. Neither diagnostic can qualify a run.

```sh
python3 tools/soak_routes.py soak private/soak private/table.jsonl private/events.jsonl --progress --diagnose-loss --diagnose-wired
python3 tools/soak_neighbors.py soak private/soak --rounds 5630
```

Through round 5629 of the 23 December physical run, the observers
bracketed 5,417 stable mesh windows and left 213 uncovered. Both
the mesh timeout in round 2762 and the wired loss in round 5259 had
stable windows. The capture lacks independent interface-index
verification. Of 11,259 complete wired pairs, 3,809 had a host lookup,
7,024 a prefix lookup and 426 lacked coverage.

The neighbor comparison uses the other reply in each affected pair
and the maximum RTT in each of the two preceding and two following
pairs on that board. Controls match capture, board, payload and poll
phase within two hours of round completion. Each control needs five
consecutive rounds with all wired RTTs below one second and both mesh
replies in every round. The optional round limit selects a prefix
after validation. Health warnings cover the full validated run.
Truncation flags describe the recording span. The first two and last
two rounds cannot center complete control windows.

Across the first 1,160 rounds on 22 December and 5,630 on 23 December,
12 late pairs and one loss each had 35–47 controls. Three events had
truncated time horizons. Three of 13 companion RTTs and three of 52
neighbor peaks exceeded their respective control 95th percentiles.
These are descriptive comparisons with overlapping windows.

For round 5259, 42 of 46 control second replies took at least as long
as the observed 466.663 ms. The same-size peaks one minute either side
were 473.832 and 472.939 ms. The small-payload peaks 30 seconds either
side were 42.513 and 42.400 ms. All four fell below their control
95th percentiles. This sampling could miss a brief stall between probes.

### Alternating mesh delays after the P4 timeout

In the same two physical prefixes, `mesh_runs` groups missing or
at least 1,000 ms replies from the same initiator every second
round, when the wired payload order repeats. A faster reply in that
order ends a group. The two captures had seven affected probes and
only one group longer than a single probe.

| Round on 23 December | S3 wired payload (bytes) | MP10 initiated (ms) | P4 initiated (ms) |
| ---: | ---: | ---: | ---: |
| 2761 | 8 | 47 | 37 |
| 2762 | 1232 | 36 | timeout |
| 2763 | 8 | 37 | 34 |
| 2764 | 1232 | 35 | 1008 |
| 2765 | 8 | 33 | 35 |
| 2766 | 1232 | 31 | 1005 |
| 2767 | 8 | 34 | 36 |
| 2768 | 1232 | 36 | 1009 |
| 2769 | 8 | 39 | 36 |
| 2770 | 1232 | 35 | 33 |

The CLI recorded all three late replies as successful. The other
isolated events were P4-initiated probes at 1,010 ms and
1,016 ms in rounds 338 and 2651 of the respective runs, and the MP10
timeout at round 981 on 22 December.

`mesh_events` compares the smaller RTT and signed difference
(MP10-initiated minus P4-initiated) in the two rounds on either side
of a timeout with the corresponding control slots. In round 2761
the smaller RTT of 37 ms exceeded all 47 control minima. One control
difference reached at least 10 ms. Neither RTT measures one-way
delay. Payload order and the one-minute cadence coincide here, so
this observation cannot separate a traffic effect from a periodic
delay. The [payload crossover](#payload-order-crossover-in-nexus) tests that distinction under controlled load.

#### Did the collector slow down with the P4?

```sh
python3 tools/soak_blocks.py soak private/soak --fixed-waits --rounds 5660
```

Use this only with two fixed 1.3 s command waits per round. The tool
subtracts 2.6 s from the time between the final wired receipt and
round completion. The RTTs occur inside those waits. It finds four
timeouts or replies of at least one second from one initiator every
other round, with three intervening subsecond replies. Control blocks
start within two hours at the same poll phase and payload order and
have 42 subsecond replies each. An incomplete Waveshare pair can add
a host wait after the final receipt, so the tool withholds that
round's timing rank and the block's aggregate timing ranks.

Through round 5659 on 23 December, only rounds 2762–2768 matched.
The four affected rounds averaged 2.520 ms less residual time than
the intervening rounds. The median contrast across 47 controls was
−1.284 ms. The largest affected residual was 241.104 ms, below the
control median of 241.176 ms. All 14 wired pair peaks stayed within
their respective control 95th percentiles. A delay within the fixed
wait remains possible.

#### Replies credited after the ping timeout

The pinned OpenThread ping sender timestamps the request before
sending and starts its timeout after sending. A matching reply can
count while the timer is still scheduled. The timer handler and
reply handler can therefore give different outcomes at the same
observed arrival time.

Run `python3 tests/echo_alarm.py build-ot-radio --seeds 100` or use
`build-ot-return`. Both builds ran with TREL disabled for this test.
The simulated responder submits a buffered lwIP reply at +1,005 ms.
At +999 ms the intervention reschedules the sender's shared platform
millisecond alarm for +1,100 ms. The comparison leaves it alone.
In each build all 100 pairs delivered replies to the ICMP observer
at +1,005 to +1,007 ms. Arrival times matched in 99 pairs. Only the
deferred runs credited the replies. The next ordinary ping succeeded
in both cases. This exercises all timers sharing the sender alarm
and does not identify a physical cause or measure actual alarm lag.

#### Payload order crossover in Nexus

Run `python3 tests/mesh_load.py build-ot-radio --crossover --sweep`
after the radio build. Each of 100 seeds runs both payload schedules
on three paths, with two initiator orders and three timing modes from
the [four-node load test](#four-node-forwarding-load-and-mesh-latency).
The checker verifies the final wired payload in every round. Deltas
subtract the small-final schedule from the large-final schedule at
the same seed, round, path, initiator order and timing mode. Both
peers change payload size and earlier traffic history also changes.
After-reply mode starts a probe when the last reply exits, so that
mode can change the first probe's start time.

All 3,600 simulated runs delivered 72,000 mesh replies and 148,800
wired replies, including four extra full-size probes per handoff run.
No direct retry budget expired. In overlap mode the larger final
payload increased the first mesh RTT in all 6,000 matched rounds.

| Path | B first, median increase | A first, median increase |
| --- | ---: | ---: |
| Same | 83 ms | 79 ms |
| Split | 79 ms | 84 ms |
| Handoff and restoration | 80 ms | 80 ms |

For each path and initiator order the first probe's median change
was zero in serial and after-reply modes. The second probe's median
change was zero in all modes and its largest RTT was 19 ms. In
1,200 paired transitions, changing the payload schedule never changed
whether both peers selected the new gateway by demotion. Mesh probes
in rounds 3 and 7 precede promotion. Rounds 4 and 8 follow the change.
The simulated first-probe delay does not reproduce the physical
second-probe delays. The model omits the host and Spinel scheduling
of the installed boards.

### Match mixed traffic to an independent Ethernet tap

Use a synchronized tap on the Mac's Ethernet segment after checksum
offload. Capture full Ethernet frames in classic pcap format without
FCS. Limit the observation to the lab Mac and the two Thread echo
peers. Preserve both directions and any VLAN tags. Record capture drops
and the three independently verified MAC addresses privately. Do not
change the active collector or interrupt an existing run for this check.

The tap may cover just part of a long run. Choose complete intervals
bounded by health polls. For example, to cover the ten rounds after
poll 12 and before poll 13 of a five-minute workload, provide a capture
containing exactly those 40 wired requests and their replies.

```sh
python3 tools/soak_tap.py soak private/soak private/interval12.pcap \
  --macs "$HOST_MAC" "$MP10_MAC" "$P4_MAC" --first 12 --stop 13 --progress
```

Poll numbers start at zero. Omit both bounds for the entire validated
run and omit `--progress` after collection finishes. Use `--btmf` and
`--build-root` as for the mixed replay. Extra echo pairs outside the
selected range fail the check. Each pair must match the host transcript
in peer, payload length, reply order and hop limits. The checker allows
100 ms of arrival clock difference and 20 ms of RTT difference, as in
the handoff replay. It compares the full request and reply payload,
including for a delayed sequence 0 that follows sequence 1.

`paths` counts requests by ingress and reply gateway. Each gateway's
counts must agree with its firmware counters in **each** interval.
`slow_replies` shows both RTTs and the Ethernet path if either RTT is
at least a second. Inspect radio counters and peer observations separately.
The tap cannot identify where time was spent inside the Thread mesh,
and a successful diagnostic alone cannot qualify an endurance run.

`slowest_wired_at_least_1s` shows up to ten such replies in descending
RTT order, with earlier rounds first for ties. Each entry contains the
other reply's RTT, the pair's timeout flag, both later mesh RTTs and
the gateway counter deltas between the enclosing health samples.
The corresponding `slowest_mesh_at_least_1s` entries and diagnostic
`mesh_losses` include both preceding wired pairs and the opposite
direction's RTT if available. A timeout has no RTT. Each event includes
`interval_ip`, `interval_mac`, `interval_echo32` and `interval_rcp` for all four boards.
The `echo32_intervals_observed` totals exclude gaps, counter decreases,
missing readings and reset boundaries.
IP deltas require every IP counter at both samples, continuous uptime,
an unchanged reset code and no decreasing counter. A missing
interval is `null`. The report counts usable intervals per board under
`mac_intervals_observed`. These diagnostics do not affect acceptance.
Round and sample indices start at zero. The mesh commands run after
both wired pairs. The counters cover the full interval and cannot
attribute an individual delay to a gateway or a radio.
Each five-minute interval must show 40 requests, 40 replies and no
new denials. Extra traffic can invalidate this comparison. Console
echoes lack independent wall timestamps. Their command order, sequence
numbers and summaries establish coverage but cannot identify the precise
time of a radio exchange. Review fault and recovery evidence separately.

## Known limitations

- **Stack high-water marks are canary-based**: `uxTaskGetStackHighWaterMark()`
  counts untouched `0xa5` bytes from the stack limit. A function that allocates
  a large untouched stack array or jumps straight past the canary can mask peak
  usage. ISR stacks (`CONFIG_FREERTOS_ISR_STACKSIZE`) and deleted tasks (such
  as `main`, which exits after starting the console REPL) are not measured.
- **Fixed task watchlist**: Without `CONFIG_FREERTOS_USE_TRACE_FACILITY=y`,
  FreeRTOS cannot enumerate all tasks dynamically. `lab health` probes the
  calling task plus the known border-router tasks by name; newly added
  background tasks must be added to `k_watch_tasks` in `main/health.c`.
- **Concurrent task deletion assumption**: Probing another task by handle via
  `xTaskGetHandle()` + `uxTaskGetStackHighWaterMark()` assumes the watched
  tasks live until reboot (true for `ot_main`, `infra`, `tcpip`, `sys_evt`,
  `w5500_tsk`, `emac_rx`, `usb_events`, `USB-CDC`, and `esp_timer`). The temporary
  `br_restore` task deletes itself after startup or cancellation, so it is
  intentionally excluded even while waiting for Ethernet.
- **Internal 8-bit heap scope**: `heap_internal` tracks `MALLOC_CAP_INTERNAL |
  MALLOC_CAP_8BIT` only. External PSRAM (disabled in current board profiles)
  and IRAM-only heaps are not included.
- **No lwIP pool stats or RCP-side metrics**: `CONFIG_LWIP_STATS` is off by
  default in ESP-IDF, and querying RCP-side counters over Spinel could block
  under the OT lock during UART faults; `lab health` uses local metrics and
  limits its wait for the OpenThread lock to 500 ms.
- **Non-atomic cross-subsystem snapshot**: Heap, task stacks, and OpenThread
  state are sampled sequentially so the OT lock is held only for fast OpenThread
  reads, not across heap or FreeRTOS walks.
- **Counter lifetimes and widths**: `otMleCounters` fields are 16-bit and
  `otIpCounters` fields are 32-bit; `buffers_max_used`, `heap_min_free`, and
  stack high-water marks are monotonic since boot (reset only on reboot).
