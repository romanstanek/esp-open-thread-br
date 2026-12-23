// Drive the real startup task without an RTOS, radio or Ethernet driver.
#include <assert.h>
#include "../main/restore.c"

static atomic_int state;
static bool locked, carrier, active, fail_start, fail_stop, fail_apply, matching;
static bool cancel_at_unlock, cancel_at_delay, change_dataset;
static bool cancel_at_start, cancel_before_apply, lose_link, cancel_at_poll, skip_restore;
static bool fail_after_link, reconnect_after_timeout;
static unsigned applies, acquisitions, fail_lock_at;
static bool missing_instance;
static int starts, stops, attempts, delays, polls, deleted;
static otDeviceRole role;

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
    return fail_apply ? OT_ERROR_FAILED : OT_ERROR_NONE;
}
otError infra_start_with(bool (*start)(void), otError (*restore)(otInstance *))
{
    assert(!locked && active);
    if (skip_restore) {
        // Routing that is already enabled reports success without a profile.
        assert(cancel_restore(&state) && state == CANCEL_PENDING);
        return OT_ERROR_NONE;
    }
    if (lose_link) carrier = false;
    if (!start()) {
        if (reconnect_after_timeout) carrier = true;
        return OT_ERROR_INVALID_STATE;
    }
    if (fail_after_link) {
        carrier = false;
        return OT_ERROR_INVALID_STATE;
    }
    if (cancel_before_apply) assert(cancel_restore(&state) && state == CANCEL_PENDING);
    attempts++;
    return restore(NULL);
}
int esp_eth_start(esp_eth_handle_t handle)
{
    assert(!locked && !active && handle == driver);
    active = true; // The pinned driver enters START before negotiation.
    starts++;
    if (cancel_at_start) {
        assert(cancel_restore(&state) && state == CANCEL_PENDING);
        assert(cancel_restore(&state) && active);
    }
    return fail_start ? -1 : ESP_OK;
}
int esp_eth_stop(esp_eth_handle_t handle)
{
    assert(!locked && active && handle == driver);
    if (fail_start) {
        // The driver can fail after partial startup and unwind in ensure_driver.
        assert(state == STARTING && cancel_restore(&state) && state == CANCEL_PENDING);
    } else {
        assert(state == STOPPING && !cancel_restore(&state));
    }
    stops++;
    if (fail_stop) return -1;
    active = false;
    return ESP_OK;
}
bool esp_netif_is_netif_up(esp_netif_t *netif)
{
    assert(active && netif == ethernet);
    return carrier;
}
void vTaskDelay(unsigned ticks)
{
    if (ticks == 100) {
        assert(lose_link && !locked && !delays && state == STARTING);
        assert(++polls <= 60);
        if (cancel_at_poll) assert(cancel_restore(&state));
        return;
    }
    assert(ticks == 1000 && state == WAITING && !locked);
    assert(++delays <= 3);
    lose_link = false;
    if (cancel_at_delay) assert(cancel_restore(&state));
    else if (change_dataset) matching = false;
    else if (role == OT_DEVICE_ROLE_CHILD) role = OT_DEVICE_ROLE_ROUTER;
    else carrier = true;
}
void vTaskDelete(TaskHandle_t task) { assert(!task && !locked); deleted++; }

static void run(enum mode expected)
{
    state = WAITING;
    delays = polls = deleted = 0;
    restore_routing(&state);
    assert(deleted == 1 && state == (int)expected && !cancel_restore(&state));
}

int main(void)
{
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
    fail_start = true;
    run(IDLE);
    assert(!delays && starts == 3 && stops == 3 && !active);
    fail_start = false;
    fail_apply = true;
    role = OT_DEVICE_ROLE_CHILD;
    run(IDLE);
    assert(delays == 2 && starts == 4 && attempts == 1 && stops == 4 && !active);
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
    fail_stop = fail_start = true;
    run(STOP_FAILED);
    assert(starts == 15 && stops == 13 && !start_ethernet());
    puts("PASS  restore ownership, cancellation, delayed link, partial start and failed cleanup");
}
