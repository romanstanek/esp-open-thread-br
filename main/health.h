#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <openthread/instance.h>
#include "sdkconfig.h"
#include "spinel_metrics.h"
#include "echo_history.h"
#include "router_events.h"

enum {
    LAB_HEALTH_OT_LOCK_TIMEOUT_MS = 500,
    // Caller plus the largest board watchlist (P4: USB Spinel and internal EMAC).
#ifdef LAB_USB_RECOVERY
    LAB_HEALTH_MAX_TASKS = 10,
#else
    LAB_HEALTH_MAX_TASKS = 9,
#endif
    LAB_HEALTH_TASK_NAME_LEN = 16,
    LAB_HEALTH_BUFFERS_UNKNOWN = 0xffffu,
};

struct lab_health_task {
    char name[LAB_HEALTH_TASK_NAME_LEN];
    size_t min_free_bytes;
    bool present;
    bool is_caller;
};

struct lab_health_queue {
    uint16_t messages;
    uint16_t buffers;
    uint32_t bytes;
};

struct lab_health_ot {
    bool available;
    const char *unavailable_reason;
    const char *role;
    uint16_t buffers_total;
    uint16_t buffers_free;
    uint16_t buffers_max_used;
    struct lab_health_queue q_ip6;
    struct lab_health_queue q_6lo_send;
    struct lab_health_queue q_6lo_reassembly;
    struct lab_health_queue q_mpl;
    struct lab_health_queue q_mle;
    struct lab_health_queue q_coap;
    struct lab_health_queue q_coap_secure;
    struct lab_health_queue q_app_coap;
    uint16_t children_active;
    uint16_t children_restoring;
    uint16_t children_max;
    uint16_t children_sleepy;
    uint32_t children_queued_msgs;
    bool ip_counters_valid;
    uint32_t ip_tx_ok;
    uint32_t ip_tx_err;
    uint32_t ip_rx_ok;
    uint32_t ip_rx_err;
    bool mle_counters_valid;
    uint16_t mle_attach;
    uint16_t mle_partition_changes;
    uint16_t mle_parent_changes;
    uint16_t mle_detached;
    uint16_t mle_child;
    uint16_t mle_router;
    uint16_t mle_leader;
    bool mac_counters_valid;
    uint32_t mac_tx;
    uint32_t mac_rx;
    uint32_t mac_ack_req;
    uint32_t mac_acked;
    uint32_t mac_direct_exp;
    uint32_t mac_indirect_exp;
    uint32_t mac_cca;
    uint32_t mac_abort;
    uint32_t mac_busy;
    uint32_t mac_dup;
    uint32_t mac_fcs;
    uint32_t mac_unknown;
    uint32_t mac_sec;
    struct lab_spinel_metrics spinel;
    bool echo_observed;
    uint32_t echo_requests, echo_replies;
    struct lab_echo_history echo_history;
    struct lab_router_events routers;
#ifdef LAB_BTMF
    struct lab_echo_outcomes {
        uint32_t attempts;
        uint16_t seq[LAB_ECHO_DEPTH];
        char status[LAB_ECHO_DEPTH];
    } outcomes;
#endif
};

#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
struct lab_health_usb {
    bool ready, fault, halted;
    uint32_t disconnects, usb_errors, rx_overflows, tx_failures;
    uint32_t recovery_attempts, recoveries, rcp_restorations;
};
#endif

struct lab_health_snapshot {
    uint64_t uptime_s;
    int reset_code;
    const char *reset_name;
    size_t heap_free;
    size_t heap_min_free;
    size_t heap_largest_block;
    size_t heap_allocated;
    size_t heap_free_blocks;
    size_t heap_allocated_blocks;
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
    struct lab_health_usb usb;
#endif
    size_t task_count;
    struct lab_health_task tasks[LAB_HEALTH_MAX_TASKS];
    struct lab_health_ot ot;
};

// Collect and print read-only, non-secret runtime health diagnostics.
// Returns 0 on success, 1 if OpenThread metrics could not be sampled.
int lab_health(void);

// Register once under the OT lock before starting the console.
void lab_health_watch_echo(otInstance *instance);

#ifdef LAB_BTMF
// Called at the end of OpenThread's local echo responder under the OT lock.
void lab_echo_outcome(otInstance *instance, uint16_t seq, char outcome);
#endif

// Sample metrics without printing. Returns true when OpenThread metrics were
// collected; returns false (with system metrics still populated) if the OT
// lock timed out or the OT instance was unavailable.
bool lab_health_collect(struct lab_health_snapshot *out);

// Print a previously sampled snapshot to stdout in parseable key=value lines.
void lab_health_print(const struct lab_health_snapshot *snap);

// Pure formatting helpers.
const char *lab_health_reset_name(int reason);
void lab_health_format_uptime(uint64_t uptime_s, char *buf, size_t size);
