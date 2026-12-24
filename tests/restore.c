// Drive the real startup task without an RTOS, radio or Ethernet driver.
#include <assert.h>
#define ESP_ERR_INVALID_STATE 0x103
#include "../main/restore.c"

static atomic_int state;
static bool locked, carrier, active, fail_stop, fail_apply, matching;
static int fail_start;
static bool cancel_at_cleanup, recover_on_delay, demote_on_delay;
static bool cancel_at_unlock, cancel_at_delay, change_dataset;
static bool cancel_at_start, cancel_before_apply, lose_link, cancel_at_poll, skip_restore;
static bool fail_after_link, reconnect_after_timeout;
static unsigned drop_on_confirmation, recover_at_poll;
static unsigned no_buffers;
static bool cancel_during_prepare, fail_apply_buffers;
static enum { ROLE_STABLE, DROP_BEFORE_LINK, DROP_AFTER_LINK } drop_role;
static bool cancel_on_drop;
static unsigned link_checks;
static unsigned applies, acquisitions, fail_lock_at;
static bool missing_instance;
static int starts, stops, attempts, delays, polls, deleted;
static int stop_after, stop_waits;
static bool glue_pending;
static otDeviceRole role;
static int64_t elapsed_ms;
int64_t esp_timer_get_time(void) { return elapsed_ms * 1000; }

bool esp_openthread_lock_acquire(unsigned timeout)
{
    assert(!locked);
    if (++acquisitions == fail_lock_at) return false;
    return locked = true;
}
void esp_openthread_lock_release(void)
{
    assert(locked);
    locked = false;
    if (cancel_at_unlock) assert(cancel_restore(&state));
}
otInstance *esp_openthread_get_instance(void) { assert(locked); return missing_instance ? NULL : (otInstance *)&starts; }
otDeviceRole otThreadGetDeviceRole(otInstance *ot) { assert(locked && ot); return role; }
bool boot_matches(otInstance *ot) { assert(locked); return matching; }
otError boot_apply(otInstance *ot)
{
    assert(state == APPLYING && !cancel_restore(&state));
    applies++;
    if (fail_apply_buffers) return OT_ERROR_NO_BUFS;
    return fail_apply ? OT_ERROR_FAILED : OT_ERROR_NONE;
}
static otError role_lost(bool *wait_for_role)
{
    assert(state == STARTING && active && carrier);
    role = drop_role == DROP_BEFORE_LINK ? OT_DEVICE_ROLE_CHILD : OT_DEVICE_ROLE_DETACHED;
    drop_role = ROLE_STABLE;
    *wait_for_role = true;
    if (cancel_on_drop) assert(cancel_restore(&state) && state == CANCEL_PENDING);
    return OT_ERROR_INVALID_STATE;
}
otError infra_start_manual(bool (*start)(void))
{
    assert(!locked && state == (start ? APPLYING : MANUAL));
    return !start || start() ? OT_ERROR_NONE : OT_ERROR_FAILED;
}
otError infra_start_with(bool (*start)(void), otError (*restore)(otInstance *), bool *wait_for_role)
{
    if (!restore) {
        assert(!locked && !wait_for_role && (state == APPLYING || state == AUTO));
        assert(!cancel_restore(&state));
        if (role != OT_DEVICE_ROLE_ROUTER || !start()) return OT_ERROR_INVALID_STATE;
        return no_buffers ? OT_ERROR_NO_BUFS : OT_ERROR_NONE;
    }
    assert(!locked && active && wait_for_role);
    *wait_for_role = false;
    if (skip_restore) {
        // Routing that is already enabled reports success without a profile.
        assert(cancel_restore(&state) && state == CANCEL_PENDING);
        return OT_ERROR_NONE;
    }
    if (drop_role == DROP_BEFORE_LINK) return role_lost(wait_for_role);
    link_checks++;
    if (lose_link) carrier = false;
    if (!start()) {
        if (reconnect_after_timeout) carrier = true;
        return OT_ERROR_INVALID_STATE;
    }
    if (drop_role == DROP_AFTER_LINK) return role_lost(wait_for_role);
    if (fail_after_link) {
        carrier = false;
        return OT_ERROR_INVALID_STATE;
    }
    if (no_buffers) {
        no_buffers--;
        if (cancel_during_prepare) assert(cancel_restore(&state) && state == CANCEL_PENDING);
        return OT_ERROR_NO_BUFS; // worker allocation or lwIP prepare callback
    }
    if (cancel_before_apply) assert(cancel_restore(&state) && state == CANCEL_PENDING);
    attempts++;
    return restore(NULL);
}
int esp_eth_start(esp_eth_handle_t handle)
{
    assert(!locked && !active && !glue_pending && handle == driver);
    active = true; // The pinned driver enters START before negotiation.
    starts++;
    if (cancel_at_start) {
        assert(cancel_restore(&state) && state == CANCEL_PENDING);
        assert(cancel_restore(&state) && active);
    }
    return fail_start;
}
int esp_eth_stop(esp_eth_handle_t handle)
{
    assert(!locked && active && handle == driver);
    if (fail_start) {
        // The driver can fail after partial startup and unwind in ensure_driver.
        assert(state == (restore_phase == RESTORE_PENDING ? STARTING : APPLYING));
        if (cancel_at_cleanup) assert(cancel_restore(&state) && state == CANCEL_PENDING);
    } else {
        assert(state == STOPPING && !cancel_restore(&state));
    }
    stops++;
    if (fail_stop) return -1;
    active = false;
    // The driver's STOP return only indicates that the event was posted.
    // The event loop may also run before esp_eth_stop returns.
    glue_pending = stop_after != 0;
    if (!glue_pending) restore_driver_stopped(handle);
    return ESP_OK;
}
bool esp_netif_is_netif_up(esp_netif_t *netif)
{
    assert(active && netif == ethernet);
    if (drop_on_confirmation && !--drop_on_confirmation) {
        lose_link = true;
        carrier = false;
    }
    return carrier;
}
void vTaskDelay(unsigned ticks)
{
    assert(restore_phase == RESTORE_PENDING || state == APPLYING || state == STOPPING || state == MANUAL);
    elapsed_ms += ticks;
    if (ticks == 10) {
        assert(glue_pending && !active && !locked && !deleted);
        if (fail_start) assert(state == (restore_phase == RESTORE_PENDING ? STARTING : APPLYING));
        else assert(state == STOPPING);
        assert(++stop_waits <= 200);
        if (stop_waits == 1) restore_driver_stopped(&stops); // unrelated driver
        if (stop_waits == stop_after) {
            glue_pending = false;
            restore_driver_stopped(driver);
        }
        return;
    }
    if (ticks == 100) {
        assert(!locked && !delays);
        if (restore_phase == RESTORE_PENDING) assert(lose_link && state == STARTING);
        else assert(state == APPLYING || state == MANUAL);
        assert(++polls <= 60);
        if (recover_at_poll == (unsigned)polls) carrier = true;
        if (cancel_at_poll) assert(cancel_restore(&state));
        return;
    }
    assert(ticks == 1000 && state == WAITING && !locked);
    assert(++delays <= 3);
    lose_link = false;
    if (cancel_at_delay) assert(cancel_restore(&state));
    else if (change_dataset) matching = false;
    else if (recover_on_delay && fail_start) {
        assert(!active && !started && !glue_pending);
        fail_start = ESP_OK;
        if (demote_on_delay) role = OT_DEVICE_ROLE_CHILD;
    }
    else if (role == OT_DEVICE_ROLE_CHILD) role = OT_DEVICE_ROLE_ROUTER;
    else if (role == OT_DEVICE_ROLE_DETACHED) role = OT_DEVICE_ROLE_CHILD;
    else carrier = true;
}
void vTaskDelete(TaskHandle_t task) { assert(!task && !locked); deleted++; }

static void run(enum mode expected)
{
    // Each run represents a separate cold boot.
    memset(&history, 0, sizeof(history));
    elapsed_ms = 234;
    state = WAITING;
    delays = polls = deleted = link_checks = stop_waits = 0;
    restore_routing(&state);
    assert(deleted == 1 && state == (int)expected && !cancel_restore(&state));
    assert(restore_phase == (expected == AUTO ? RESTORE_ARMED : RESTORE_UNARMED));
    assert(history.started_ms == 234 && history.finished_ms == 234 + delays * 1000 + polls * 100 + stop_waits * 10);
}

static void test_link_confirmation(void)
{
    int before = starts, stopped = stops;
    unsigned applied = applies;
    // The driver is up at the worker and first activation samples, then
    // loses carrier just as the activation callback confirms readiness.
    carrier = reconnect_after_timeout = true;
    drop_on_confirmation = 3;
    run(AUTO);
    assert(!drop_on_confirmation && active && starts == before + 1 && stops == stopped);
    assert(applies == applied + 1 && link_checks == 2 && history.link_retries == 1);
    assert(polls == 60 && delays == 1 && history.finished_ms - history.started_ms == 7000);
    started = active = reconnect_after_timeout = false;
    // A short bounce can instead recover inside the original wait.
    drop_on_confirmation = 3;
    recover_at_poll = 2;
    run(AUTO);
    assert(active && starts == before + 2 && stops == stopped && applies == applied + 2);
    assert(polls == 2 && !delays && link_checks == 1 && !history.link_retries);
    started = active = lose_link = false;
    // A cable returning on the final poll must still be confirmed.
    // One worker read, 60 down reads, then up followed by down.
    recover_at_poll = 60;
    lose_link = reconnect_after_timeout = true;
    drop_on_confirmation = 63;
    run(AUTO);
    assert(!drop_on_confirmation && polls == 60 && delays == 1 && history.link_retries == 1);
    assert(link_checks == 2 && applies == applied + 3 && starts == before + 3 && stops == stopped);
    // A stable edge at the same instant needs no extra sleep or retry.
    started = active = reconnect_after_timeout = false;
    lose_link = true;
    run(AUTO);
    assert(polls == 60 && !delays && !history.link_retries && link_checks == 1);
    assert(applies == applied + 4 && starts == before + 4 && stops == stopped);
    started = active = lose_link = false;
    recover_at_poll = 0;
    puts("PASS  carrier loss on link confirmation consumes the bounded wait before retry");
}

static void test_driver_retries(void)
{
    int before = starts, stopped = stops;
    unsigned applied = applies;
    carrier = true;
    fail_start = ESP_ERR_TIMEOUT;
    stop_after = 3;
    recover_on_delay = demote_on_delay = true;
    run(AUTO);
    assert(active && starts == before + 2 && stops == stopped + 1 && stop_waits == 3);
    assert(delays == 2 && history.role_waits == 1 && applies == applied + 1);
    started = active = recover_on_delay = demote_on_delay = false;
    stop_after = 0;

    fail_start = ESP_FAIL;
    run(IDLE);
    assert(delays == 2 && starts == before + 5 && stops == stopped + 4 && !active);
    fail_start = ESP_ERR_NO_MEM;
    cancel_at_delay = true;
    run(IDLE);
    assert(delays == 1 && starts == before + 6 && stops == stopped + 5 && !active);
    cancel_at_delay = false;
    change_dataset = true;
    run(IDLE);
    assert(delays == 1 && starts == before + 7 && stops == stopped + 6 && !active);
    change_dataset = false;
    matching = true;
    fail_start = ESP_ERR_INVALID_STATE;
    run(IDLE);
    assert(!delays && starts == before + 8 && stops == stopped + 7 && !active);
    assert(applies == applied + 1);
    fail_start = ESP_ERR_TIMEOUT;
    stop_after = 201;
    run(STOP_FAILED);
    assert(!delays && stop_waits == 200 && glue_pending && !start_ethernet());
    assert(starts == before + 9 && stops == stopped + 8);
    glue_pending = false;
    restore_driver_stopped(driver);
    assert(!start_ethernet());
    stop_after = 0;
    stop_failed = false; // next case is a fresh boot
    fail_start = ESP_OK;
    puts("PASS  Ethernet startup retries require clean stop, matching profile and eligible role");
}

static void test_prepare_retries(void)
{
    int before = starts, stopped = stops;
    unsigned applied = applies;
    carrier = true;
    no_buffers = 2;
    run(AUTO);
    assert(active && starts == before + 1 && stops == stopped && !no_buffers);
    assert(delays == 2 && link_checks == 3 && applies == applied + 1);
    assert(!history.link_retries && !history.role_retries);
    started = active = false; // fresh boot

    no_buffers = 3;
    run(IDLE);
    assert(!active && delays == 2 && link_checks == 3 && !no_buffers);
    assert(starts == before + 2 && stops == stopped + 1);

    // A prior Ethernet retry and a prepare retry share the startup budget.
    fail_start = ESP_ERR_TIMEOUT;
    recover_on_delay = true;
    no_buffers = 2;
    run(IDLE);
    assert(!active && delays == 2 && link_checks == 2 && !no_buffers);
    assert(starts == before + 4 && stops == stopped + 3);
    recover_on_delay = false;

    no_buffers = 1;
    change_dataset = true;
    run(IDLE);
    assert(!active && delays == 1 && link_checks == 1 && !matching);
    change_dataset = false;
    matching = true;

    no_buffers = 1;
    cancel_at_delay = true;
    run(IDLE);
    assert(!active && delays == 1 && link_checks == 1);
    cancel_at_delay = false;

    no_buffers = 1;
    cancel_during_prepare = true;
    run(IDLE);
    assert(!active && !delays && link_checks == 1);
    cancel_during_prepare = false;
    assert(starts == before + 7 && stops == stopped + 6 && applies == applied + 1);

    // Identical error after the callback claims APPLYING may follow a
    // partial mutation. Never retry the profile itself.
    fail_apply_buffers = true;
    run(IDLE);
    assert(!active && !delays && link_checks == 1 && applies == applied + 2);
    assert(starts == before + 8 && stops == stopped + 7);
    fail_apply_buffers = false;
    puts("PASS  boot preparation retries are bounded and never replay profile application");
}

static void test_delayed_stop(void)
{
    int before = starts, stopped = stops;
    carrier = true;
    cancel_before_apply = true;
    stop_after = 4;
    run(IDLE);
    assert(!glue_pending && stop_waits == stop_after && !started);
    cancel_before_apply = false;
    fail_start = ESP_ERR_INVALID_STATE;
    stop_after = 200; // final permitted callback during partial-start cleanup
    run(IDLE);
    assert(!glue_pending && stop_waits == stop_after && !started);
    fail_start = ESP_OK;
    puts("PASS  restore waits for the matching Ethernet stop event before releasing the driver");

    // Neither the preceding stop nor the wrong driver's callback during
    // this wait can complete cleanup. A late event cannot lift the fence.
    cancel_before_apply = true;
    stop_after = 201;
    run(STOP_FAILED);
    assert(glue_pending && stop_waits == 200 && !start_ethernet());
    glue_pending = false;
    restore_driver_stopped(driver);
    assert(state == STOP_FAILED && !start_ethernet() && !cancel_restore(&state));
    assert(starts == before + 3 && stops == stopped + 3);
    puts("PASS  missing Ethernet stop event fences restart even after a late completion");
    cancel_before_apply = false;
    stop_after = 0;
    stop_failed = false; // next case is a fresh boot
}

static void test_role_churn(void)
{
    int before = starts, stopped = stops, tried = attempts;
    unsigned applied = applies;
    carrier = true;
    drop_role = DROP_BEFORE_LINK;
    run(AUTO);
    assert(active && delays == 1 && link_checks == 1 && starts == before + 1 && stops == stopped);
    assert(history.role_retries == 1 && !history.role_waits && !history.link_retries);
    assert(attempts == tried + 1 && applies == applied + 1);
    started = active = false;
    drop_role = DROP_AFTER_LINK;
    run(AUTO);
    // Detached -> child -> router, keeping the same driver through both waits.
    assert(active && delays == 2 && link_checks == 2 && starts == before + 2 && stops == stopped);
    assert(history.role_retries == 1 && history.role_waits == 1 && !history.link_waits);
    restore_status();
    assert(attempts == tried + 2 && applies == applied + 2);
    started = active = false;
    puts("PASS  transient role loss before and after link readiness reuses Ethernet and applies once");

    drop_role = DROP_AFTER_LINK;
    change_dataset = true;
    run(IDLE);
    assert(!active && delays == 1 && link_checks == 1 && starts == before + 3 && stops == stopped + 1);
    change_dataset = false;
    matching = true;
    role = OT_DEVICE_ROLE_ROUTER;
    drop_role = DROP_BEFORE_LINK;
    cancel_at_delay = true;
    run(IDLE);
    assert(!active && delays == 1 && !link_checks && starts == before + 4 && stops == stopped + 2);
    cancel_at_delay = false;
    role = OT_DEVICE_ROLE_ROUTER;
    drop_role = DROP_AFTER_LINK;
    cancel_on_drop = true;
    run(IDLE);
    assert(!active && !delays && link_checks == 1 && starts == before + 5 && stops == stopped + 3);
    assert(!history.role_retries && !history.link_retries);
    state = AUTO; // A later manual start cannot change the boot record.
    assert(restore_phase == RESTORE_UNARMED);
    restore_status();
    assert(attempts == tried + 2 && applies == applied + 2);
    cancel_on_drop = false;
    role = OT_DEVICE_ROLE_ROUTER;
    puts("PASS  dataset mismatch and cancellation during or after role loss prevent reactivation");
}

static void test_console_auto(void)
{
    int before = starts, stopped = stops;
    int64_t finished = history.finished_ms;
    delays = polls = deleted = stop_waits = 0;
    role = OT_DEVICE_ROLE_CHILD;
    state = IDLE;
    assert(start_auto_routing(&state) == OT_ERROR_INVALID_STATE);
    assert(state == IDLE && starts == before && stops == stopped);
    role = OT_DEVICE_ROLE_ROUTER;
    state = WAITING;
    assert(start_auto_routing(&state) == OT_ERROR_INVALID_STATE && state == WAITING);

    // A missing cable on first use used to leave the driver running in IDLE.
    state = IDLE;
    carrier = false;
    stop_after = 4;
    assert(start_auto_routing(&state) == OT_ERROR_INVALID_STATE);
    assert(state == IDLE && polls == 60 && stop_waits == 4 && !glue_pending && !active && !started);
    carrier = true;
    no_buffers = 1;
    stop_after = 0;
    assert(start_auto_routing(&state) == OT_ERROR_NO_BUFS);
    assert(state == IDLE && !active && !started && starts == before + 2 && stops == stopped + 2);
    no_buffers = 0;
    assert(start_auto_routing(&state) == OT_ERROR_NONE && state == AUTO && active);
    no_buffers = 1;
    assert(start_auto_routing(&state) == OT_ERROR_NO_BUFS && state == AUTO && active);
    assert(starts == before + 3 && stops == stopped + 2);
    no_buffers = 0;

    // A separate manual publication intentionally waits for a late cable.
    state = IDLE;
    active = started = carrier = false;
    polls = 0;
    assert(start_manual_routing(&state) == OT_ERROR_NONE && state == MANUAL);
    assert(polls == 60 && active && started);
    assert(start_auto_routing(&state) == OT_ERROR_INVALID_STATE && state == MANUAL && active);
    carrier = true;
    assert(start_manual_routing(&state) == OT_ERROR_NONE && state == MANUAL);
    assert(starts == before + 4 && stops == stopped + 2);

    // A partial driver start gets one cleanup, no boot retries. Missing
    // STOP on a later attempt blocks another start even after a late event.
    state = IDLE;
    active = started = false;
    fail_start = ESP_ERR_TIMEOUT;
    assert(start_auto_routing(&state) == OT_ERROR_INVALID_STATE && state == IDLE && !active);
    fail_start = ESP_OK;
    no_buffers = 1;
    stop_waits = 0;
    stop_after = 201;
    assert(start_auto_routing(&state) == OT_ERROR_NO_BUFS);
    assert(state == STOP_FAILED && stop_waits == 200 && glue_pending && !active);
    glue_pending = false;
    restore_driver_stopped(driver);
    assert(start_auto_routing(&state) == OT_ERROR_INVALID_STATE && state == STOP_FAILED);
    assert(starts == before + 6 && stops == stopped + 4 && !delays);
    assert(history.finished_ms == finished && restore_phase == RESTORE_UNARMED);
    no_buffers = stop_after = 0;
    stop_failed = false;
    state = IDLE;
    fail_start = ESP_FAIL;
    stop_after = 2;
    stop_waits = 0;
    assert(start_manual_routing(&state) == OT_ERROR_FAILED && state == IDLE);
    assert(!active && !started && !glue_pending && stop_waits == 2);
    fail_stop = true;
    assert(start_manual_routing(&state) == OT_ERROR_FAILED && state == STOP_FAILED);
    assert(start_manual_routing(&state) == OT_ERROR_INVALID_STATE && state == STOP_FAILED);
    assert(starts == before + 8 && stops == stopped + 6 && !delays);
    fail_start = ESP_OK;
    stop_after = 0;
    fail_stop = active = stop_failed = false; // next case is a fresh boot
    puts("PASS  manual publish distinguishes late cable, failed driver and unconfirmed stop");
    puts("PASS  failed console auto start releases idle Ethernet without disturbing manual or automatic routing");
}

int main(void)
{
    assert(restore_phase == RESTORE_NOT_STARTED);
    restore_status();
    restore_bind(&starts, (esp_netif_t *)&stops);
    matching = true;
    role = OT_DEVICE_ROLE_ROUTER;
    fail_lock_at = 1;
    run(IDLE);
    missing_instance = true;
    run(IDLE);
    missing_instance = false;
    assert(!starts && !stops && !attempts);
    cancel_at_unlock = true;
    run(IDLE);
    assert(!starts && !stops);
    cancel_at_unlock = false;
    cancel_at_delay = true;
    run(IDLE);
    assert(starts == 1 && stops == 1 && !active);
    cancel_at_delay = false;
    change_dataset = true;
    run(IDLE);
    assert(starts == 2 && stops == 2 && !attempts);
    change_dataset = false;
    matching = true;
    fail_start = ESP_FAIL;
    cancel_at_cleanup = true;
    run(IDLE);
    assert(!delays && starts == 3 && stops == 3 && !active);
    fail_start = ESP_OK;
    cancel_at_cleanup = false;
    fail_apply = true;
    role = OT_DEVICE_ROLE_CHILD;
    run(IDLE);
    assert(delays == 2 && starts == 4 && attempts == 1 && stops == 4 && !active);
    assert(history.role_waits == 1 && history.link_waits == 1);
    fail_apply = false;
    run(AUTO);
    assert(!delays && starts == 5 && attempts == 2 && stops == 4 && active);
    // Simulate another boot with a clean driver, then a failed cleanup.
    started = active = false;
    cancel_at_start = true;
    carrier = false;
    run(IDLE);
    assert(!active && !delays && starts == 6 && stops == 5 && applies == 2);
    carrier = true;
    run(IDLE);
    assert(!active && starts == 7 && stops == 6 && applies == 2);
    cancel_at_start = false;
    cancel_before_apply = true;
    run(IDLE);
    assert(!active && starts == 8 && stops == 7 && applies == 2);
    cancel_before_apply = false;
    lose_link = cancel_at_poll = true;
    run(IDLE);
    assert(!active && !delays && polls == 1 && starts == 9 && stops == 8 && applies == 2);
    lose_link = cancel_at_poll = false;
    puts("PASS  restore cancellation during driver start and before profile application");
    // An acknowledged cancellation wins over a start that applied no profile.
    carrier = skip_restore = true;
    run(IDLE);
    assert(!active && starts == 10 && stops == 9 && attempts == 3 && applies == 2);
    skip_restore = false;
    puts("PASS  acknowledged cancellation survives a start that skips the profile");
    // Carrier lost during activation is a missing cable, not a failed profile.
    lose_link = reconnect_after_timeout = true;
    run(AUTO);
    assert(active && polls == 60 && delays == 1 && starts == 11 && stops == 9 && applies == 3);
    assert(history.link_retries == 1 && !history.role_retries);
    puts("PASS  link loss during activation keeps the restore pending");
    started = active = false;
    reconnect_after_timeout = false;
    fail_after_link = true;
    run(IDLE);
    assert(!active && !delays && starts == 12 && stops == 10 && applies == 3);
    fail_after_link = false;
    puts("PASS  carrier loss cannot mask a separate activation failure");
    carrier = lose_link = change_dataset = true;
    run(IDLE);
    assert(!active && polls == 60 && delays == 1 && starts == 13 && stops == 11 && applies == 3);
    change_dataset = false;
    matching = true;
    puts("PASS  restore rechecks dataset after link timeout before retrying");
    carrier = false;
    fail_lock_at = acquisitions + 2;
    run(IDLE);
    assert(!active && delays == 1 && starts == 14 && stops == 12 && applies == 3);
    puts("PASS  restore handles missing Thread and lock failure before and after driver start");
    test_role_churn();
    test_link_confirmation();
    test_driver_retries();
    test_prepare_retries();
    test_delayed_stop();
    test_console_auto();
    int before = starts, stopped = stops;
    fail_stop = true;
    fail_start = ESP_FAIL;
    run(STOP_FAILED);
    assert(starts == before + 1 && stops == stopped + 1 && !start_ethernet());
    puts("PASS  restore ownership, cancellation, delayed link, partial start and failed cleanup");
}
