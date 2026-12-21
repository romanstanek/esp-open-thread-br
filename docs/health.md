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
ot_counters ip_tx_ok=120 ip_tx_err=2 ip_rx_ok=118 ip_rx_err=1 mle_attach=3 mle_part_chg=2 mle_parent_chg=1 mle_detached=1 mle_child=0 mle_router=1 mle_leader=2
```

If OpenThread cannot be sampled (for example, the OT task is wedged during an
RCP/UART fault test and the 500 ms OT lock acquisition times out), system lines
(`health`, `heap_internal`, `stack_min_bytes`) are still emitted, followed by:

```text
ot_status state=unavailable reason=lock_timeout
```

and `lab_health()` returns `1` instead of `0`.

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

### Task Stack Headroom (`stack_min_bytes`)

Sampled outside the OT lock via `uxTaskGetStackHighWaterMark()` (bytes on
ESP-IDF Xtensa and RISC-V ports, where `sizeof(StackType_t) == 1`).

Each entry is labeled by its exact FreeRTOS task name:

- **`caller=<name>:<bytes>`**: The task executing `lab health` (normally
  `console_repl`, 4096 B stack).
- **`ot_main`**: OpenThread main loop (`CONFIG_OPENTHREAD_TASK_NAME`, 8192 B).
- **`infra`**: Automatic border-routing worker (`main/infra.c`, 5120 B). Shows
  `inactive` before `lab auto` starts.
- **`tcpip`**: lwIP TCP/IP thread (`TCPIP_THREAD_NAME`, `"tcpip"` in IDF 6.2,
  3072 B). Runs the forwarding hooks and ND address management.
- **`sys_evt`**: Default ESP event loop (`2304 B`). Handles Ethernet up/down.
- **`w5500_tsk`**: W5500 Ethernet MAC RX task.
- **`esp_timer`**: High-resolution timer callback task (`3584 B`).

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

## Suggested Endurance Sampling Cadence

- Poll `lab health` (alongside `lab stats` / `lab status`) every **5–15 minutes**
  during 48-hour and 7-day runs. Avoid sub-second polling: `xTaskGetHandle()`
  briefly suspends the scheduler / takes the kernel lock while scanning task
  lists, and `uxTaskGetStackHighWaterMark()` scans stack canary bytes.
- Take a baseline snapshot 30–60 minutes after steady-state traffic starts,
  another immediately after each fault injection (cold boot, cable loss, RCP
  reset, UART interruption), and final snapshots at 48 h and 7 d.

## Known Limitations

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
  `w5500_tsk`, and `esp_timer`). The temporary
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
