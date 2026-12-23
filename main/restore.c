#include <stdio.h>
#include "restore.h"
#include "boot.h"
#include "infra.h"
#include "esp_openthread.h"
#include "esp_openthread_lock.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static esp_netif_t *ethernet;
static esp_eth_handle_t driver;
static bool started, stop_failed;

void restore_bind(esp_eth_handle_t handle, esp_netif_t *netif)
{
    driver = handle;
    ethernet = netif;
}

static bool stop_driver(void)
{
    if (started && esp_eth_stop(driver) != ESP_OK) {
        stop_failed = true;
        puts("Ethernet stop failed. Reboot before retrying routing.");
    }
    started = false;
    return !stop_failed;
}

// An idle reboot must not answer neighbor probes for a cached next hop.
// Only the console or a verified opt-in boot profile starts Ethernet.
static bool ensure_driver(void)
{
    if (stop_failed) return false;
    if (!started) {
        // IDF enters START before PHY negotiation, event posting and timer
        // setup. An error in any of those steps still needs a stop.
        started = true;
        if (esp_eth_start(driver) != ESP_OK) {
            puts("Ethernet driver failed to start.");
            stop_driver();
            return false;
        }
    }
    return true;
}

static bool wait_for_link(atomic_int *mode)
{
    for (unsigned i = 0; i < 60 && !esp_netif_is_netif_up(ethernet); i++) {
        if (mode && atomic_load(mode) != STARTING) return false;
        vTaskDelay(pdMS_TO_TICKS(100));
    }
    return (!mode || atomic_load(mode) == STARTING) && esp_netif_is_netif_up(ethernet);
}

bool start_ethernet(void)
{
    return ensure_driver() && wait_for_link(NULL);
}

// Keep the console out of driver operations through the entire cleanup.
static void abandon_restore(atomic_int *mode)
{
    atomic_store(mode, STOPPING);
    atomic_store(mode, stop_driver() ? IDLE : STOP_FAILED);
}

bool cancel_restore(atomic_int *mode)
{
    int expected = atomic_load(mode);
    while (expected == WAITING || expected == STARTING) {
        int next = expected == WAITING ? STOPPING : CANCEL_PENDING;
        if (atomic_compare_exchange_strong(mode, &expected, next)) {
            if (next == STOPPING) abandon_restore(mode);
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

void restore_routing(void *arg)
{
    atomic_int *mode = arg;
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
            if (!ensure_driver()) {
                abandon_restore(mode);
                break;
            }
            if (esp_netif_is_netif_up(ethernet)) {
                link_wait_failed = false;
                worker_mode = mode;
                otError err = infra_start_with(restore_link_ready, apply_if_pending);
                worker_mode = NULL;
                // Success counts only if the profile was applied. A start
                // that skipped it must not overwrite an accepted cancellation.
                expected = APPLYING;
                if (err == OT_ERROR_NONE && atomic_compare_exchange_strong(mode, &expected, AUTO)) break;
                // Only retry a failed link wait. Sampling carrier again here
                // could mask an unrelated startup error or miss a reconnect.
                if (err != OT_ERROR_INVALID_STATE || !link_wait_failed) {
                    bool cancelled = atomic_load(mode) == CANCEL_PENDING;
                    abandon_restore(mode);
                    if (!cancelled) puts("Boot restore failed. Check lab status and dataset.");
                    break;
                }
            }
            expected = STARTING;
            if (!atomic_compare_exchange_strong(mode, &expected, WAITING)) {
                abandon_restore(mode);
                break;
            }
        }
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
    vTaskDelete(NULL);
}
