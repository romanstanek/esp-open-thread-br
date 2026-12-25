#include "health.h"
#include "echo_metrics.h"

#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#include "sdkconfig.h"
#include "esp_heap_caps.h"
#include "esp_openthread.h"
#include "esp_openthread_lock.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "lwip/opt.h"
#include "openthread/instance.h"
#include "openthread/link.h"
#include "openthread/message.h"
#include "openthread/thread.h"
#include "openthread/thread_ftd.h"
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
#include "usb_rcp_transport.h"
#endif

#ifndef CONFIG_OPENTHREAD_TASK_NAME
#define CONFIG_OPENTHREAD_TASK_NAME "ot_main"
#endif

#ifndef TCPIP_THREAD_NAME
#define TCPIP_THREAD_NAME "tcpip"
#endif

static struct lab_echo_metrics echoes;
static bool echo_observed;
static struct lab_router_events routers;
static bool watching_routers;

#ifdef LAB_BTMF
static otInstance *echo_instance;
static struct lab_echo_outcomes outcomes;

void lab_echo_outcome(otInstance *instance, uint16_t seq, char outcome)
{
    if (!echo_observed || instance != echo_instance) return;
    unsigned slot = outcomes.attempts++ % LAB_ECHO_DEPTH;
    outcomes.seq[slot] = seq;
    outcomes.status[slot] = outcome;
}
#endif

static void router_changed(otNeighborTableEvent event, const otNeighborTableEntryInfo *entry)
{
    lab_router_record(&routers, event, entry);
}

void lab_health_watch_echo(otInstance *instance)
{
    // The single-instance FTD host owns OT's one neighbor callback slot.
    if (!watching_routers) {
        otThreadRegisterNeighborTableCallback(instance, router_changed);
        watching_routers = true;
    }
    if (!echo_observed) {
        echo_observed = lab_echo_register(instance, &echoes) == OT_ERROR_NONE;
#ifdef LAB_BTMF
        if (echo_observed) echo_instance = instance;
#endif
    }
}

static const char *const k_watch_tasks[] = {
    CONFIG_OPENTHREAD_TASK_NAME,
    "infra",
    TCPIP_THREAD_NAME,
    "sys_evt",
#if CONFIG_ETHERNET_SPI_DEV0_W5500
    "w5500_tsk",
#elif CONFIG_ETHERNET_SPI_DEV0_CH390
    "ch390_tsk",
#endif
#if CONFIG_ETHERNET_INTERNAL_SUPPORT
    // Internal EMAC receive task (esp_eth_mac_esp.c). The IP101 PHY driver
    // creates no task of its own.
    "emac_rx",
#endif
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
    // USB host library event pump (esp_thread_usb_rcp) and the CDC-ACM class
    // driver client task (usb_host_cdc_acm). Both live until reboot.
    "usb_events",
    "USB-CDC",
#endif
    "esp_timer",
#ifdef LAB_USB_RECOVERY
    "usb_watch",
#endif
};

_Static_assert(1u + (sizeof(k_watch_tasks) / sizeof(k_watch_tasks[0])) <= LAB_HEALTH_MAX_TASKS,
               "Increase LAB_HEALTH_MAX_TASKS for watched FreeRTOS tasks");

static void copy_task_name(char dst[LAB_HEALTH_TASK_NAME_LEN], const char *src)
{
    if (!src || src[0] == '\0') {
        snprintf(dst, LAB_HEALTH_TASK_NAME_LEN, "unknown");
        return;
    }
    size_t i = 0;
    for (; i < LAB_HEALTH_TASK_NAME_LEN - 1u && src[i] != '\0'; i++) {
        unsigned char c = (unsigned char)src[i];
        dst[i] = (c <= 0x20u || c >= 0x7fu || c == '=' || c == ':') ? '_' : (char)c;
    }
    dst[i] = '\0';
}

static struct lab_health_queue copy_queue(const otMessageQueueInfo *src)
{
    return (struct lab_health_queue){
        .messages = src->mNumMessages,
        .buffers = src->mNumBuffers,
        .bytes = src->mTotalBytes,
    };
}

const char *lab_health_reset_name(int reason)
{
    switch ((esp_reset_reason_t)reason) {
    case ESP_RST_UNKNOWN:    return "unknown";
    case ESP_RST_POWERON:    return "poweron";
    case ESP_RST_EXT:        return "ext";
    case ESP_RST_SW:         return "sw";
    case ESP_RST_PANIC:      return "panic";
    case ESP_RST_INT_WDT:    return "int_wdt";
    case ESP_RST_TASK_WDT:   return "task_wdt";
    case ESP_RST_WDT:        return "wdt";
    case ESP_RST_DEEPSLEEP:  return "deepsleep";
    case ESP_RST_BROWNOUT:   return "brownout";
    case ESP_RST_SDIO:       return "sdio";
    case ESP_RST_USB:        return "usb";
    case ESP_RST_JTAG:       return "jtag";
    case ESP_RST_EFUSE:      return "efuse";
    case ESP_RST_PWR_GLITCH: return "pwr_glitch";
    case ESP_RST_CPU_LOCKUP: return "cpu_lockup";
    default:                 return "unknown";
    }
}

void lab_health_format_uptime(uint64_t uptime_s, char *buf, size_t size)
{
    if (!buf || size == 0) return;
    uint64_t days = uptime_s / 86400u;
    unsigned rem = (unsigned)(uptime_s % 86400u);
    unsigned hours = rem / 3600u;
    rem %= 3600u;
    unsigned mins = rem / 60u;
    unsigned secs = rem % 60u;
    snprintf(buf, size, "%" PRIu64 "d%02uh%02um%02us", days, hours, mins, secs);
}

static void collect_tasks(struct lab_health_snapshot *out)
{
    TaskHandle_t self = xTaskGetCurrentTaskHandle();
    struct lab_health_task *caller = &out->tasks[out->task_count++];
    caller->is_caller = true;
    if (self) {
        copy_task_name(caller->name, pcTaskGetName(self));
        caller->min_free_bytes = (size_t)uxTaskGetStackHighWaterMark(self) * sizeof(StackType_t);
        caller->present = true;
    } else {
        copy_task_name(caller->name, "unknown");
        caller->present = false;
    }

    for (size_t i = 0; i < sizeof(k_watch_tasks) / sizeof(k_watch_tasks[0]); i++) {
        const char *name = k_watch_tasks[i];
        struct lab_health_task *entry = &out->tasks[out->task_count++];
        copy_task_name(entry->name, name);
        entry->is_caller = false;

        TaskHandle_t handle = NULL;
        if (name && name[0] != '\0' && strlen(name) < configMAX_TASK_NAME_LEN) {
            handle = xTaskGetHandle(name);
        }
        if (handle) {
            entry->min_free_bytes = (size_t)uxTaskGetStackHighWaterMark(handle) * sizeof(StackType_t);
            entry->present = true;
        }
    }
}

static bool collect_ot(struct lab_health_ot *out)
{
    if (!esp_openthread_lock_acquire(pdMS_TO_TICKS(LAB_HEALTH_OT_LOCK_TIMEOUT_MS))) {
        out->available = false;
        out->unavailable_reason = "lock_timeout";
        return false;
    }

    // Hold the OT lock only for fast in-memory copies; never log or print here.
    otInstance *ot = esp_openthread_get_instance();
    if (!ot) {
        esp_openthread_lock_release();
        out->available = false;
        out->unavailable_reason = "no_instance";
        return false;
    }

    otDeviceRole role = otThreadGetDeviceRole(ot);
    otBufferInfo buf;
    memset(&buf, 0, sizeof(buf));
    otMessageGetBufferInfo(ot, &buf);

    uint16_t max_children = otThreadGetMaxAllowedChildren(ot);
    uint16_t active = 0;
    uint16_t restoring = 0;
    uint16_t sleepy = 0;
    uint32_t queued_msgs = 0;
    for (uint16_t idx = 0; idx < max_children; idx++) {
        otChildInfo child;
        if (otThreadGetChildInfoByIndex(ot, idx, &child) != OT_ERROR_NONE) continue;
        if (child.mIsStateRestoring) {
            restoring++;
        } else {
            active++;
        }
        if (!child.mRxOnWhenIdle) sleepy++;
        queued_msgs += child.mQueuedMessageCnt;
    }

    const otIpCounters *ip_ptr = otThreadGetIp6Counters(ot);
    otIpCounters ip = {0};
    bool ip_valid = ip_ptr != NULL;
    if (ip_valid) ip = *ip_ptr;

    const otMleCounters *mle_ptr = otThreadGetMleCounters(ot);
    otMleCounters mle = {0};
    bool mle_valid = mle_ptr != NULL;
    if (mle_valid) mle = *mle_ptr;

    // mTxRetry is unreliable when the radio handles retransmissions.
    const otMacCounters *mac = otLinkGetCounters(ot);
    out->mac_counters_valid = mac != NULL;
    if (mac) {
        out->mac_tx = mac->mTxTotal;
        out->mac_rx = mac->mRxTotal;
        out->mac_ack_req = mac->mTxAckRequested;
        out->mac_acked = mac->mTxAcked;
        out->mac_direct_exp = mac->mTxDirectMaxRetryExpiry;
        out->mac_indirect_exp = mac->mTxIndirectMaxRetryExpiry;
        out->mac_cca = mac->mTxErrCca;
        out->mac_abort = mac->mTxErrAbort;
        out->mac_busy = mac->mTxErrBusyChannel;
        out->mac_dup = mac->mRxDuplicated;
        out->mac_fcs = mac->mRxErrFcs;
        out->mac_unknown = mac->mRxErrUnknownNeighbor;
        out->mac_sec = mac->mRxErrSec;
    }
    // Cached host counters only. Never initiate a transaction on a sick RCP.
    lab_spinel_metrics(&out->spinel);
    out->echo_observed = echo_observed;
    out->echo_requests = echoes.requests;
    out->echo_replies = echoes.replies;
    out->echo_history = echoes.history;
    out->routers = routers;
#ifdef LAB_BTMF
    out->outcomes = outcomes;
#endif

    esp_openthread_lock_release();

    const char *role_str = otThreadDeviceRoleToString(role);
    out->available = true;
    out->unavailable_reason = NULL;
    out->role = role_str ? role_str : "unknown";
    out->buffers_total = buf.mTotalBuffers;
    out->buffers_free = buf.mFreeBuffers;
    out->buffers_max_used = buf.mMaxUsedBuffers;
    out->q_ip6 = copy_queue(&buf.mIp6Queue);
    out->q_6lo_send = copy_queue(&buf.m6loSendQueue);
    out->q_6lo_reassembly = copy_queue(&buf.m6loReassemblyQueue);
    out->q_mpl = copy_queue(&buf.mMplQueue);
    out->q_mle = copy_queue(&buf.mMleQueue);
    out->q_coap = copy_queue(&buf.mCoapQueue);
    out->q_coap_secure = copy_queue(&buf.mCoapSecureQueue);
    out->q_app_coap = copy_queue(&buf.mApplicationCoapQueue);
    out->children_active = active;
    out->children_restoring = restoring;
    out->children_max = max_children;
    out->children_sleepy = sleepy;
    out->children_queued_msgs = queued_msgs;
    out->ip_counters_valid = ip_valid;
    out->ip_tx_ok = ip.mTxSuccess;
    out->ip_tx_err = ip.mTxFailure;
    out->ip_rx_ok = ip.mRxSuccess;
    out->ip_rx_err = ip.mRxFailure;
    out->mle_counters_valid = mle_valid;
    out->mle_attach = mle.mAttachAttempts;
    out->mle_partition_changes = mle.mPartitionIdChanges;
    out->mle_parent_changes = mle.mParentChanges;
    out->mle_detached = mle.mDetachedRole;
    out->mle_child = mle.mChildRole;
    out->mle_router = mle.mRouterRole;
    out->mle_leader = mle.mLeaderRole;
    return true;
}

#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
// Release the transport's large event ring from the console stack before
// sampling OpenThread or formatting any output.
static __attribute__((noinline)) void collect_usb(struct lab_health_usb *out)
{
    usb_rcp_stats_t stats;
    usb_rcp_get_stats(&stats);
    *out = (struct lab_health_usb){
        .ready = stats.ready,
        .fault = stats.fault,
        .halted = stats.halted,
        .disconnects = stats.disconnects,
        .usb_errors = stats.usb_errors,
        .rx_overflows = stats.rx_overflows,
        .tx_failures = stats.tx_failures,
        .recovery_attempts = stats.recovery_attempts,
        .recoveries = stats.recoveries,
        .rcp_restorations = stats.rcp_restorations,
    };
}
#endif

bool lab_health_collect(struct lab_health_snapshot *out)
{
    if (!out) return false;
    memset(out, 0, sizeof(*out));

    int64_t now_us = esp_timer_get_time();
    out->uptime_s = now_us > 0 ? (uint64_t)now_us / 1000000u : 0u;

    esp_reset_reason_t reason = esp_reset_reason();
    out->reset_code = (int)reason;
    out->reset_name = lab_health_reset_name(out->reset_code);

    multi_heap_info_t heap = {0};
    heap_caps_get_info(&heap, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    out->heap_free = heap.total_free_bytes;
    out->heap_min_free = heap.minimum_free_bytes;
    out->heap_largest_block = heap.largest_free_block;
    out->heap_allocated = heap.total_allocated_bytes;
    out->heap_free_blocks = heap.free_blocks;
    out->heap_allocated_blocks = heap.allocated_blocks;

    collect_tasks(out);
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
    collect_usb(&out->usb);
#endif
    return collect_ot(&out->ot);
}

static void print_u16_or_unknown(const char *key, uint16_t value)
{
    if (value == LAB_HEALTH_BUFFERS_UNKNOWN) {
        printf(" %s=unknown", key);
    } else {
        printf(" %s=%u", key, (unsigned)value);
    }
}

// Format the locked snapshot after releasing the OT lock. Oldest first.
static void print_echo_history(const char *name, const uint16_t *seq, const uint32_t *ms, uint32_t total)
{
    static const char hex[] = "0123456789abcdef";
    char text[8 * LAB_ECHO_DEPTH + 1];
    unsigned length = 0;
    const uint32_t count = total < LAB_ECHO_DEPTH ? total : LAB_ECHO_DEPTH;
    for (uint32_t i = total - count; i < total; ++i) {
        unsigned slot = i % LAB_ECHO_DEPTH;
        uint32_t value = ms ? ms[slot] : seq[slot];
        for (int shift = ms ? 28 : 12; shift >= 0; shift -= 4)
            text[length++] = hex[(value >> shift) & 15];
    }
    text[length] = 0;
    printf(" %s=%s", name, length ? text : "-");
}

static void print_router_events(const struct lab_router_events *events)
{
    uint32_t size = events->count < LAB_ROUTER_DEPTH ? events->count : LAB_ROUTER_DEPTH;
    printf(" router_events=%" PRIu32 " router_log=", events->count);
    if (!size) putchar('-');
    for (uint32_t i = events->count - size; i < events->count; ++i) {
        unsigned slot = i % LAB_ROUTER_DEPTH;
        unsigned tag = events->tag[slot];
        printf("%c%02x%08" PRIx32, tag & 0x80 ? '+' : '-', tag & 0x3f, events->ms[slot]);
    }
}

void lab_health_print(const struct lab_health_snapshot *snap)
{
    if (!snap) return;

    char uptime_str[32];
    lab_health_format_uptime(snap->uptime_s, uptime_str, sizeof(uptime_str));
    printf("health uptime_s=%" PRIu64 " uptime=%s reset=%s reset_code=%d\n",
           snap->uptime_s, uptime_str,
           snap->reset_name ? snap->reset_name : "unknown", snap->reset_code);

    printf("heap_internal free=%zu min_free=%zu largest=%zu alloc=%zu free_blocks=%zu alloc_blocks=%zu"
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
           " usb_ready=%d usb_fault=%d usb_halted=%d usb_disconnects=%" PRIu32
           " usb_errors=%" PRIu32 " usb_overflows=%" PRIu32 " usb_tx_failures=%" PRIu32
           " usb_attempts=%" PRIu32 " usb_reopens=%" PRIu32 " usb_restore_requests=%" PRIu32
#endif
           "\n",
           snap->heap_free, snap->heap_min_free, snap->heap_largest_block,
           snap->heap_allocated, snap->heap_free_blocks, snap->heap_allocated_blocks
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
           , snap->usb.ready, snap->usb.fault, snap->usb.halted, snap->usb.disconnects,
           snap->usb.usb_errors, snap->usb.rx_overflows, snap->usb.tx_failures,
           snap->usb.recovery_attempts, snap->usb.recoveries, snap->usb.rcp_restorations
#endif
    );

    printf("stack_min_bytes");
    for (size_t i = 0; i < snap->task_count && i < LAB_HEALTH_MAX_TASKS; i++) {
        const struct lab_health_task *t = &snap->tasks[i];
        if (t->is_caller) {
            if (t->present) {
                printf(" caller=%s:%zu", t->name, t->min_free_bytes);
            } else {
                printf(" caller=%s:unknown", t->name);
            }
        } else if (t->present) {
            printf(" %s=%zu", t->name, t->min_free_bytes);
        } else {
            printf(" %s=inactive", t->name);
        }
    }
    putchar('\n');

    if (!snap->ot.available) {
        printf("ot_status state=unavailable reason=%s sample_s=%" PRIu64 "\n",
               snap->ot.unavailable_reason ? snap->ot.unavailable_reason : "unknown", snap->uptime_s);
        return;
    }

    printf("ot_buffers");
    print_u16_or_unknown("total", snap->ot.buffers_total);
    print_u16_or_unknown("free", snap->ot.buffers_free);
    if (snap->ot.buffers_total == LAB_HEALTH_BUFFERS_UNKNOWN ||
        snap->ot.buffers_free == LAB_HEALTH_BUFFERS_UNKNOWN) {
        printf(" used=unknown");
    } else {
        unsigned used = snap->ot.buffers_total >= snap->ot.buffers_free
                            ? (unsigned)(snap->ot.buffers_total - snap->ot.buffers_free)
                            : 0u;
        printf(" used=%u", used);
    }
    printf(" max_used=%u"
           " ip6_mb=%u/%u 6lo_tx_mb=%u/%u 6lo_rx_mb=%u/%u"
           " mpl_mb=%u/%u mle_mb=%u/%u coap_mb=%u/%u"
           " coap_sec_mb=%u/%u app_coap_mb=%u/%u\n",
           (unsigned)snap->ot.buffers_max_used,
           (unsigned)snap->ot.q_ip6.messages, (unsigned)snap->ot.q_ip6.buffers,
           (unsigned)snap->ot.q_6lo_send.messages, (unsigned)snap->ot.q_6lo_send.buffers,
           (unsigned)snap->ot.q_6lo_reassembly.messages, (unsigned)snap->ot.q_6lo_reassembly.buffers,
           (unsigned)snap->ot.q_mpl.messages, (unsigned)snap->ot.q_mpl.buffers,
           (unsigned)snap->ot.q_mle.messages, (unsigned)snap->ot.q_mle.buffers,
           (unsigned)snap->ot.q_coap.messages, (unsigned)snap->ot.q_coap.buffers,
           (unsigned)snap->ot.q_coap_secure.messages, (unsigned)snap->ot.q_coap_secure.buffers,
           (unsigned)snap->ot.q_app_coap.messages, (unsigned)snap->ot.q_app_coap.buffers);

    unsigned children_total = (unsigned)snap->ot.children_active + (unsigned)snap->ot.children_restoring;
    unsigned children_max = (unsigned)snap->ot.children_max;
    unsigned children_free = children_max >= children_total ? (children_max - children_total) : 0u;
    printf("ot_children role=%s active=%u restoring=%u total=%u max=%u free=%u sleepy=%u queued_msgs=%" PRIu32 "\n",
           snap->ot.role ? snap->ot.role : "unknown",
           (unsigned)snap->ot.children_active,
           (unsigned)snap->ot.children_restoring,
           children_total,
           children_max,
           children_free,
           (unsigned)snap->ot.children_sleepy,
           snap->ot.children_queued_msgs);

    printf("ot_counters");
    if (snap->ot.ip_counters_valid) {
        printf(" ip_tx_ok=%" PRIu32 " ip_tx_err=%" PRIu32
               " ip_rx_ok=%" PRIu32 " ip_rx_err=%" PRIu32,
               snap->ot.ip_tx_ok, snap->ot.ip_tx_err,
               snap->ot.ip_rx_ok, snap->ot.ip_rx_err);
    } else {
        printf(" ip_counters=unavailable");
    }
    if (snap->ot.mle_counters_valid) {
        printf(" mle_attach=%u mle_part_chg=%u mle_parent_chg=%u"
               " mle_detached=%u mle_child=%u mle_router=%u mle_leader=%u",
               (unsigned)snap->ot.mle_attach,
               (unsigned)snap->ot.mle_partition_changes,
               (unsigned)snap->ot.mle_parent_changes,
               (unsigned)snap->ot.mle_detached,
               (unsigned)snap->ot.mle_child,
               (unsigned)snap->ot.mle_router,
               (unsigned)snap->ot.mle_leader);
    } else {
        printf(" mle_counters=unavailable");
    }
    if (snap->ot.mac_counters_valid) {
        printf(" mac_tx=%" PRIu32 " mac_rx=%" PRIu32 " mac_ack_req=%" PRIu32 " mac_acked=%" PRIu32
               " mac_direct_exp=%" PRIu32 " mac_indirect_exp=%" PRIu32 " mac_cca=%" PRIu32
               " mac_abort=%" PRIu32 " mac_busy=%" PRIu32 " mac_dup=%" PRIu32 " mac_fcs=%" PRIu32
               " mac_unknown=%" PRIu32 " mac_sec=%" PRIu32,
               snap->ot.mac_tx, snap->ot.mac_rx, snap->ot.mac_ack_req, snap->ot.mac_acked,
               snap->ot.mac_direct_exp, snap->ot.mac_indirect_exp, snap->ot.mac_cca,
               snap->ot.mac_abort, snap->ot.mac_busy, snap->ot.mac_dup, snap->ot.mac_fcs,
               snap->ot.mac_unknown, snap->ot.mac_sec);
    } else {
        printf(" mac_counters=unavailable");
    }
    const struct lab_spinel_metrics *radio = &snap->ot.spinel;
    printf(" rcp_timeout=%" PRIu32 " rcp_reset=%" PRIu32 " rcp_restore=%" PRIu32 " spinel_parse=%" PRIu32,
           radio->timeout, radio->reset, radio->restore, radio->parse);
    if (snap->ot.echo_observed) {
        printf(" echo32_req=%" PRIu32 " echo32_reply=%" PRIu32,
               snap->ot.echo_requests, snap->ot.echo_replies);
        print_echo_history("req_seq", snap->ot.echo_history.req, NULL, snap->ot.echo_requests);
        print_echo_history("reply_seq", snap->ot.echo_history.reply, NULL, snap->ot.echo_replies);
        print_echo_history("req_ms", NULL, snap->ot.echo_history.req_ms, snap->ot.echo_requests);
        print_echo_history("reply_ms", NULL, snap->ot.echo_history.reply_ms, snap->ot.echo_replies);
        print_router_events(&snap->ot.routers);
#ifdef LAB_BTMF
        const struct lab_echo_outcomes *log = &snap->ot.outcomes;
        uint32_t size = log->attempts < LAB_ECHO_DEPTH ? log->attempts : LAB_ECHO_DEPTH;
        printf(" echo32_attempts=%" PRIu32 " echo32_outcomes=", log->attempts);
        if (!size) putchar('-');
        for (uint32_t i = log->attempts - size; i < log->attempts; ++i) {
            unsigned slot = i % LAB_ECHO_DEPTH;
            printf("%04x%c", (unsigned)log->seq[slot], log->status[slot]);
        }
#endif
    }
    printf(" sample_s=%" PRIu64 "\n", snap->uptime_s);
}

int lab_health(void)
{
    // Console commands run serialized on the REPL task; keep the snapshot off its stack.
    static struct lab_health_snapshot snap;
    bool ok = lab_health_collect(&snap);
    lab_health_print(&snap);
    return ok ? 0 : 1;
}
