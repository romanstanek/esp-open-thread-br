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

bool start_ethernet(void)
{
    if (!ensure_driver()) return false;
    for (unsigned i = 0; i < 60 && !esp_netif_is_netif_up(ethernet); i++)
        vTaskDelay(pdMS_TO_TICKS(100));
    return esp_netif_is_netif_up(ethernet);
}

// Hold STARTING until cleanup finishes so a console retry cannot race stop.
static void abandon_restore(atomic_int *mode)
{
    atomic_store(mode, stop_driver() ? IDLE : STOP_FAILED);
}

bool cancel_restore(atomic_int *mode)
{
    int expected = WAITING;
    if (!atomic_compare_exchange_strong(mode, &expected, STARTING)) return false;
    abandon_restore(mode);
    return true;
}

void restore_routing(void *arg)
{
    atomic_int *mode = arg;
    for (;;) {
        if (atomic_load(mode) != WAITING) break;
        esp_openthread_lock_acquire(portMAX_DELAY);
        otInstance *ot = esp_openthread_get_instance();
        otDeviceRole role = otThreadGetDeviceRole(ot);
        bool valid = role != OT_DEVICE_ROLE_DISABLED && boot_matches(ot);
        esp_openthread_lock_release();
        int expected = WAITING;
        if (!valid) {
            puts("Boot restore cancelled. Verify the active dataset and Thread state.");
            cancel_restore(mode);
            break;
        }
        if (lab_role_allowed(role, true)) {
            if (!atomic_compare_exchange_strong(mode, &expected, STARTING)) break;
            if (!ensure_driver()) {
                abandon_restore(mode);
                break;
            }
            if (esp_netif_is_netif_up(ethernet)) {
                otError err = infra_start_with(start_ethernet, boot_apply);
                if (err == OT_ERROR_NONE) atomic_store(mode, AUTO);
                else abandon_restore(mode);
                if (err != OT_ERROR_NONE) puts("Boot restore failed. Check lab status and dataset.");
                break;
            }
            atomic_store(mode, WAITING);
        }
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
    vTaskDelete(NULL);
}
