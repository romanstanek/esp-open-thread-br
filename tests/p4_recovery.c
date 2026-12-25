// Reuse the pinned component's actual driver callbacks and fake CDC host.
// Its standalone main relies on C's implicit return for that name only.
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wreturn-type"
#define main transport_test_main
#include "transport.c"
#undef main
#pragma GCC diagnostic pop
#include "usb_status.h"
#include "usb_recovery.h"

static bool busy, locked, disconnect_on_lock;
static unsigned lost, lock_attempts;
static void infra_disconnect(void) { lost++; }
static bool esp_openthread_lock_acquire(unsigned timeout)
{
    assert(!timeout && !locked);
    lock_attempts++;
    if (busy) return false;
    if (disconnect_on_lock) disconnect();
    locked = true;
    return true;
}
static void esp_openthread_lock_release(void)
{
    assert(locked);
    locked = false;
}
typedef int otInstance;
typedef int otError;
enum { OT_ERROR_NONE = 0 };
static otInstance instance;
static bool seen, lose_query, nested;
static unsigned probes;
static int query_error;
static void lab_usb_notice_begin(void) { seen = false; }
static bool lab_usb_notice_seen(void) { return seen; }
static void lab_usb_on_failure(void);
static otError otPlatRadioGetTransmitPower(otInstance *ot, int8_t *value)
{
    assert(ot == &instance && seen && !locked);
    probes++;
    *value = 10;
    if (lose_query || nested) disconnect();
    if (nested) lab_usb_on_failure();
    return query_error;
}
#ifdef LAB_OTA
static bool validated;
static bool trial_usb_restart_allowed(void) { return validated; }
#endif
#include "usb_watch.h"

static void supervisor_at(uint64_t ms, uint64_t expected_due);

static void stalled_owner(uint64_t start)
{
    const uint64_t grace = 900000, last_healthy = start + 3000;
    const uint64_t due = last_healthy + grace;
    // Nothing has processed a select timeout yet. An open CDC and free
    // mutex cannot cancel the deadline started while waiting for OT.
    int previous_closes = closes;
    supervisor_at(start, start + grace);
    clock_us = (int64_t)(start + 1) * 1000;
    lab_usb_owner(&instance);
    supervisor_at(start + 2, 0);
    supervisor_at(last_healthy, 0); // age 2999 ms
    supervisor_at(last_healthy + 1, due); // age 3000 ms
    assert(lab_usb_health(true) == USB_RCP_HEALTH_UNKNOWN && !locked);
    supervisor_at(due - 2, due);
    clock_us = (int64_t)(due - 1) * 1000;
    lab_usb_owner(&instance);
    supervisor_at(due, 0);

    // A second stall lasts the full grace. Neither a successful lock nor
    // the passage of time alone counts as fresh progress.
    supervisor_at(due + 2999, due + grace);
    supervisor_at(due + grace - 1, due + grace);
    assert(!busy && !locked && lab_usb_available() && !probes && closes == previous_closes);
    clock_us = (int64_t)(due + grace) * 1000;
    if (!setjmp(rebooted)) {
        lab_usb_supervisor_step(LAB_USB_RUNNING);
        assert(false);
    }
    assert(restarts == 1 && !probes && !locked);
}

static void initial_watch(bool fatal)
{
    assert(usb_rcp_start() == ESP_OK);
#ifdef LAB_OTA
    validated = !fatal;
#endif
    // Exercise one real open timeout, then advance past twice the grace period.
    failures = 1;
    assert(connect_once() == ESP_ERR_TIMEOUT);
    lab_usb_supervisor_step(LAB_USB_WAIT_CDC);
    clock_us = 1800000000;
    lab_usb_supervisor_step(LAB_USB_WAIT_CDC);
    assert(!restarts && !s_stats.restart_due_uptime_ms && !driver_open);
    if (!fatal) {
        // A disconnect while setting up CDC is retryable, even with fault set.
        inject_on_setup = BEFORE_READY;
        assert(connect_once() == ESP_FAIL && usb_rcp_get_link_state().fault);
        lab_usb_supervisor_step(LAB_USB_WAIT_CDC);
        assert(!s_stats.restart_due_uptime_ms && !s_stats.halted);
        assert(connect_once() == ESP_OK);
        clock_us = 1900000000;
        lab_usb_supervisor_step(LAB_USB_WAIT_OT);
        assert(s_stats.restart_due_uptime_ms == 2800000 && !restarts && !lock_attempts);
        stalled_owner(1900000);
        return;
    }

    // A dead USB host parks both its event task and the waiting boot owner.
    host_error = ESP_FAIL;
    if (!setjmp(parked)) {
        usb_events(NULL);
        assert(false);
    }
    if (!setjmp(parked)) {
        usb_rcp_wait_ready();
        assert(false);
    }
    assert(s_stats.halted && !driver_open && !restarts);
#ifdef LAB_OTA
    lab_usb_supervisor_step(LAB_USB_WAIT_CDC);
    clock_us += 1000000000;
    lab_usb_supervisor_step(LAB_USB_WAIT_CDC);
    assert(!s_stats.restart_due_uptime_ms && !restarts);
    validated = true;
#endif
    clock_us = 3000000000LL;
    lab_usb_supervisor_step(LAB_USB_WAIT_CDC);
    assert(s_stats.restart_due_uptime_ms == 3900000 && !restarts);
    clock_us = 3899999000LL;
    lab_usb_supervisor_step(LAB_USB_WAIT_CDC);
    assert(!restarts);
    clock_us = 3900000000LL;
    if (!setjmp(rebooted)) {
        lab_usb_supervisor_step(LAB_USB_WAIT_CDC);
        assert(false);
    }
    assert(restarts == 1 && !probes && !lock_attempts);
}

static void incompatible_radio(void)
{
    // CDC is healthy. RadioSpinel rejects the reported radio capabilities
    // during Init and the callback runs before the first owner tick.
    assert(usb_rcp_start() == ESP_OK && usb_rcp_wait_ready() == ESP_OK);
    assert(lab_usb_available());
    if (!setjmp(parked)) {
        lab_usb_incompatible();
        assert(false);
    }
    assert(s_stats.halted && !strcmp(s_stats.halt_reason.reason, "Incompatible Spinel radio"));
    assert(lost == 1 && usb_quarantined && !lab_usb_available() && !s_stats.recoveries);
    clock_us = 1800000000;
    lab_usb_supervisor_step(LAB_USB_WAIT_OT);
#ifdef LAB_OTA
    assert(usb_trial_interrupted && !lab_usb_trial_ready());
    assert(!s_stats.restart_due_uptime_ms && !restarts);
    validated = true;
    lab_usb_supervisor_step(LAB_USB_WAIT_OT);
#endif
    assert(s_stats.restart_due_uptime_ms == 2700000 && !restarts);
    clock_us = 2700000000LL;
    if (!setjmp(rebooted)) {
        lab_usb_supervisor_step(LAB_USB_WAIT_OT);
        assert(false);
    }
    assert(restarts == 1 && !probes && !lock_attempts);
}

static void gated_watch(void)
{
    assert(usb_rcp_start() == ESP_OK && usb_rcp_wait_ready() == ESP_OK);
    busy = true;
    clock_us = 1800000000;
#ifdef LAB_OTA
    // Pending metadata must not start the USB timer, even when CDC is lost.
    lab_usb_supervisor_step(LAB_USB_RUNNING);
    lab_usb_supervisor_step(LAB_USB_WAIT_OT);
    clock_us += 1000000000;
    lab_usb_supervisor_step(LAB_USB_RUNNING);
    assert(!s_stats.restart_due_uptime_ms && !restarts);
    assert(lab_usb_trial_ready());
    validated = true;
#endif
    lab_usb_supervisor_step(LAB_USB_RUNNING);
    assert(!restarts && s_stats.restart_due_uptime_ms == (uint64_t)clock_us / 1000 + 900000);
    busy = false;
    lab_usb_owner(&instance);
    lab_usb_supervisor_step(LAB_USB_RUNNING);
    assert(!s_stats.restart_due_uptime_ms && !restarts);
    disconnect();
    lab_usb_owner(&instance);
    seen = true;
    lab_usb_owner(&instance);
    assert(lab_usb_available() && probes == 1);
#ifdef LAB_OTA
    assert(!lab_usb_trial_ready()); // Successful reopening cannot hide interruption.
#endif
    disconnect();
    lab_usb_supervisor_step(LAB_USB_RUNNING);
    clock_us += 899999000;
    lab_usb_supervisor_step(LAB_USB_RUNNING);
    assert(!restarts);
    clock_us += 1000;
    if (!setjmp(rebooted)) {
        lab_usb_supervisor_step(LAB_USB_RUNNING);
        assert(false);
    }
    assert(restarts == 1);
}

static void supervisor_at(uint64_t ms, uint64_t expected_due)
{
    clock_us = (int64_t)ms * 1000;
    lab_usb_supervisor_step(LAB_USB_RUNNING);
    assert(!restarts && s_stats.restart_due_uptime_ms == expected_due);
}

static void mixed_watch(const char *scenario)
{
    const uint64_t start = 1800000, grace = 900000;
    bool initial = !strcmp(scenario, "mixed-initial");
    bool fault_first = !strcmp(scenario, "mixed-fault");
    bool cancel = !strcmp(scenario, "mixed-cancel");
    assert(usb_rcp_start() == ESP_OK && usb_rcp_wait_ready() == ESP_OK);
#ifdef LAB_OTA
    validated = true;
#endif
    // Only a missed sample after a healthy one uses the last healthy time.
    if (!initial) {
        clock_us = (int64_t)(start - 1000) * 1000;
        lab_usb_owner(&instance);
        supervisor_at(start - 1000, 0);
    }
    const uint64_t due = start + grace - (initial || fault_first ? 0 : 1000);
    if (fault_first) disconnect();
    busy = !fault_first;
    supervisor_at(start, due);
    if (!fault_first) disconnect();
    supervisor_at(due - 4000, due);

    // Successful reopen still needs a healthy supervisor sample. A busy
    // owner cannot cancel or extend the existing deadline.
    busy = false;
    lab_usb_owner(&instance);
    seen = true;
    lab_usb_owner(&instance);
    assert(lab_usb_available() && usb_confirmations == 1);
    busy = true;
    supervisor_at(due - 2, due);
    if (cancel) {
        busy = false;
        lab_usb_owner(&instance);
        supervisor_at(due - 1, 0);
        supervisor_at(due, 0);
        disconnect();
        supervisor_at(due + 1000, due + 1000 + grace);
        lab_usb_owner(&instance);
        assert(!seen && s_stats.recoveries == 2 && !lab_usb_available());

        // The disconnect callback wins just after the owner's first
        // ready snapshot, at the deadline for the missing reset notice.
        clock_us = usb_deadline;
        armed = AFTER_READY;
        if (setjmp(parked)) assert(false);
        lab_usb_owner(&instance);
        assert(!armed && !s_stats.halted && s_stats.recoveries == 3);
        assert(!seen && !lab_usb_available() && usb_confirmations == 1 && probes == 1);
        supervisor_at(due + 3100, due + 1000 + grace);
        seen = true;
        lab_usb_owner(&instance);
        assert(lab_usb_available() && usb_confirmations == 2 && probes == 2);
        supervisor_at(due + 3200, 0);
        return;
    }
    // A free lock with stale owner progress must retain a known fault's
    // original deadline, even after quarantine cleared.
    if (fault_first) busy = false;
    supervisor_at(due - 1, due);
    clock_us = (int64_t)due * 1000;
    if (!setjmp(rebooted)) {
        lab_usb_supervisor_step(LAB_USB_RUNNING);
        assert(false);
    }
    assert(restarts == 1 && s_stats.restart_due_uptime_ms == due);
}

static void radio_init(void)
{
    assert(usb_rcp_start() == ESP_OK && usb_rcp_wait_ready() == ESP_OK);
    // Connecting the radio after a long boot wait must not immediately restart the host.
    clock_us = 1800000000;
    usb_rcp_supervise(lab_usb_health(false));
    assert(s_stats.restart_due_uptime_ms == 2700000 && !restarts);
    lab_usb_owner(&instance);
    usb_rcp_supervise(lab_usb_health(true));
    assert(!s_stats.restart_due_uptime_ms);
    assert(lab_usb_health(true) == USB_RCP_HEALTHY && lab_usb_available());
    lab_usb_owner(&instance);
    assert(!lost && !probes && !s_stats.recoveries);
}

static void radio_fault(void)
{
    radio_init();
    busy = true;
    assert(lab_usb_health(true) == USB_RCP_HEALTH_UNKNOWN);
    busy = false;
    disconnect();
    assert(!lab_usb_available() && lab_usb_health(true) == USB_RCP_UNHEALTHY);
    // The supervisor must never touch the CDC handle, even while idle.
    assert(!closes && !probes);
    lab_usb_owner(&instance);
    assert(lost == 1 && usb_rcp_get_link_state().ready && !lab_usb_available());
    assert(lab_usb_health(true) == USB_RCP_UNHEALTHY && !locked);
    lab_usb_owner(&instance);
    assert(!probes && !lab_usb_available() && !usb_confirmations);
    seen = true;
    lab_usb_owner(&instance);
    assert(lab_usb_health(true) == USB_RCP_HEALTHY && lab_usb_available());
    lab_usb_owner(&instance);
    assert(probes == 1 && usb_confirmations == 1);

    // Native reset fallback can run between two supervisor samples.
    disconnect();
    lab_usb_on_failure();
    assert(lost == 2 && !seen && !lab_usb_available());
    seen = true;
    nested = true;
    lab_usb_owner(&instance);
    assert(!lab_usb_available() && !seen && probes == 2 && usb_confirmations == 1);
    nested = false;
    seen = true;
    lab_usb_owner(&instance);
    assert(probes == 3 && usb_confirmations == 2 && lab_usb_available());
    assert(usb_idle_attempts == 1 && s_stats.recoveries == 3);
    disconnect_on_lock = true;
    assert(lab_usb_health(true) == USB_RCP_UNHEALTHY && !locked && !lab_usb_available());
    puts("PASS  idle USB loss and nested recovery require fresh notification and power query");
}

static void radio_negative(const char *scenario)
{
    radio_init();
    disconnect();
    lab_usb_owner(&instance);
    if (!strcmp(scenario, "unplug") || !strcmp(scenario, "query")) {
        // A second disconnect invalidates both successful and failed replies.
        // The next owner tick must reopen before another power query.
        if (setjmp(parked)) assert(false);
        query_error = !strcmp(scenario, "unplug");
        seen = lose_query = true;
        lab_usb_owner(&instance);
        assert(usb_rcp_get_link_state().fault && usb_quarantined && !usb_confirmations && probes == 1);
        lose_query = false;
        lab_usb_owner(&instance);
        assert(s_stats.recoveries == 2 && !seen && !lab_usb_available() && probes == 1);
    }
    if (!strcmp(scenario, "unplug")) {
        // A nested recovery has already reopened CDC when the superseded
        // transaction returns an error. Only its attempt number is stale.
        seen = nested = true;
        lab_usb_owner(&instance);
        assert(s_stats.recoveries == 3 && usb_rcp_get_link_state().ready && !seen);
        assert(usb_quarantined && !s_stats.halted && !usb_confirmations && probes == 2);
        nested = false;
        query_error = 0;
        lab_usb_owner(&instance);
        assert(!lab_usb_available() && probes == 2);
        seen = true;
        lab_usb_owner(&instance);
        assert(lab_usb_available() && usb_confirmations == 1 && probes == 3);
        puts("PASS  superseded USB power queries require a fresh notice and confirmation");
        return;
    }
    if (!strcmp(scenario, "silent")) {
        clock_us = usb_deadline - 300;
        lab_usb_owner(&instance);
        assert(!s_stats.halted && !probes && !lab_usb_available());
        clock_us = usb_deadline;
    } else {
        assert(!strcmp(scenario, "query"));
        seen = true;
        query_error = 1; // The same error on a live attempt must park.
    }
    if (!setjmp(parked)) {
        lab_usb_owner(&instance);
        assert(false);
    }
    assert(s_stats.halted && !restarts && lost == 1 && !usb_confirmations && !lab_usb_available());
    assert(!strcmp(s_stats.halt_reason.reason, seen ? "Spinel power query failed" : "No Spinel reset notification"));
    assert(lab_usb_health(true) == USB_RCP_UNHEALTHY);
}

// A simulated restart exits via longjmp. Run each case in its own process
// so no previous grace period or transport state can leak into the next.
static void sample(uint64_t ms, usb_rcp_health_t health, uint64_t due)
{
    clock_us = (int64_t)ms * 1000;
    usb_rcp_supervise(health);
    usb_rcp_stats_t stats;
    usb_rcp_get_stats(&stats);
    assert(!restarts && stats.restart_due_uptime_ms == due);
}

static void watchdog(const char *scenario)
{
    const uint64_t grace = 900000;
    const uint64_t start = UINT32_MAX - 500;
    uint64_t due;
    if (!strcmp(scenario, "unsampled")) {
        due = grace;
        sample(100, USB_RCP_HEALTH_UNKNOWN, due);
    } else if (!strcmp(scenario, "blocked")) {
        sample(start, USB_RCP_HEALTHY, 0);
        due = start + grace;
        sample(start + 600, USB_RCP_HEALTH_UNKNOWN, due);
    } else if (!strcmp(scenario, "fault")) {
        sample(start, USB_RCP_HEALTHY, 0);
        due = start + 100 + grace;
        sample(start + 100, USB_RCP_UNHEALTHY, due);
        sample(start + 700, USB_RCP_HEALTH_UNKNOWN, due);
        sample(start + grace, USB_RCP_UNHEALTHY, due);
    } else {
        assert(!strcmp(scenario, "cancel"));
        sample(start, USB_RCP_UNHEALTHY, start + grace);
        sample(start + grace - 1, USB_RCP_HEALTHY, 0);
        sample(start + grace, USB_RCP_HEALTH_UNKNOWN, start + 2 * grace - 1);
        usb_rcp_set_observe_only(true);
        sample(start + 2 * grace, USB_RCP_UNHEALTHY, 0);
        sample(start + 4 * grace, USB_RCP_HEALTH_UNKNOWN, 0);
        return;
    }
    if (!setjmp(rebooted)) {
        sample(due - 1, USB_RCP_HEALTH_UNKNOWN, due);
        sample(due, USB_RCP_HEALTH_UNKNOWN, due);
        assert(false);
    }
    assert(restarts == 1 && s_stats.restart_due_uptime_ms == due);
    assert((uint64_t)clock_us / 1000 == due);
}

int main(int argc, char **argv)
{
    if (argc == 2) {
        if (!strcmp(argv[1], "delayed") || !strcmp(argv[1], "halted"))
            initial_watch(!strcmp(argv[1], "halted"));
        else if (!strcmp(argv[1], "incompatible")) incompatible_radio();
        else if (!strcmp(argv[1], "gate")) gated_watch();
        else if (!strncmp(argv[1], "mixed-", 6)) mixed_watch(argv[1]);
        else if (!strcmp(argv[1], "radio")) radio_fault();
        else if (!strcmp(argv[1], "silent") || !strcmp(argv[1], "query") || !strcmp(argv[1], "unplug"))
            radio_negative(argv[1]);
        else watchdog(argv[1]);
        return 0;
    }
    assert(argc == 1);
    assert(usb_rcp_start() == ESP_OK && usb_rcp_wait_ready() == ESP_OK);
    lab_usb_status();
    assert(callbacks.data_cb((const uint8_t *)"old", 3, NULL));
    disconnect();
    lab_usb_status();
    failures = 2;
    usb_rcp_recover();
    lab_usb_status();
    unsigned char packet[8];
    size_t n;
    assert(usb_rcp_transport_rx(packet, sizeof packet, &n) == ESP_ERR_TIMEOUT && !n);
    usb_rcp_before_rcp_restore();
    lab_usb_status();
    assert(callbacks.data_cb((const uint8_t *)"new", 3, NULL));
    assert(usb_rcp_transport_rx(packet, sizeof packet, &n) == ESP_OK);
    assert(n == 3 && !memcmp(packet, "new", n));

    disconnect();
    failures = 5;
    if (!setjmp(parked)) {
        usb_rcp_recover();
        assert(false);
    }
    lab_usb_status();
    assert(!restarts && !driver_open);
}
