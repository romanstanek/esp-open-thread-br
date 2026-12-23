#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "listeners.h"

// Portable, bounded IPv6 MLDv1 (RFC 2710) and MLDv2 (RFC 3810) snooper that
// translates validated Ethernet-side MLD listener updates into scoped entries
// in struct mcast_tracker. Pure C with no platform, lwIP, OpenThread, heap,
// or wall-clock dependencies. Does not enable forwarding or transmit packets.

enum {
    // RFC 3810 Section 9 default timers: RV=2, QI=125s, QRI=10s -> MALI=260s.
    MLD_DEFAULT_ROBUSTNESS = 2u,
    MLD_DEFAULT_QUERY_INTERVAL_MS = 125000u,
    MLD_DEFAULT_QUERY_RESPONSE_MS = 10000u,
    MLD_DEFAULT_MALI_MS = 260000u,
    // Last Listener Query Time: LLQC=2 * LLQI=1s = 2s.
    MLD_DEFAULT_LLQT_MS = 2000u,
    // Standard Ethernet IPv6 MTU and bounded MLDv2 record iteration cap.
    MLD_MAX_PACKET_LEN = 1500u,
    MLD_MAX_RECORDS_PER_PACKET = 64u,
};

enum mld_status {
    MLD_OK = 0,
    MLD_ERR_INVALID_ARG,
    MLD_ERR_WRONG_LINK,
    MLD_ERR_MALFORMED,
    MLD_ERR_BAD_HOP_LIMIT,
    MLD_ERR_NO_ROUTER_ALERT,
    MLD_ERR_BAD_SOURCE,
    MLD_ERR_BAD_DEST,
    MLD_ERR_BAD_CHECKSUM,
    MLD_ERR_UNSUPPORTED_TYPE,
    MLD_ERR_TOO_MANY_RECORDS,
};

enum mld_msg_kind {
    MLD_MSG_NONE = 0,
    MLD_MSG_V1_QUERY,
    MLD_MSG_V2_QUERY,
    MLD_MSG_V1_REPORT,
    MLD_MSG_V1_DONE,
    MLD_MSG_V2_REPORT,
};

struct mld_config {
    uint32_t membership_ttl_ms;       // > 0; TTL for joined Ethernet listeners (default MALI 260 s)
    uint32_t leave_grace_ms;          // LLQT grace for MLDv1 Done / aggregate leave (0 = immediate)
    uint16_t max_records_per_packet;  // 1..MLD_MAX_RECORDS_PER_PACKET
    bool require_router_alert;        // require Hop-by-Hop Router Alert option (0x0000)
    bool verify_checksum;             // verify RFC 8200 ICMPv6 pseudo-header checksum
    bool strict_asm;                   // only unrestricted reports, clear on leave or source filtering
    bool passive;                     // aggregate by group, retain until expiry (no query sender)
    bool track_per_host;              // derive per-host listener_id from link-local IPv6 source
    bool allow_unspecified_report_src; // RFC 3590: allow :: on MLDv1/v2 Reports (never Done/Query)
    bool accept_mldv1;                // accept RFC 2710 MLDv1 Report (131) and Done (132)
};

struct mld_stats {
    uint32_t packets_accepted;
    uint32_t v1_reports;
    uint32_t v1_dones;
    uint32_t v2_reports;
    uint32_t queries_seen;
    uint32_t joins_applied;
    uint32_t leaves_seen;            // in-scope leave records, including passive observations
    uint32_t leaves_applied;
    uint32_t records_out_of_scope;
    uint32_t records_ignored;
    uint32_t tracker_full;
    uint32_t rejected_wrong_link;
    uint32_t rejected_malformed;
    uint32_t rejected_hop_limit;
    uint32_t rejected_router_alert;
    uint32_t rejected_source;
    uint32_t rejected_dest;
    uint32_t rejected_checksum;
    uint32_t rejected_unsupported;
    uint32_t rejected_too_many_records;
};

struct mld_result {
    enum mld_status status;
    enum mld_msg_kind kind;
    uint16_t records_total;
    uint16_t joins_applied;
    uint16_t leaves_applied;
    uint16_t groups_ignored;
    uint16_t tracker_full;
    bool query_needed;
    uint8_t query_group[16];
};

struct mld_snooper {
    bool initialized;
    bool has_querier;
    uint8_t querier_addr[16];
    uint64_t querier_last_seen_ms;
    struct mld_config cfg;
    struct mld_stats stats;
};

struct mld_config mld_config_default(void);

// Initialize snooper with cfg (or defaults when cfg == NULL).
// On failure, leaves *mld zeroed and uninitialized (fail-closed).
enum mld_status mld_init(struct mld_snooper *mld, const struct mld_config *cfg);

// Clear learned external querier state (for example on Ethernet link down).
void mld_reset_querier(struct mld_snooper *mld);

// Validate an IPv6 MLD packet arriving on ingress and apply scoped listener
// updates to tracker. Only MCAST_LINK_ETHERNET ingress is accepted; cross-link
// or malformed packets fail closed with zero mutations to tracker.
// Strict lab parser: trailing octets beyond the declared MLD fields are rejected.
// Never enables forwarding in tracker.
enum mld_status mld_process_packet(struct mld_snooper *mld, struct mcast_tracker *tracker,
                                   enum mcast_link ingress, const uint8_t *pkt, size_t pkt_len,
                                   uint64_t now_ms, struct mld_result *out);

// Compute the RFC 8200 / RFC 4443 ICMPv6 checksum over the IPv6 pseudo-header
// and ICMPv6 message bytes. Returns 0 when verifying a valid received message.
uint16_t mld_icmpv6_checksum(const uint8_t src[16], const uint8_t dst[16],
                             const uint8_t *icmp, size_t icmp_len);

// Derive a deterministic listener_id from an IPv6 source address.
// Returns 0 for the unspecified address :: and a non-zero 64-bit ID otherwise.
uint64_t mld_listener_id(const uint8_t src[16]);

struct mld_stats mld_get_stats(const struct mld_snooper *mld);
const char *mld_status_str(enum mld_status status);
const char *mld_msg_kind_str(enum mld_msg_kind kind);
