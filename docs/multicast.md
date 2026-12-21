# Multicast listener tracking and forwarding decisions

This module (`main/listeners.h`, `main/listeners.c`) implements a portable,
fixed-memory IPv6 multicast listener tracker and cross-link forwarding decision
engine for Milestone 4. It is standalone C11/GNU11 with no ESP-IDF, lwIP,
OpenThread, heap, or wall-clock dependencies.

**No live traffic changes.** This module is not yet wired into `main/forward.c`,
`main/infra.c`, or firmware builds. The existing unicast ICMPv6 echo transit
policy remains unchanged.

## Standalone host tests

The host suite runs these tests under sanitizers. To run them separately from the repository root, use

```bash
mkdir -p build-host
cc -std=gnu11 -Wall -Wextra -Werror -I main tests/listeners.c main/listeners.c -o build-host/test-listeners
build-host/test-listeners
```

Sanitizer check (ASan + UBSan):

```bash
cc -std=gnu11 -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer \
    -Wall -Wextra -Werror -I main tests/listeners.c main/listeners.c -o build-host/test-listeners-san
build-host/test-listeners-san
```

## Design summary

### Fail-closed initialization and bounded memory

- `struct mcast_tracker` stores all state in fixed-size arrays
  (`MCAST_MAX_LISTENERS = 32`, `MCAST_DEDUP_CAPACITY = 32`) with zero dynamic
  allocation and no global mutable state.
- `mcast_tracker_init()` validates configuration bounds and starts with
  forwarding disabled (`mcast_is_enabled() == false`). An invalid config or
  zeroed uninitialized struct fails closed.
- Per-link fairness (`max_per_link`, default `16`) prevents listener churn on
  one interface from starving registrations on the opposite interface.
- All timestamps are caller-supplied monotonic milliseconds (`uint64_t now_ms`).
  Expiries use elapsed-time arithmetic (`now_ms - start_ms >= duration_ms`) so
  timestamps near `UINT64_MAX` cannot overflow. Backwards clock jumps are
  clamped to the last observed timestamp and counted in `clock_regressions`.
  Use a trusted monotonic clock. A future timestamp can stall expiry until
  the clock catches up. Reinitialize the tracker on clock resets, a change
  of routing identity or an implausible clock jump.

### Listener lifecycle (`join`, `leave`, `prune`)

- Entries are keyed by `(link, group[16], listener_id)`.
  - Pass `listener_id = 0` for aggregate link-level tracking (for example,
    OpenThread Backbone Router MLR table summaries or aggregate MLD state).
  - Pass distinct non-zero `listener_id` values to track independent subscribers
    so one subscriber leaving does not cut off another subscriber in the same
    group.
- Re-joining an existing `(link, group, listener_id)` refreshes its lifetime in
  place, even when the table or link cap is full.
- Zero TTL is rejected (`MCAST_ERR_INVALID_TTL`). Lifetimes above `max_ttl_ms`
  (default 1 hour) are clamped so no entry can persist indefinitely.
- When a link or total table reaches capacity, expired entries are pruned first.
  Active entries are never evicted by new joins; excess joins fail with
  `MCAST_ERR_FULL` and increment `listener_full`.
- `mcast_leave_group()` removes all listeners for `(link, group)`.
  `mcast_clear_link()` removes all listeners on one link (for Ethernet cable
  loss or Thread detach/dataset changes), or on both links for `MCAST_LINK_NONE`.
- `mcast_next_expiry_delay_ms()` reports the earliest remaining listener expiry
  for scheduling timer wakeups.

### Safe scope and packet restrictions

Every listener join and every packet evaluated by `mcast_decide()` enforces
RFC 4291, RFC 3306, RFC 3956, and Thread border-router scope boundaries:

- **Always denied scopes**: `0x0` (Reserved), `0x1` (Interface-Local), `0x2`
  (Link-Local: `ff02::1`, `ff02::2`, mDNS `ff02::fb`, MLDv2 `ff02::16`,
  solicited-node), `0x3` (Realm-Local: Thread mesh-local `ff03::1`, MPL
  `ff03::fc`, `ff33::/16`), unassigned scopes (`0x6`, `0x7`, `0x9`–`0xD`), and
  `0xF` (Reserved).
- **Forwardable scopes**: `0x4` (Admin-Local), `0x5` (Site-Local), `0x8`
  (Organization-Local), and `0xE` (Global), bounded by `cfg.max_scope`. The
  default `max_scope` is `MCAST_SCOPE_SITE_LOCAL` (`0x5`), which permits
  Admin-Local and Site-Local groups (including Matter RFC 3306 groups such as
  `ff35:0040:fd...`) while denying Organization-Local and Global unless opted
  in.
- **Multicast flags and group ID**: allows only valid flag nibbles (`0x0`
  permanent, `0x1` transient, `0x3` RFC 3306 prefix-based, `0x7` RFC 3956
  embedded-RP), rejects reserved group ID `0`, enforces `1 <= plen <= 64` with zero
  trailing prefix bits for `P=1`, and enforces RFC 3956 `riid` rules for `R=1`.
  Source-specific groups require source lists and are rejected.
- **Source address hygiene**: permits only IANA routable unicast sources
  (`2000::/3` GUA and `fc00::/7` ULA), rejecting `::`, `::1`, link-local
  `fe80::/10`, deprecated site-local `fec0::/10`, IPv4-mapped `::ffff:0:0/96`,
  and multicast sources. When `cfg.has_mesh_local_prefix` is set, packets
  sourced from the Thread mesh-local `/64` (ML-EID/RLOC/ALOC) are also denied.
  With `cfg.has_omr_prefix`, only Thread ingress can use a source inside
  `cfg.omr_prefix` and Thread sources outside that /64 are rejected.
- **Framing and hop limit**: IPv6 only, payload within buffer and total IPv6
  length `<= 1280` bytes (trailing Ethernet padding is tolerated), and
  `hop_limit > 1`.
- **Protocol filter**: allows UDP (`17`) with `payload_len >= 8`, matching UDP
  length, non-zero destination port, and non-zero RFC 8200 checksum, plus
  optional ICMPv6 Echo Request (`58`, type `128`, code `0`, enabled by default).
  Extension headers, fragments (`44`), TCP (`6`), No Next Header (`59`),
  ICMPv6 errors, Echo Replies, MLD, and Neighbor Discovery are denied.
- **Egress listener check**: a packet arriving on `ingress` may only forward to
  the opposite link when that egress link has at least one active listener for
  the destination group.

### Duplicate suppression

- Only packets that pass all checks and are approved for forwarding are
  recorded in the bounded duplicate cache (`dedup_capacity`, default 32 entries;
  `dedup_window_ms`, default 2 s). Denied packets never populate the cache.
- Cache keys compare `src[16]`, `dst[16]`, `next_header`, and `payload_len`
  verbatim alongside a 128-bit SipHash-2-4 digest (two fixed domain-separated
  keys) over the IPv6 payload bytes.
- Keys intentionally exclude `ingress`, Hop Limit, Traffic Class, Flow Label,
  and trailing Ethernet padding so both same-link MPL retransmissions and
  cross-link reflections (for example, via a second border router decrementing
  Hop Limit) are suppressed.
- Suppression uses a fixed window from initial forwarding time rather than
  sliding on duplicate hits, so periodic identical packets outside the window
  are not permanently starved.
- When all dedup slots are active and unexpired, a new distinct forwarded
  packet evicts the entry with the earliest expiry (tie-breaking by oldest
  sequence number) and increments `dedup_evictions`.

## Limitations and remaining M4 integration

- **Decision module only**: does not hook lwIP IPv6 input/output, decrement Hop
  Limit, transmit frames, verify L4 checksums, or update Ethernet multicast
  filters.
- **No internal locking**: callers must serialize access to a `struct
  mcast_tracker` instance (for example, owning it on the lwIP TCP/IP thread and
  never taking the OpenThread lock from packet hooks).
- **No protocol state machines**: Ethernet MLDv2 snooping/querier handling,
  Thread Backbone Router Multicast Listener Registration (MLR) callbacks, and
  MPL encapsulation/decapsulation remain to be integrated.
- **Small fixed tables**: linear scans over up to 32 listeners and 32 dedup
  entries are intentional for deterministic embedded memory usage; larger
  deployments would need higher bounds or indexed structures.
- **Deterministic fixed SipHash keys**: suitable for bounded loop and retransmit
  suppression on a local border router, not a randomized WAN DoS defense.
- **No hardware or Matter bench evidence yet**: physical commissioning,
  always-on and sleepy Matter devices, and wire captures showing link-local
  isolation are still required before marking Milestone 4 complete.
