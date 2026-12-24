#include <stdio.h>
#include "restore.h"
#include "boot.h"
#include "infra.h"
#include "esp_openthread.h"
#include "esp_openthread_lock.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static esp_netif_t *ethernet;
static esp_eth_handle_t driver;
static bool started, stop_failed;
static atomic_bool stop_seen;

// The one boot worker publishes an immutable record on exit. Later
// manual starts and stops cannot create or replace this evidence.
enum restore_phase { RESTORE_NOT_STARTED, RESTORE_PENDING, RESTORE_UNARMED, RESTORE_ARMED };
static atomic_int restore_phase;
static struct {
    int64_t started_ms, finished_ms;
    unsigned role_waits, link_waits, role_retries, link_retries;
} history;

void restore_status(void)
{
    int phase = atomic_load(&restore_phase);
    if (phase < RESTORE_UNARMED) {
        puts(phase == RESTORE_PENDING ? "boot_restore=pending" : "boot_restore=not_started");
        return;
    }
    printf("boot_restore=%s started_ms=%lld finished_ms=%lld role_waits=%u link_waits=%u "
           "role_retries=%u link_retries=%u\n",
           phase == RESTORE_ARMED ? "armed" : "unarmed",
           (long long)history.started_ms, (long long)history.finished_ms, history.role_waits,
           history.link_waits, history.role_retries, history.link_retries);
}

void restore_bind(esp_eth_handle_t handle, esp_netif_t *netif)
{
    driver = handle;
    ethernet = netif;
}

void restore_driver_stopped(esp_eth_handle_t handle)
{
    if (handle == driver) atomic_store(&stop_seen, true);
}

static bool stop_driver(void)
{
    if (!started) return !stop_failed;
    // esp_eth_stop only queues STOP. An immediate restart could still see
    // the old up flag and bind OpenThread to the previous lwIP index.
    // Only one stop can be outstanding. A timeout forbids further starts.
    atomic_store(&stop_seen, false);
    if (esp_eth_stop(driver) == ESP_OK) {
        for (unsigned i = 0; i < 200 && !atomic_load(&stop_seen); i++)
            vTaskDelay(pdMS_TO_TICKS(10));
        stop_failed = !atomic_load(&stop_seen);
    } else {
        stop_failed = true;
    }
    if (stop_failed) {
        puts("Ethernet stop failed. Reboot before retrying routing.");
    }
    started = false;
    return !stop_failed;
}

// An idle reboot must not answer neighbor probes for a cached next hop.
// Only the console or a verified opt-in boot profile starts Ethernet.
enum driver_result { DRIVER_READY, DRIVER_RETRY, DRIVER_FAILED };
static enum driver_result ensure_driver(void)
{
    if (stop_failed) return DRIVER_FAILED;
    if (!started) {
        // IDF enters START before PHY negotiation, event posting and timer
        // setup. An error in any of those steps still needs a stop.
        started = true;
        int err = esp_eth_start(driver);
        if (err != ESP_OK) {
            puts("Ethernet driver failed to start.");
            // PHY I/O and event posting can fail transiently. Never retry
            // invalid state/configuration or an unconfirmed teardown.
            if (stop_driver() && (err == ESP_FAIL || err == ESP_ERR_TIMEOUT || err == ESP_ERR_NO_MEM))
                return DRIVER_RETRY;
            return DRIVER_FAILED;
        }
    }
    return DRIVER_READY;
}

static bool wait_for_link(atomic_int *mode)
{
    for (unsigned i = 0; ; i++) {
        // A falling edge between the first up sample and its confirmation
        // is still inside this wait. Only a full timeout earns a link retry.
        bool up = esp_netif_is_netif_up(ethernet);
        if (mode && atomic_load(mode) != STARTING) return false;
        if (up && esp_netif_is_netif_up(ethernet)) return true;
        // Confirm even an edge at the six-second deadline, without
        // extending the wait or accepting a single transient up sample.
        if (i == 60) return false;
        vTaskDelay(pdMS_TO_TICKS(100));
    }
}

static bool start_ethernet(void)
{
    return ensure_driver() == DRIVER_READY && wait_for_link(NULL);
}

// Keep the console out of driver operations through the entire cleanup.
static void abandon_start(atomic_int *mode)
{
    atomic_store(mode, STOPPING);
    atomic_store(mode, stop_driver() ? IDLE : STOP_FAILED);
}

static bool start_manual_driver(void)
{
    return ensure_driver() == DRIVER_READY;
}

otError start_manual_routing(atomic_int *mode)
{
    int expected = IDLE;
    bool fresh = atomic_compare_exchange_strong(mode, &expected, APPLYING);
    if (!fresh && expected != MANUAL) return OT_ERROR_INVALID_STATE;
    otError err = infra_start_manual(fresh ? start_manual_driver : NULL);
    if (err != OT_ERROR_NONE) {
        if (fresh) abandon_start(mode);
        return err;
    }
    atomic_store(mode, MANUAL);
    if (!wait_for_link(NULL)) puts("Waiting for Ethernet. Retry lab publish if needed.");
    return OT_ERROR_NONE;
}

otError start_auto_routing(atomic_int *mode)
{
    // The console runs this synchronously. Unlike a boot restore, it has
    // no cancellable wait or profile to apply. Reserve the mode until the
    // driver has either been handed to AUTO or finished cleanup.
    int expected = IDLE;
    if (!atomic_compare_exchange_strong(mode, &expected, APPLYING))
        return expected == AUTO ? infra_start(start_ethernet) : OT_ERROR_INVALID_STATE;
    otError err = infra_start(start_ethernet);
    if (err == OT_ERROR_NONE) atomic_store(mode, AUTO);
    else abandon_start(mode);
    return err;
}

bool cancel_restore(atomic_int *mode)
{
    int expected = atomic_load(mode);
    while (expected == WAITING || expected == STARTING) {
        int next = expected == WAITING ? STOPPING : CANCEL_PENDING;
        if (atomic_compare_exchange_strong(mode, &expected, next)) {
            if (next == STOPPING) abandon_start(mode);
            return true;
        }
    }
    return expected == CANCEL_PENDING;
}

// Only the single restore worker invokes these synchronous callbacks.
// The console accesses the atomic mode directly, never this pointer.
static atomic_int *worker_mode;
static bool link_wait_failed;

static bool restore_link_ready(void)
{
    link_wait_failed = !wait_for_link(worker_mode);
    return !link_wait_failed;
}

static otError apply_if_pending(otInstance *ot)
{
    int expected = STARTING;
    if (!atomic_compare_exchange_strong(worker_mode, &expected, APPLYING))
        return OT_ERROR_INVALID_STATE;
    return boot_apply(ot);
}

// Share one bounded budget for transient startup resource failures. The
// profile callback claims APPLYING before any mutation, so an identical
// error from that callback (or an accepted cancellation) cannot retry.
static bool retry_startup(atomic_int *mode, unsigned *remaining)
{
    int expected = STARTING;
    if (!*remaining || !atomic_compare_exchange_strong(mode, &expected, WAITING)) return false;
    --*remaining;
    puts("Boot restore will recheck Thread and retry startup in one second.");
    vTaskDelay(pdMS_TO_TICKS(1000));
    return true;
}

void restore_routing(void *arg)
{
    atomic_int *mode = arg;
    atomic_store(&restore_phase, RESTORE_PENDING);
    history.started_ms = esp_timer_get_time() / 1000;
    bool applied = false;
    unsigned retries_left = 2;
    for (;;) {
        if (atomic_load(mode) != WAITING) break;
        if (!esp_openthread_lock_acquire(portMAX_DELAY)) {
            if (cancel_restore(mode)) puts("Boot restore cancelled. OpenThread lock unavailable.");
            break;
        }
        otInstance *ot = esp_openthread_get_instance();
        otDeviceRole role = ot ? otThreadGetDeviceRole(ot) : OT_DEVICE_ROLE_DISABLED;
        bool valid = role != OT_DEVICE_ROLE_DISABLED && boot_matches(ot);
        esp_openthread_lock_release();
        int expected = WAITING;
        if (!valid) {
            // A console cancellation may already have released the session.
            if (cancel_restore(mode))
                puts("Boot restore cancelled. Verify the active dataset and Thread state.");
            break;
        }
        if (lab_role_allowed(role, true)) {
            if (!atomic_compare_exchange_strong(mode, &expected, STARTING)) break;
            enum driver_result result = ensure_driver();
            if (result != DRIVER_READY) {
                if (result == DRIVER_RETRY && retry_startup(mode, &retries_left)) continue;
                abandon_start(mode);
                break;
            }
            bool wait_for_role = false;
            link_wait_failed = false;
            if (esp_netif_is_netif_up(ethernet)) {
                worker_mode = mode;
                otError err = infra_start_with(restore_link_ready, apply_if_pending, &wait_for_role);
                worker_mode = NULL;
                // Success counts only if the profile was applied. A start
                // that skipped it must not overwrite an accepted cancellation.
                expected = APPLYING;
                if (err == OT_ERROR_NONE && atomic_compare_exchange_strong(mode, &expected, AUTO)) {
                    applied = true;
                    break;
                }
                // Worker allocation and the lwIP prepare callback can run
                // out of buffers before application. Keep the live driver.
                if (err == OT_ERROR_NO_BUFS && retry_startup(mode, &retries_left)) continue;
                // Link and role waits do not consume the startup budget.
                if (err != OT_ERROR_INVALID_STATE || !(link_wait_failed || wait_for_role)) {
                    bool cancelled = atomic_load(mode) == CANCEL_PENDING;
                    abandon_start(mode);
                    if (!cancelled) puts("Boot restore failed. Check lab status and dataset.");
                    break;
                }
            } else {
                history.link_waits++;
            }
            expected = STARTING;
            if (!atomic_compare_exchange_strong(mode, &expected, WAITING)) {
                abandon_start(mode);
                break;
            }
            if (wait_for_role) history.role_retries++;
            if (link_wait_failed) history.link_retries++;
        } else history.role_waits++;
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
    history.finished_ms = esp_timer_get_time() / 1000;
    atomic_store(&restore_phase, applied ? RESTORE_ARMED : RESTORE_UNARMED);
    vTaskDelete(NULL);
}
