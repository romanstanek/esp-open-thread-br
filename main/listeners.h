#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// Portable, bounded IPv6 multicast listener tracker and scoped forwarding
// decision module (Milestone 4). Pure C with no platform, lwIP, OpenThread,
// heap, or wall-clock dependencies: callers supply monotonic milliseconds.
// Does not transmit or modify live traffic.

enum {
    MCAST_MAX_LISTENERS = 32,
    MCAST_DEDUP_CAPACITY = 32,
    MCAST_MAX_PACKET_LEN = 1280,
    MCAST_DEFAULT_MAX_TTL_MS = 3600000u,
    MCAST_DEFAULT_DEDUP_MS = 2000u,
};

enum mcast_scope {
    MCAST_SCOPE_RESERVED_0 = 0x0,
    MCAST_SCOPE_INTERFACE_LOCAL = 0x1,
    MCAST_SCOPE_LINK_LOCAL = 0x2,
    MCAST_SCOPE_REALM_LOCAL = 0x3,
    MCAST_SCOPE_ADMIN_LOCAL = 0x4,
    MCAST_SCOPE_SITE_LOCAL = 0x5,
    MCAST_SCOPE_ORG_LOCAL = 0x8,
    MCAST_SCOPE_GLOBAL = 0xe,
    MCAST_SCOPE_RESERVED_F = 0xf,
};

enum mcast_link {
    MCAST_LINK_NONE = 0,
    MCAST_LINK_ETHERNET = 1,
    MCAST_LINK_THREAD = 2,
};

enum mcast_status {
    MCAST_OK = 0,
    MCAST_ERR_INVALID_ARG,
    MCAST_ERR_INVALID_LINK,
    MCAST_ERR_INVALID_TTL,
    MCAST_ERR_NOT_MULTICAST,
    MCAST_ERR_BAD_SCOPE,
    MCAST_ERR_BAD_GROUP,
    MCAST_ERR_FULL,
    MCAST_ERR_NOT_FOUND,
};

enum mcast_reason {
    MCAST_ALLOW = 0,
    MCAST_DENY_DISABLED,
    MCAST_DENY_INVALID_LINK,
    MCAST_DENY_MALFORMED,
    MCAST_DENY_NOT_MULTICAST,
    MCAST_DENY_BAD_SCOPE,
    MCAST_DENY_BAD_GROUP,
    MCAST_DENY_BAD_SOURCE,
    MCAST_DENY_HOP_LIMIT,
    MCAST_DENY_BAD_PROTOCOL,
    MCAST_DENY_NO_LISTENER,
    MCAST_DENY_DUPLICATE,
};

struct mcast_config {
    // Upper scope bound in {ADMIN_LOCAL, SITE_LOCAL, ORG_LOCAL, GLOBAL}.
    // Scopes <= REALM_LOCAL, unassigned scopes, and RESERVED_F are always denied.
    uint8_t max_scope;
    uint16_t max_listeners;   // 1..MCAST_MAX_LISTENERS
    uint16_t max_per_link;    // 1..max_listeners (fairness cap per link)
    uint16_t dedup_capacity;  // 1..MCAST_DEDUP_CAPACITY
    uint32_t max_ttl_ms;      // > 0; join TTLs above this are clamped
    uint32_t dedup_window_ms; // > 0; duplicate suppression window
    bool allow_icmp_echo;     // allow ICMPv6 Echo Request (type 128, code 0)
    bool has_omr_prefix;
    uint8_t omr_prefix[8]; // optional Thread-side /64 for ingress source checks
    bool has_mesh_local_prefix;
    uint8_t mesh_local_prefix[8]; // optional /64 blocked as cross-link source
};

struct mcast_stats {
    uint32_t joins;
    uint32_t refreshes;
    uint32_t leaves;
    uint32_t expiries;
    uint32_t thread_expiries; // subset, including entries pruned by Ethernet activity
    uint32_t listener_full;
    uint32_t join_rejected;
    uint32_t forwarded_to_thread;
    uint32_t forwarded_to_ethernet;
    uint32_t denied_disabled;
    uint32_t denied_malformed;
    uint32_t denied_scope;
    uint32_t denied_source;
    uint32_t denied_hop_limit;
    uint32_t denied_protocol;
    uint32_t denied_no_listener;
    uint32_t denied_duplicate;
    uint32_t dedup_evictions;
    uint32_t clock_regressions;
};

struct mcast_decision {
    enum mcast_link egress;
    enum mcast_reason reason;
    uint8_t scope;
};

struct mcast_listener_entry {
    bool active;
    enum mcast_link link;
    uint8_t group[16];
    uint64_t listener_id;
    uint64_t joined_ms;
    uint32_t ttl_ms;
};

struct mcast_dedup_entry {
    bool active;
    uint8_t src[16];
    uint8_t dst[16];
    uint16_t payload_len;
    uint8_t next_header;
    uint64_t hash_a;
    uint64_t hash_b;
    uint64_t seen_ms;
    uint32_t window_ms;
    uint64_t seq;
};

struct mcast_tracker {
    bool initialized;
    bool enabled;
    bool has_time;
    uint64_t last_now_ms;
    uint64_t dedup_seq;
    struct mcast_config cfg;
    struct mcast_listener_entry listeners[MCAST_MAX_LISTENERS];
    struct mcast_dedup_entry dedup[MCAST_DEDUP_CAPACITY];
    struct mcast_stats stats;
};

// Safe default config: site-local max scope (permits admin-local 0x4 and
// site-local 0x5, including Matter RFC 3306 groups), 32 total / 16 per link
// listeners, 32-entry 2 s dedup cache, 1 h max TTL, ICMPv6 echo allowed.
struct mcast_config mcast_config_default(void);

// Initialize tracker with cfg (or defaults when cfg == NULL). Starts disabled.
// On failure, leaves *t zeroed and uninitialized (fail-closed).
enum mcast_status mcast_tracker_init(struct mcast_tracker *t, const struct mcast_config *cfg);

void mcast_set_enabled(struct mcast_tracker *t, bool enabled);
bool mcast_is_enabled(const struct mcast_tracker *t);

// Validate an IPv6 multicast group against RFC 4291/3306/3956 and max_scope.
enum mcast_status mcast_validate_group(const uint8_t group[16], uint8_t max_scope);

// Register or refresh a listener for (link, group, listener_id).
// listener_id == 0 represents an aggregate link-level registration.
// TTLs above cfg.max_ttl_ms are clamped; ttl_ms == 0 is rejected.
enum mcast_status mcast_join(struct mcast_tracker *t, enum mcast_link link,
                             const uint8_t group[16], uint64_t listener_id,
                             uint32_t ttl_ms, uint64_t now_ms);

// Remove one listener registration matching (link, group, listener_id).
enum mcast_status mcast_leave(struct mcast_tracker *t, enum mcast_link link,
                              const uint8_t group[16], uint64_t listener_id,
                              uint64_t now_ms);

// Remove all active listeners for (link, group). Returns removed count.
size_t mcast_leave_group(struct mcast_tracker *t, enum mcast_link link,
                         const uint8_t group[16], uint64_t now_ms);

// Cap the remaining TTL of an active listener matching (link, group, listener_id)
// to at most max_remaining_ms (clamped to cfg.max_ttl_ms). Never creates an entry
// and never extends a shorter remaining TTL. If max_remaining_ms == 0, removes
// the entry immediately (counting a leave).
enum mcast_status mcast_shorten_ttl(struct mcast_tracker *t, enum mcast_link link,
                                    const uint8_t group[16], uint64_t listener_id,
                                    uint32_t max_remaining_ms, uint64_t now_ms);

// Cap the remaining TTL of all active listeners for (link, group) to at most
// max_remaining_ms. Removes immediately when max_remaining_ms == 0.
// Returns the number of active entries matched.
size_t mcast_shorten_group_ttl(struct mcast_tracker *t, enum mcast_link link,
                               const uint8_t group[16], uint32_t max_remaining_ms,
                               uint64_t now_ms);

// Clear active listeners on link (or all links when link == MCAST_LINK_NONE).
size_t mcast_clear_link(struct mcast_tracker *t, enum mcast_link link, uint64_t now_ms);

// Clear the duplicate suppression cache explicitly.
void mcast_clear_dedup(struct mcast_tracker *t);

// Expire listeners and dedup entries due at now_ms. Returns expired listeners.
size_t mcast_prune(struct mcast_tracker *t, uint64_t now_ms);

// Query whether at least one active listener exists for (link, group).
bool mcast_has_listener(struct mcast_tracker *t, enum mcast_link link,
                        const uint8_t group[16], uint64_t now_ms);

// Read-only count of active listeners on link (or all links for MCAST_LINK_NONE).
size_t mcast_active_count(const struct mcast_tracker *t, enum mcast_link link, uint64_t now_ms);

// Read-only count of active duplicate suppression entries at now_ms.
size_t mcast_dedup_count(const struct mcast_tracker *t, uint64_t now_ms);

// Read-only delay in ms until the earliest stored listener expires (0 if due).
// Returns false when no listeners are stored.
bool mcast_next_expiry_delay_ms(const struct mcast_tracker *t, uint64_t now_ms,
                                uint64_t *delay_ms);

// IPv6 pseudo-header checksum for non-jumbo payloads, excluding link padding.
// Supply just the upper-layer bytes. A valid received packet returns zero.
uint16_t mcast_ipv6_checksum(const uint8_t src[16], const uint8_t dst[16],
                             uint8_t next_header, const uint8_t *payload, uint16_t payload_len);

// Decide whether an IPv6 packet arriving on ingress may be forwarded to the
// opposite link. Validates framing, scope, source, hop limit, protocol, checksum,
// active egress listener, and duplicate suppression. The caller must
// decrement Hop Limit once on egress. Serialize access and supply a single
// monotonic clock. Reinitialize on clock reset or routing identity change.
struct mcast_decision mcast_decide(struct mcast_tracker *t, enum mcast_link ingress,
                                   const uint8_t *pkt, size_t pkt_len, uint64_t now_ms);

struct mcast_stats mcast_get_stats(const struct mcast_tracker *t);
const char *mcast_reason_str(enum mcast_reason reason);
const char *mcast_status_str(enum mcast_status status);
