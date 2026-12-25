#define _POSIX_C_SOURCE 200809L

#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "health.h"
#include "esp_heap_caps.h"
#include "esp_openthread.h"
#include "esp_openthread_lock.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "openthread/link.h"
#include "openthread/icmp6.h"
#include "openthread/message.h"
#include "openthread/platform/alarm-milli.h"
#include "openthread/thread.h"
#include "openthread/thread_ftd.h"

// Expected watchlist per board profile, in output order. These names are the
// literals passed to xTaskCreate*() in the pinned SDK and USB components.
#if defined(LAB_HEALTH_TEST_P4)
#include "usb_rcp_transport.h"
#define TEST_USB_SUFFIX " usb_ready=1 usb_fault=0 usb_halted=0 usb_disconnects=0 usb_errors=0" \
                        " usb_overflows=0 usb_tx_failures=0 usb_attempts=0 usb_reopens=0 usb_restore_requests=0"
#ifdef LAB_USB_RECOVERY
#define TEST_TASK_COUNT 9
#define TEST_P4_SUFFIX " esp_timer=2704 usb_watch=1560\n"
#else
#define TEST_TASK_COUNT 8
#define TEST_P4_SUFFIX " esp_timer=2704\n"
#endif
#define TEST_STACK_LINE \
    "stack_min_bytes caller=console_repl:1944 ot_main=4816 infra=2480 tcpip=1620 sys_evt=1412" \
    " emac_rx=3100 usb_events=2900 USB-CDC=2200" TEST_P4_SUFFIX
#else
#define TEST_USB_SUFFIX ""
#define TEST_TASK_COUNT 6
#define TEST_STACK_LINE \
    "stack_min_bytes caller=console_repl:1944 ot_main=4816 infra=2480 tcpip=1620 sys_evt=1412" \
    " w5500_tsk=1180 esp_timer=2704\n"
#endif

struct mock_task {
    const char *name;
    UBaseType_t hwm;
    bool present;
};

static struct {
    int64_t time_us;
    esp_reset_reason_t reset;
    multi_heap_info_t heap;
    uint32_t last_heap_caps;
#if defined(LAB_HEALTH_TEST_P4)
    usb_rcp_stats_t usb;
    unsigned usb_reads;
    bool clear_usb_on_lock;
#endif

    bool caller_null;
    const char *caller_name;
    UBaseType_t caller_hwm;
    struct mock_task tasks[TEST_TASK_COUNT];
    unsigned unknown_task_lookups;

    bool ot_locked;
    bool ot_lock_fail;
    unsigned ot_lock_acquires;
    unsigned ot_lock_releases;
    TickType_t last_lock_timeout;
    bool ot_instance_null;
    unsigned ot_api_calls;

    otDeviceRole role;
    otBufferInfo buffers;
    uint16_t max_children;
    otChildInfo children[16];
    bool child_present[16];
    bool ip_counters_null;
    otIpCounters ip_counters;
    bool mle_counters_null;
    otMleCounters mle_counters;
    bool mac_counters_null;
    otMacCounters mac_counters;
    struct lab_spinel_metrics spinel;
    unsigned spinel_reads;
    unsigned mac_reads;
    bool clear_mac_on_unlock;
} m;

static int fake_ot_instance;
static otIcmp6Handler *observer;
static otNeighborTableCallback neighbor_observer;
static int fake_message;
static unsigned payload;
static bool reject_registration;
static uint32_t alarm_ms, alarm_reads;

uint32_t otPlatAlarmMilliGetNow(void)
{
    assert(m.ot_locked);
    ++alarm_reads;
    return alarm_ms;
}

otError otIcmp6RegisterHandler(otInstance *ot, otIcmp6Handler *handler)
{
    assert(m.ot_locked && ot == (otInstance *)&fake_ot_instance && !observer);
    if (reject_registration) return OT_ERROR_ALREADY;
    observer = handler;
    return OT_ERROR_NONE;
}

void otThreadRegisterNeighborTableCallback(otInstance *ot, otNeighborTableCallback callback)
{
    assert(m.ot_locked && ot == (otInstance *)&fake_ot_instance);
    assert(callback && !neighbor_observer);
    neighbor_observer = callback;
}

static void neighbor(otNeighborTableEvent event, unsigned id)
{
    otNeighborTableEntryInfo entry = {.mInstance = esp_openthread_get_instance()};
    entry.mInfo.mRouter.mRloc16 = id << 10;
    neighbor_observer(event, &entry);
}

uint16_t otMessageGetLength(const otMessage *msg)
{
    assert(msg == (otMessage *)&fake_message && m.ot_locked);
    return payload + 48;
}

uint16_t otMessageGetOffset(const otMessage *msg)
{
    assert(msg == (otMessage *)&fake_message && m.ot_locked);
    return 48;
}

static uint16_t observe(unsigned type, unsigned code, unsigned size, bool multicast)
{
    otMessageInfo info = {0};
    info.mSockAddr.mFields.m8[0] = multicast ? 0xff : 0xfd;
    static uint16_t sequence = 0xfffe;
    otIcmp6Header header = { .mType = type, .mCode = code };
    header.mData.m8[2] = sequence >> 8;
    header.mData.m8[3] = sequence++;

    payload = size;
    observer->mReceiveCallback(observer->mContext, (otMessage *)&fake_message, &info, &header);
    return (uint16_t)(sequence - 1);
}
static int fake_caller_handle;
static int fake_task_handles[TEST_TASK_COUNT];

static void reset_mocks(void)
{
    memset(&m, 0, sizeof(m));
#if defined(LAB_HEALTH_TEST_P4)
    m.usb.ready = true;
#endif
    m.time_us = 3661LL * 1000000LL;
    m.reset = ESP_RST_POWERON;
    m.heap = (multi_heap_info_t){
        .total_free_bytes = 184320,
        .total_allocated_bytes = 98304,
        .largest_free_block = 131072,
        .minimum_free_bytes = 162400,
        .allocated_blocks = 245,
        .free_blocks = 12,
        .total_blocks = 257,
    };
    m.caller_name = "console_repl";
    m.caller_hwm = 1944;
    m.tasks[0] = (struct mock_task){"ot_main", 4816, true};
    m.tasks[1] = (struct mock_task){"infra", 2480, true};
    m.tasks[2] = (struct mock_task){"tcpip", 1620, true};
    m.tasks[3] = (struct mock_task){"sys_evt", 1412, true};
#if defined(LAB_HEALTH_TEST_P4)
    m.tasks[4] = (struct mock_task){"emac_rx", 3100, true};
    m.tasks[5] = (struct mock_task){"usb_events", 2900, true};
    m.tasks[6] = (struct mock_task){"USB-CDC", 2200, true};
    m.tasks[7] = (struct mock_task){"esp_timer", 2704, true};
#ifdef LAB_USB_RECOVERY
    m.tasks[8] = (struct mock_task){"usb_watch", 1560, true};
#endif
#else
    m.tasks[4] = (struct mock_task){"w5500_tsk", 1180, true};
    m.tasks[5] = (struct mock_task){"esp_timer", 2704, true};
#endif

    m.role = OT_DEVICE_ROLE_LEADER;
    m.buffers = (otBufferInfo){
        .mTotalBuffers = 65,
        .mFreeBuffers = 60,
        .mMaxUsedBuffers = 19,
        .mIp6Queue = {1, 2, 180},
        .m6loSendQueue = {2, 3, 240},
        .m6loReassemblyQueue = {0, 0, 0},
        .mMplQueue = {1, 1, 64},
        .mMleQueue = {0, 0, 0},
        .mCoapQueue = {1, 1, 90},
        .mCoapSecureQueue = {0, 0, 0},
        .mApplicationCoapQueue = {0, 0, 0},
    };
    m.max_children = 10;
    m.ip_counters = (otIpCounters){
        .mTxSuccess = 120,
        .mTxFailure = 2,
        .mRxSuccess = 118,
        .mRxFailure = 1,
    };
    m.mle_counters = (otMleCounters){
        .mDetachedRole = 1,
        .mChildRole = 0,
        .mRouterRole = 1,
        .mLeaderRole = 2,
        .mAttachAttempts = 3,
        .mPartitionIdChanges = 2,
        .mParentChanges = 1,
    };
    m.mac_counters = (otMacCounters){
        .mTxTotal = 220, .mRxTotal = 210,
        .mTxAckRequested = 180, .mTxAcked = 170,
        .mTxDirectMaxRetryExpiry = 1, .mTxIndirectMaxRetryExpiry = 2,
        .mTxErrCca = 3, .mTxErrAbort = 4, .mTxErrBusyChannel = 5,
        .mRxDuplicated = 6, .mRxErrFcs = 7,
        .mRxErrUnknownNeighbor = 8, .mRxErrSec = 9,
    };
}

// Non-OT platform mocks assert the OT lock is NOT held.
int64_t esp_timer_get_time(void)
{
    assert(!m.ot_locked);
    return m.time_us;
}

esp_reset_reason_t esp_reset_reason(void)
{
    assert(!m.ot_locked);
    return m.reset;
}

void heap_caps_get_info(multi_heap_info_t *info, uint32_t caps)
{
    assert(!m.ot_locked);
    assert(info != NULL);
    m.last_heap_caps = caps;
    *info = m.heap;
}

TaskHandle_t xTaskGetCurrentTaskHandle(void)
{
    assert(!m.ot_locked);
    return m.caller_null ? NULL : (TaskHandle_t)&fake_caller_handle;
}

char *pcTaskGetName(TaskHandle_t handle)
{
    assert(!m.ot_locked);
    assert(handle == (TaskHandle_t)&fake_caller_handle);
    return (char *)m.caller_name;
}

TaskHandle_t xTaskGetHandle(const char *name)
{
    assert(!m.ot_locked);
    assert(name != NULL);
    assert(strlen(name) < configMAX_TASK_NAME_LEN);
    for (size_t i = 0; i < sizeof(m.tasks) / sizeof(m.tasks[0]); i++) {
        if (strcmp(m.tasks[i].name, name) == 0) {
            return m.tasks[i].present ? (TaskHandle_t)&fake_task_handles[i] : NULL;
        }
    }
    // A name outside the profile means the firmware probes a task this board
    // never creates (or a renamed one).
    m.unknown_task_lookups++;
    return NULL;
}

UBaseType_t uxTaskGetStackHighWaterMark(TaskHandle_t handle)
{
    assert(!m.ot_locked);
    if (handle == (TaskHandle_t)&fake_caller_handle) return m.caller_hwm;
    for (size_t i = 0; i < sizeof(m.tasks) / sizeof(m.tasks[0]); i++) {
        if (handle == (TaskHandle_t)&fake_task_handles[i]) return m.tasks[i].hwm;
    }
    assert(!"unexpected task handle");
    return 0;
}

#if defined(LAB_HEALTH_TEST_P4)
void usb_rcp_get_stats(usb_rcp_stats_t *out)
{
    assert(!m.ot_locked);
    m.usb_reads++;
    *out = m.usb;
}
#endif

// OpenThread lock and instance mocks assert strict lock discipline.
bool esp_openthread_lock_acquire(TickType_t block_ticks)
{
    assert(!m.ot_locked);
#if defined(LAB_HEALTH_TEST_P4)
    if (m.clear_usb_on_lock) m.usb = (usb_rcp_stats_t){.ready = true};
#endif
    m.last_lock_timeout = block_ticks;
    m.ot_lock_acquires++;
    if (m.ot_lock_fail) return false;
    m.ot_locked = true;
    return true;
}

void esp_openthread_lock_release(void)
{
    assert(m.ot_locked);
    m.ot_locked = false;
    if (m.clear_mac_on_unlock) m.mac_counters = (otMacCounters){0};
    m.ot_lock_releases++;
}

otInstance *esp_openthread_get_instance(void)
{
    assert(m.ot_locked);
    return m.ot_instance_null ? NULL : (otInstance *)&fake_ot_instance;
}

otDeviceRole otThreadGetDeviceRole(otInstance *ot)
{
    assert(m.ot_locked);
    assert(ot == (otInstance *)&fake_ot_instance);
    m.ot_api_calls++;
    return m.role;
}

const char *otThreadDeviceRoleToString(otDeviceRole role)
{
    switch (role) {
    case OT_DEVICE_ROLE_DISABLED: return "disabled";
    case OT_DEVICE_ROLE_DETACHED: return "detached";
    case OT_DEVICE_ROLE_CHILD:    return "child";
    case OT_DEVICE_ROLE_ROUTER:   return "router";
    case OT_DEVICE_ROLE_LEADER:   return "leader";
    default:                      return "unknown";
    }
}

void otMessageGetBufferInfo(otInstance *ot, otBufferInfo *info)
{
    assert(m.ot_locked);
    assert(ot == (otInstance *)&fake_ot_instance);
    assert(info != NULL);
    m.ot_api_calls++;
    *info = m.buffers;
}

uint16_t otThreadGetMaxAllowedChildren(otInstance *ot)
{
    assert(m.ot_locked);
    assert(ot == (otInstance *)&fake_ot_instance);
    m.ot_api_calls++;
    return m.max_children;
}

otError otThreadGetChildInfoByIndex(otInstance *ot, uint16_t index, otChildInfo *info)
{
    assert(m.ot_locked);
    assert(ot == (otInstance *)&fake_ot_instance);
    assert(info != NULL);
    m.ot_api_calls++;
    if (index >= m.max_children || index >= 16) return OT_ERROR_INVALID_ARGS;
    if (!m.child_present[index]) return OT_ERROR_NOT_FOUND;
    *info = m.children[index];
    return OT_ERROR_NONE;
}

const otIpCounters *otThreadGetIp6Counters(otInstance *ot)
{
    assert(m.ot_locked);
    assert(ot == (otInstance *)&fake_ot_instance);
    m.ot_api_calls++;
    return m.ip_counters_null ? NULL : &m.ip_counters;
}

const otMleCounters *otThreadGetMleCounters(otInstance *ot)
{
    assert(m.ot_locked);
    assert(ot == (otInstance *)&fake_ot_instance);
    m.ot_api_calls++;
    return m.mle_counters_null ? NULL : &m.mle_counters;
}

const otMacCounters *otLinkGetCounters(otInstance *ot)
{
    assert(m.ot_locked);
    assert(ot == (otInstance *)&fake_ot_instance);
    m.ot_api_calls++;
    m.mac_reads++;
    return m.mac_counters_null ? NULL : &m.mac_counters;
}

void lab_spinel_metrics(struct lab_spinel_metrics *out)
{
    assert(m.ot_locked && !m.ot_instance_null);
    m.spinel_reads++;
    *out = m.spinel;
}

static int capture_lab_health(char *buf, size_t buf_size)
{
    fflush(stdout);
    FILE *tmp = tmpfile();
    assert(tmp != NULL);
    int saved = dup(STDOUT_FILENO);
    assert(saved >= 0);
    assert(dup2(fileno(tmp), STDOUT_FILENO) >= 0);

    int rc = lab_health();
    fflush(stdout);

    assert(dup2(saved, STDOUT_FILENO) >= 0);
    close(saved);

    rewind(tmp);
    size_t n = fread(buf, 1, buf_size - 1, tmp);
    buf[n] = '\0';
    fclose(tmp);
    return rc;
}

static void assert_key_value_grammar(const char *output)
{
    char copy[4096];
    assert(strlen(output) < sizeof(copy));
    strcpy(copy, output);

    unsigned line_count = 0;
    char *save_line = NULL;
    for (char *line = strtok_r(copy, "\n", &save_line); line != NULL;
         line = strtok_r(NULL, "\n", &save_line)) {
        line_count++;
        char *save_tok = NULL;
        char *section = strtok_r(line, " ", &save_tok);
        assert(section != NULL);
        assert(strchr(section, '=') == NULL);

        unsigned kv_count = 0;
        for (char *tok = strtok_r(NULL, " ", &save_tok); tok != NULL;
             tok = strtok_r(NULL, " ", &save_tok)) {
            char *eq = strchr(tok, '=');
            assert(eq != NULL);
            assert(eq != tok);
            assert(eq[1] != '\0');
            kv_count++;
        }
        assert(kv_count > 0);
    }
    assert(line_count >= 4);
}

static void test_reset_reasons(void)
{
    const struct {
        int code;
        const char *expected;
    } cases[] = {
        {ESP_RST_UNKNOWN, "unknown"},
        {ESP_RST_POWERON, "poweron"},
        {ESP_RST_EXT, "ext"},
        {ESP_RST_SW, "sw"},
        {ESP_RST_PANIC, "panic"},
        {ESP_RST_INT_WDT, "int_wdt"},
        {ESP_RST_TASK_WDT, "task_wdt"},
        {ESP_RST_WDT, "wdt"},
        {ESP_RST_DEEPSLEEP, "deepsleep"},
        {ESP_RST_BROWNOUT, "brownout"},
        {ESP_RST_SDIO, "sdio"},
        {ESP_RST_USB, "usb"},
        {ESP_RST_JTAG, "jtag"},
        {ESP_RST_EFUSE, "efuse"},
        {ESP_RST_PWR_GLITCH, "pwr_glitch"},
        {ESP_RST_CPU_LOCKUP, "cpu_lockup"},
        {-1, "unknown"},
        {999, "unknown"},
    };
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        assert(strcmp(lab_health_reset_name(cases[i].code), cases[i].expected) == 0);
    }
}

static void test_uptime_formatting(void)
{
    char buf[32];
    lab_health_format_uptime(0, buf, sizeof(buf));
    assert(strcmp(buf, "0d00h00m00s") == 0);

    lab_health_format_uptime(59, buf, sizeof(buf));
    assert(strcmp(buf, "0d00h00m59s") == 0);

    lab_health_format_uptime(3661, buf, sizeof(buf));
    assert(strcmp(buf, "0d01h01m01s") == 0);

    // 7-day endurance run.
    lab_health_format_uptime(7ULL * 86400ULL, buf, sizeof(buf));
    assert(strcmp(buf, "7d00h00m00s") == 0);

    // Past 32-bit millisecond wraparound (49.7 days = 4,294,967s).
    lab_health_format_uptime(5000000ULL, buf, sizeof(buf));
    assert(strcmp(buf, "57d20h53m20s") == 0);

    // Negative timer value defensively clamped to 0.
    reset_mocks();
    m.time_us = -5000000LL;
    struct lab_health_snapshot snap;
    assert(lab_health_collect(&snap));
    assert(snap.uptime_s == 0);
}

static void test_nominal_and_non_secret_output(void)
{
    reset_mocks();

    // Populate sparse children with recognizable secret-like sentinels that must never print.
    m.child_present[1] = true;
    m.children[1] = (otChildInfo){
        .mExtAddress = {.m8 = {0xde, 0xad, 0xbe, 0xef, 0x11, 0x22, 0x33, 0x44}},
        .mRloc16 = 0x4321,
        .mRxOnWhenIdle = true,
        .mIsStateRestoring = false,
        .mQueuedMessageCnt = 0,
    };
    m.child_present[4] = true;
    m.children[4] = (otChildInfo){
        .mExtAddress = {.m8 = {0xca, 0xfe, 0xba, 0xbe, 0x55, 0x66, 0x77, 0x88}},
        .mRloc16 = 0x4324,
        .mRxOnWhenIdle = false,
        .mIsStateRestoring = false,
        .mQueuedMessageCnt = 3,
    };
    m.child_present[9] = true;
    m.children[9] = (otChildInfo){
        .mExtAddress = {.m8 = {0xaa, 0xbb, 0xcc, 0xdd, 0x99, 0x00, 0x12, 0x34}},
        .mRloc16 = 0x4329,
        .mRxOnWhenIdle = false,
        .mIsStateRestoring = true,
        .mQueuedMessageCnt = 2,
    };

    char out[4096];
    int rc = capture_lab_health(out, sizeof(out));
    assert(rc == 0);
    assert(!m.ot_locked);
    assert(m.ot_lock_acquires == 1);
    assert(m.ot_lock_releases == 1);
    assert(m.last_lock_timeout == pdMS_TO_TICKS(LAB_HEALTH_OT_LOCK_TIMEOUT_MS));
    assert(m.last_heap_caps == (MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));

    assert_key_value_grammar(out);
    assert(strstr(out, "health uptime_s=3661 uptime=0d01h01m01s reset=poweron reset_code=1\n") != NULL);
    assert(strstr(out, "heap_internal free=184320 min_free=162400 largest=131072 alloc=98304 free_blocks=12 alloc_blocks=245"
                       TEST_USB_SUFFIX "\n") != NULL);
    assert(strstr(out, TEST_STACK_LINE) != NULL);
    assert(strstr(out, "ot_buffers total=65 free=60 used=5 max_used=19 ip6_mb=1/2 6lo_tx_mb=2/3 6lo_rx_mb=0/0 mpl_mb=1/1 mle_mb=0/0 coap_mb=1/1 coap_sec_mb=0/0 app_coap_mb=0/0\n") != NULL);
    assert(strstr(out, "ot_children role=leader active=2 restoring=1 total=3 max=10 free=7 sleepy=2 queued_msgs=5\n") != NULL);
    assert(strstr(out, "ot_counters ip_tx_ok=120 ip_tx_err=2 ip_rx_ok=118 ip_rx_err=1"
                       " mle_attach=3 mle_part_chg=2 mle_parent_chg=1 mle_detached=1 mle_child=0 mle_router=1 mle_leader=2"
                       " mac_tx=220 mac_rx=210 mac_ack_req=180 mac_acked=170 mac_direct_exp=1 mac_indirect_exp=2"
                       " mac_cca=3 mac_abort=4 mac_busy=5 mac_dup=6 mac_fcs=7 mac_unknown=8 mac_sec=9"
                       " rcp_timeout=0 rcp_reset=0 rcp_restore=0 spinel_parse=0 sample_s=3661\n") != NULL);

    // Ensure no child addresses or RLOCs leak into diagnostics.
    assert(strstr(out, "deadbeef") == NULL);
    assert(strstr(out, "cafebabe") == NULL);
    assert(strstr(out, "4321") == NULL);
}

#if defined(LAB_HEALTH_TEST_P4)
static void test_usb_snapshot(void)
{
    char out[4096];
    for (unsigned timeout = 0; timeout <= 1; timeout++) {
        reset_mocks();
        m.ot_lock_fail = timeout;
        m.usb = (usb_rcp_stats_t){
            .fault = true, .halted = true, .disconnects = 1, .usb_errors = 2, .rx_overflows = 3,
            .tx_failures = UINT32_MAX, .recovery_attempts = 5, .recoveries = 4, .rcp_restorations = 6,
        };
        // A concurrent recovery while waiting for OT must not alter the sample.
        m.clear_usb_on_lock = true;
        assert(capture_lab_health(out, sizeof(out)) == (int)timeout);
        assert(m.usb_reads == 1 && m.usb.ready && !m.usb.fault && m.ot_lock_acquires == 1);
        assert(strstr(out, "alloc_blocks=245 usb_ready=0 usb_fault=1 usb_halted=1 usb_disconnects=1"
                           " usb_errors=2 usb_overflows=3 usb_tx_failures=4294967295 usb_attempts=5"
                           " usb_reopens=4 usb_restore_requests=6\n"));
        assert((strstr(out, "reason=lock_timeout") != NULL) == !!timeout);
        assert(capture_lab_health(out, sizeof(out)) == (int)timeout);
        assert(m.usb_reads == 2 && strstr(out, "alloc_blocks=245" TEST_USB_SUFFIX "\n"));
    }
    // A disconnected channel can still be retrying before the hard halt.
    reset_mocks();
    m.ot_instance_null = true;
    m.usb = (usb_rcp_stats_t){.fault = true, .disconnects = 1};
    assert(capture_lab_health(out, sizeof(out)) == 1);
    assert(m.usb_reads == 1 && strstr(out, " usb_ready=0 usb_fault=1 usb_halted=0 usb_disconnects=1 "));
    assert(strstr(out, "reason=no_instance"));
}
#endif

static void test_mac_snapshot(void)
{
    reset_mocks();
    // A pointer retained past unlock would now yield all zeroes.
    m.clear_mac_on_unlock = true;
    struct lab_health_snapshot snap;
    assert(lab_health_collect(&snap));
    assert(!m.ot_locked && m.mac_reads == 1 && m.spinel_reads == 1 && m.mac_counters.mTxTotal == 0);
    assert(snap.ot.mac_counters_valid && snap.ot.mac_tx == 220 && snap.ot.mac_rx == 210);
    assert(snap.ot.mac_ack_req == 180 && snap.ot.mac_acked == 170);
    assert(snap.ot.mac_direct_exp == 1 && snap.ot.mac_indirect_exp == 2);
    assert(snap.ot.mac_cca == 3 && snap.ot.mac_abort == 4 && snap.ot.mac_busy == 5);
    assert(snap.ot.mac_dup == 6 && snap.ot.mac_fcs == 7);
    assert(snap.ot.mac_unknown == 8 && snap.ot.mac_sec == 9);

    // Losing MAC counters alone must not discard IP or MLE counters.
    m.mac_counters_null = true;
    assert(lab_health_collect(&snap));
    assert(!snap.ot.mac_counters_valid && snap.ot.ip_counters_valid && snap.ot.mle_counters_valid);
    char out[4096];
    assert(capture_lab_health(out, sizeof(out)) == 0);
    assert(strstr(out, " mle_leader=2 mac_counters=unavailable rcp_timeout=0 rcp_reset=0 rcp_restore=0 spinel_parse=0 sample_s=3661\n") != NULL);
    assert(strstr(out, " mac_tx=") == NULL);
    assert(!strstr(out, " mac_unknown=") && !strstr(out, " mac_sec="));

    reset_mocks();
    m.spinel = (struct lab_spinel_metrics){.timeout = 1, .reset = 2, .restore = 3, .parse = UINT32_MAX};
    memset(&m.mac_counters, 0xff, sizeof(m.mac_counters));
    assert(capture_lab_health(out, sizeof(out)) == 0);
    assert(strstr(out, " mle_leader=2 mac_tx=4294967295 mac_rx=4294967295 mac_ack_req=4294967295"
                       " mac_acked=4294967295 mac_direct_exp=4294967295 mac_indirect_exp=4294967295"
                       " mac_cca=4294967295 mac_abort=4294967295 mac_busy=4294967295"
                       " mac_dup=4294967295 mac_fcs=4294967295"
                       " mac_unknown=4294967295 mac_sec=4294967295"
                       " rcp_timeout=1 rcp_reset=2 rcp_restore=3 spinel_parse=4294967295 sample_s=3661\n") != NULL);
}

static void test_task_edge_cases(void)
{
    reset_mocks();
    m.tasks[1].present = false; // infra not started yet (idle/manual mode)
    m.caller_name = "Tmr Svc=1:2";

    char out[4096];
    assert(capture_lab_health(out, sizeof(out)) == 0);
    assert_key_value_grammar(out);
    assert(strstr(out, "caller=Tmr_Svc_1_2:1944") != NULL);
    assert(strstr(out, "infra=inactive") != NULL);

    reset_mocks();
    m.caller_name = NULL;
    assert(capture_lab_health(out, sizeof(out)) == 0);
    assert_key_value_grammar(out);
    assert(strstr(out, "caller=unknown:1944") != NULL);

    reset_mocks();
    m.caller_null = true;
    assert(capture_lab_health(out, sizeof(out)) == 0);
    assert_key_value_grammar(out);
    assert(strstr(out, "caller=unknown:unknown") != NULL);
}

// The watchlist must match the board profile exactly: every expected task is
// probed once, in order, and no task from another board is probed.
static void test_board_watchlist(void)
{
    reset_mocks();
    struct lab_health_snapshot snap;
    assert(lab_health_collect(&snap));
    assert(m.unknown_task_lookups == 0);
    assert(snap.task_count == 1u + TEST_TASK_COUNT);
    assert(snap.task_count <= LAB_HEALTH_MAX_TASKS);
    assert(snap.tasks[0].is_caller);
    for (size_t i = 0; i < TEST_TASK_COUNT; i++) {
        const struct lab_health_task *t = &snap.tasks[1 + i];
        assert(!t->is_caller);
        assert(t->present);
        assert(strcmp(t->name, m.tasks[i].name) == 0);
        assert(t->min_free_bytes == m.tasks[i].hwm);
        assert(strlen(m.tasks[i].name) < configMAX_TASK_NAME_LEN);
    }

    char out[4096];
    assert(capture_lab_health(out, sizeof(out)) == 0);
#if defined(LAB_HEALTH_TEST_P4)
    assert(strstr(out, "w5500_tsk") == NULL);

    // Before usb_rcp_start() and ethernet_init_all() the driver tasks do not
    // exist yet; each is reported independently and the rest stay readable.
    reset_mocks();
    m.tasks[4].present = false;
    m.tasks[5].present = false;
    m.tasks[6].present = false;
    assert(capture_lab_health(out, sizeof(out)) == 0);
    assert_key_value_grammar(out);
    assert(strstr(out, " sys_evt=1412 emac_rx=inactive usb_events=inactive USB-CDC=inactive" TEST_P4_SUFFIX) != NULL);

    reset_mocks();
    m.tasks[6].present = false;
    assert(capture_lab_health(out, sizeof(out)) == 0);
    assert(strstr(out, " emac_rx=3100 usb_events=2900 USB-CDC=inactive" TEST_P4_SUFFIX) != NULL);

#ifdef LAB_USB_RECOVERY
    reset_mocks();
    m.tasks[8].present = false;
    assert(capture_lab_health(out, sizeof(out)) == 0);
    assert(strstr(out, " USB-CDC=2200 esp_timer=2704 usb_watch=inactive\n") != NULL);
#else
    assert(strstr(out, "usb_watch") == NULL);
#endif

    // Driver stacks stay visible when OpenThread cannot be sampled, which is
    // the state a wedged USB radio owner produces.
    reset_mocks();
    m.ot_lock_fail = true;
    assert(capture_lab_health(out, sizeof(out)) == 1);
    assert(strstr(out, TEST_STACK_LINE) != NULL);
    assert(strstr(out, "ot_status state=unavailable reason=lock_timeout sample_s=3661\n") != NULL);
#else
    assert(strstr(out, "emac_rx") == NULL);
    assert(strstr(out, "usb_events") == NULL);
    assert(strstr(out, "USB-CDC") == NULL);
#endif
}

static void test_ot_unavailable_paths(void)
{
    char out[4096];

    // Lock timeout: system metrics still reported, OT calls never made, returns 1.
    reset_mocks();
    m.ot_lock_fail = true;
    m.reset = ESP_RST_TASK_WDT;
    assert(capture_lab_health(out, sizeof(out)) == 1);
    assert(!m.ot_locked);
    assert(m.ot_lock_acquires == 1);
    assert(m.ot_lock_releases == 0);
    assert(m.ot_api_calls == 0 && m.spinel_reads == 0);
    assert_key_value_grammar(out);
    assert(strstr(out, "reset=task_wdt reset_code=6") != NULL);
    assert(strstr(out, "heap_internal free=184320") != NULL);
    assert(strstr(out, "stack_min_bytes caller=console_repl:1944") != NULL);
    assert(strstr(out, "ot_status state=unavailable reason=lock_timeout sample_s=3661\n") != NULL);

    // NULL OT instance: lock acquired AND released, zero OT API calls, returns 1.
    reset_mocks();
    m.ot_instance_null = true;
    assert(capture_lab_health(out, sizeof(out)) == 1);
    assert(!m.ot_locked);
    assert(m.ot_lock_acquires == 1);
    assert(m.ot_lock_releases == 1);
    assert(m.ot_api_calls == 0 && m.spinel_reads == 0);
    assert_key_value_grammar(out);
    assert(strstr(out, "ot_status state=unavailable reason=no_instance sample_s=3661\n") != NULL);
}

static void test_buffer_and_child_boundaries(void)
{
    char out[4096];

    // Unknown buffer sentinels + NULL counter pointers + full child table.
    reset_mocks();
    m.buffers.mTotalBuffers = 0xffff;
    m.buffers.mFreeBuffers = 0xffff;
    m.buffers.mMaxUsedBuffers = 42;
    m.max_children = 2;
    m.child_present[0] = true;
    m.child_present[1] = true;
    m.children[0].mRxOnWhenIdle = true;
    m.children[1].mRxOnWhenIdle = false;
    m.ip_counters_null = true;
    m.mle_counters_null = true;
    m.mac_counters_null = true;

    assert(capture_lab_health(out, sizeof(out)) == 0);
    assert_key_value_grammar(out);
    assert(strstr(out, "ot_buffers total=unknown free=unknown used=unknown max_used=42") != NULL);
    assert(strstr(out, "ot_children role=leader active=2 restoring=0 total=2 max=2 free=0 sleepy=1 queued_msgs=0\n") != NULL);
    assert(strstr(out, "ot_counters ip_counters=unavailable mle_counters=unavailable mac_counters=unavailable rcp_timeout=0 rcp_reset=0 rcp_restore=0 spinel_parse=0 sample_s=3661\n") != NULL);

    // Defensive clamp if free > total (no unsigned underflow).
    reset_mocks();
    m.buffers.mTotalBuffers = 10;
    m.buffers.mFreeBuffers = 12;
    m.max_children = 0;
    m.role = OT_DEVICE_ROLE_DETACHED;
    assert(capture_lab_health(out, sizeof(out)) == 0);
    assert_key_value_grammar(out);
    assert(strstr(out, "ot_buffers total=10 free=12 used=0 ") != NULL);
    assert(strstr(out, "ot_children role=detached active=0 restoring=0 total=0 max=0 free=0 sleepy=0 queued_msgs=0\n") != NULL);
}

#ifdef LAB_BTMF
#define OUTCOME_LOG(value) " echo32_attempts=" value
#else
#define OUTCOME_LOG(value) ""
#endif

static void test_echo(void)
{
    reset_mocks();
    char out[4096];
    reject_registration = true;
    assert(esp_openthread_lock_acquire(1));
    lab_health_watch_echo(esp_openthread_get_instance());
    esp_openthread_lock_release();
    assert(!observer && capture_lab_health(out, sizeof(out)) == 0 && !strstr(out, "echo32_"));
    assert(neighbor_observer && !strstr(out, "router_events=") && !strstr(out, "router_log="));
    reject_registration = false;
    assert(esp_openthread_lock_acquire(1));
    lab_health_watch_echo(esp_openthread_get_instance());
    lab_health_watch_echo(esp_openthread_get_instance());
    neighbor(OT_NEIGHBOR_TABLE_EVENT_CHILD_ADDED, 3);
    neighbor(OT_NEIGHBOR_TABLE_EVENT_CHILD_MODE_CHANGED, 3);
    neighbor(OT_NEIGHBOR_TABLE_EVENT_CHILD_REMOVED, 3);
    esp_openthread_lock_release();
    assert(capture_lab_health(out, sizeof(out)) == 0);
    assert(strstr(out, " req_seq=- reply_seq=- req_ms=- reply_ms=- router_events=0 router_log=-" OUTCOME_LOG("0 echo32_outcomes=-") " sample_s=3661\n"));
    assert(esp_openthread_lock_acquire(1));
    alarm_ms = UINT32_MAX - 1;
    observe(128, 0, 32, false);
    neighbor(OT_NEIGHBOR_TABLE_EVENT_ROUTER_ADDED, 10);
    ++alarm_ms;
    observe(129, 0, 32, false);
    neighbor(OT_NEIGHBOR_TABLE_EVENT_ROUTER_REMOVED, 10);
    ++alarm_ms;
    observe(128, 0, 32, false);
    neighbor(OT_NEIGHBOR_TABLE_EVENT_ROUTER_ADDED, 11);
    observe(128, 0, 32, true);
    observe(129, 1, 32, false);
    observe(128, 0, 8, false);
    observe(133, 0, 32, false);
#ifdef LAB_BTMF
    lab_echo_outcome(NULL, 55, 'q');
    lab_echo_outcome(esp_openthread_get_instance(), 0xfffe, 'q');
    lab_echo_outcome(esp_openthread_get_instance(), 0, 'a');
#endif
    assert(alarm_reads == 6);
    esp_openthread_lock_release();
    assert(capture_lab_health(out, sizeof(out)) == 0);
    assert(strstr(out, " spinel_parse=0 echo32_req=2 echo32_reply=1 req_seq=fffe0000 reply_seq=ffff"
                       " req_ms=fffffffe00000000 reply_ms=ffffffff"
                       " router_events=3 router_log=+0afffffffe-0affffffff+0b00000000" OUTCOME_LOG("2 echo32_outcomes=fffeq0000a") " sample_s=3661\n"));
    assert(esp_openthread_lock_acquire(1));
    for (unsigned i = 0; i < 17; i++) {
        ++alarm_ms;
        observe(128, 0, 32, false);
#ifdef LAB_BTMF
        lab_echo_outcome(esp_openthread_get_instance(), i, "sapfq"[i % 5]);
#endif
        if (i < 7)
            neighbor(i % 2 ? OT_NEIGHBOR_TABLE_EVENT_ROUTER_ADDED : OT_NEIGHBOR_TABLE_EVENT_ROUTER_REMOVED,
                     11 + (i + 1) / 2);
    }
    esp_openthread_lock_release();
    assert(capture_lab_health(out, sizeof(out)) == 0);
    assert(strstr(out, " req_seq=0006000700080009000a000b000c000d000e000f001000110012001300140015 reply_seq=ffff"
                       " req_ms=0000000200000003000000040000000500000006000000070000000800000009"
                       "0000000a0000000b0000000c0000000d0000000e0000000f0000001000000011"
                       " reply_ms=ffffffff router_events=10 router_log="
                       "+0b00000000-0b00000001+0c00000002-0c00000003"
                       "+0d00000004-0d00000005+0e00000006-0e00000007"
                       OUTCOME_LOG("19 echo32_outcomes=0001a0002p0003f0004q0005s0006a0007p0008f"
                                   "0009q000as000ba000cp000df000eq000fs0010a")
                       " sample_s=3661\n"));
    assert_key_value_grammar(out);
}

static int emit_soak_fixture(bool watch)
{
    reset_mocks();
    for (unsigned i = 0; i < 3; i++) {
        if (watch) {
            assert(esp_openthread_lock_acquire(1));
            if (!i) lab_health_watch_echo(esp_openthread_get_instance());
            else for (unsigned n = 0; n < 20; n++) {
                alarm_ms = m.time_us / 1000 + n * 30000 + 1000;
                if (!n) neighbor(i == 1 ? OT_NEIGHBOR_TABLE_EVENT_ROUTER_ADDED :
                                 OT_NEIGHBOR_TABLE_EVENT_ROUTER_REMOVED, 10);
                uint16_t seq = observe(128, 0, 32, false);
#ifdef LAB_BTMF
                lab_echo_outcome(esp_openthread_get_instance(), seq, 'q');
#else
                (void)seq;
#endif
                alarm_ms += 50;
                if (i != 1 || n) observe(129, 0, 32, false);
            }
            esp_openthread_lock_release();
        }
        m.time_us = (3600LL + (int64_t)i * 600LL) * 1000000LL;
        if (i > 0) {
            m.ip_counters.mTxSuccess += 10u;
            m.ip_counters.mRxSuccess += 10u;
            m.mac_counters.mTxTotal += 20u;
            m.mac_counters.mRxTotal += 18u;
            m.mac_counters.mTxAckRequested += 16u;
            m.mac_counters.mTxAcked += 15u;
        }
        if (lab_health() != 0) return 1;
    }
    return 0;
}

int main(int argc, char **argv)
{
    if (argc == 2 && (!strcmp(argv[1], "--emit-soak") || !strcmp(argv[1], "--emit-echo"))) {
        return emit_soak_fixture(!strcmp(argv[1], "--emit-echo"));
    }
    if (argc != 1) {
        fprintf(stderr, "usage: %s [--emit-soak]\n", argv[0]);
        return 2;
    }

    test_reset_reasons();
    test_uptime_formatting();
    test_nominal_and_non_secret_output();
#if defined(LAB_HEALTH_TEST_P4)
    test_usb_snapshot();
#endif
    test_mac_snapshot();
    test_task_edge_cases();
    test_board_watchlist();
    test_ot_unavailable_paths();
    test_buffer_and_child_boundaries();
    test_echo();
#if defined(LAB_USB_RECOVERY)
    puts("PASS  health diagnostics host tests (p4 USB recovery profile)");
#elif defined(LAB_HEALTH_TEST_P4)
    puts("PASS  health diagnostics host tests (p4 usb/ip101 profile)");
#else
    puts("PASS  health diagnostics host tests");
#endif
    return 0;
}
