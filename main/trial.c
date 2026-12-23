#include "trial.h"
#include "spinel_metrics.h"
#include <stdint.h>
#include <stdio.h>
#include "esp_app_desc.h"
#include "esp_log.h"
#include "sdkconfig.h"

#define TAG "trial"

#if !CONFIG_BOOTLOADER_APP_ROLLBACK_CONFIRM_BY_APP
#error "Trial requires application confirmation"
#endif
#include <stdatomic.h>
#include "esp_ota_ops.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "openthread/platform/radio.h"
#include "esp_openthread.h"
#include "esp_openthread_lock.h"
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
#include "usb_rcp_transport.h"
#endif

enum { TRIAL_DEADLINE_S = 120 };
#define TRIAL_DEADLINE_US ((int64_t)TRIAL_DEADLINE_S * 1000000)

// NONE: not pending (or not begun). PENDING: deadline armed or no fallback.
// BUSY: trial_finish owns the decision, the deadline callback backs off.
enum { NONE, PENDING, BUSY, VALID, FAILED, EXPIRED };
static const char *const names[] = {"none", "pending", "busy", "valid", "failed", "expired"};
_Static_assert(sizeof(names) / sizeof(names[0]) == EXPIRED + 1, "trial state names mismatch");
static atomic_int state;
static esp_timer_handle_t timer;
static int64_t start_us;
static bool fallback;

#if defined(LAB_USB_RECOVERY) || !CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
// Do not read flash from a transport failure callback or supervisor.
static atomic_bool radio_validated;

#ifdef LAB_USB_RECOVERY
bool trial_usb_restart_allowed(void)
#else
bool trial_uart_restart_allowed(void)
#endif
{
    return atomic_load(&radio_validated);
}
#endif

#if !CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
static atomic_bool uart_failed;

void trial_uart_fault(void)
{
    atomic_store(&uart_failed, true);
}
#endif

static bool deadline_passed(int64_t now)
{
    return now < start_us || (uint64_t)now - (uint64_t)start_us >= (uint64_t)TRIAL_DEADLINE_US;
}

static void expired(void *arg)
{
    int expect = PENDING;
    if (!atomic_compare_exchange_strong(&state, &expect, EXPIRED)) return;
    // Startup may be stuck holding stdout or the log lock. The timer
    // must reach restart without a console write or another flash read.
    esp_restart();
}

// The SDK confirmation and rejection APIs modify the active metadata
// entry. A fallback can become active while the candidate is still running.
static bool selected_image(esp_ota_img_states_t expected)
{
    const esp_partition_t *run = esp_ota_get_running_partition();
    const esp_partition_t *selected = esp_ota_get_boot_partition();
    esp_ota_img_states_t current;
    return run && selected && run->address == selected->address &&
           esp_ota_get_state_partition(run, &current) == ESP_OK && current == expected;
}

// The SDK verifies the alternative image, but a CRC-valid NEW or
// PENDING_VERIFY record also passes its check. The next boot aborts every
// pending record, so only trust a distinct confirmed slot in this layout.
static bool fallback_ready(void)
{
    const esp_partition_t *run = esp_ota_get_running_partition();
    if (!run || esp_ota_get_app_partition_count() != 2) return false;
    const esp_partition_t *other = esp_ota_get_next_update_partition(run);
    esp_ota_img_states_t alternate;
    return other && other->address != run->address &&
           esp_ota_get_state_partition(other, &alternate) == ESP_OK &&
           alternate == ESP_OTA_IMG_VALID && esp_ota_check_rollback_is_possible();
}

static void rollback(const char *reason, esp_ota_img_states_t expected)
{
    if (!fallback_ready()) {
        ESP_LOGE(TAG, "%s, no fallback slot: staying up, data untouched", reason);
        return;
    }
    if (!selected_image(expected)) {
        ESP_LOGE(TAG, "%s, active slot changed: leaving metadata untouched", reason);
        return;
    }
    // There may be no live alarm at this point. Do not wait on logging
    // before the SDK can invalidate the trial and reset.
    esp_err_t err = esp_ota_mark_app_invalid_rollback_and_reboot();
    // IDF verifies the alternative again immediately before invalidation.
    if (err == ESP_ERR_OTA_ROLLBACK_FAILED) {
        ESP_LOGE(TAG, "Fallback unavailable, leaving image unconfirmed");
        return;
    }
    // Unlike PENDING_VERIFY, a surviving NEW entry will be retried on
    // reset. Repeated erase failures must not cause a restart loop.
    if (expected == ESP_OTA_IMG_NEW) {
        ESP_LOGE(TAG, "Cannot invalidate NEW image, check slots before reset");
        return;
    }
    // A failed metadata write may also have changed fallback availability.
    if (fallback_ready()) {
        esp_restart();
    } else {
        ESP_LOGE(TAG, "Mark invalid failed (%s), no fallback slot: staying up", esp_err_to_name(err));
    }
}

static const char *image_state(const esp_partition_t *run, esp_ota_img_states_t *s)
{
    if (!run || esp_ota_get_state_partition(run, s) != ESP_OK) {
        *s = ESP_OTA_IMG_UNDEFINED;
        return "untracked";
    }
    switch (*s) {
    case ESP_OTA_IMG_NEW: return "new";
    case ESP_OTA_IMG_PENDING_VERIFY: return "pending_verify";
    case ESP_OTA_IMG_VALID: return "valid";
    case ESP_OTA_IMG_INVALID: return "invalid";
    case ESP_OTA_IMG_ABORTED: return "aborted";
    default: return "undefined";
    }
}

static void arm_trial(esp_ota_img_states_t s)
{
    // The bootloader may still select NEW after failing to persist
    // PENDING_VERIFY. Without a durable pending record a reset alone
    // would select this same untested image again.
    if (s == ESP_OTA_IMG_NEW && selected_image(s)) {
        fallback = fallback_ready();
        atomic_store(&state, FAILED);
        if (fallback) rollback("Missing pending marker", s);
        else ESP_LOGE(TAG, "Missing pending marker and no fallback, staying up");
        return;
    }
#if defined(LAB_USB_RECOVERY) || !CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
    // Cover a parked owner during startup on a previously confirmed slot.
    if (s == ESP_OTA_IMG_VALID && selected_image(s)) atomic_store(&radio_validated, true);
#endif
    if (s != ESP_OTA_IMG_PENDING_VERIFY) return;
    if (!selected_image(s)) {
        atomic_store(&state, FAILED);
        ESP_LOGE(TAG, "Pending image differs from boot selection, leaving metadata untouched");
        return;
    }
    fallback = fallback_ready();
    if (!fallback) {
        // A restart could abort the only bootable image. Stay up for diagnostics.
        ESP_LOGW(TAG, "Pending image has no fallback slot, deadline not armed");
        atomic_store(&state, PENDING);
        return;
    }
    const esp_timer_create_args_t args = {.callback = expired, .name = "ota_trial"};
    esp_timer_handle_t handle = NULL;
    if (esp_timer_create(&args, &handle) != ESP_OK || !handle) {
        atomic_store(&state, FAILED);
        rollback("Deadline timer failed", ESP_OTA_IMG_PENDING_VERIFY);
        return;
    }
    timer = handle;
    start_us = esp_timer_get_time();
    atomic_store(&state, PENDING);
    // Preemption before arming must not extend the checkpoint deadline.
    if (esp_timer_start_once_at(timer, (uint64_t)start_us + TRIAL_DEADLINE_US) != ESP_OK) {
        int expect = PENDING;
        if (atomic_compare_exchange_strong(&state, &expect, FAILED))
            rollback("Deadline timer failed", ESP_OTA_IMG_PENDING_VERIFY);
    } else
        ESP_LOGW(TAG, "Trial started, confirm within %ds", TRIAL_DEADLINE_S);
}

void trial_begin(void)
{
    static atomic_flag once = ATOMIC_FLAG_INIT;
    if (atomic_flag_test_and_set(&once)) return;
    const esp_partition_t *run = esp_ota_get_running_partition();
    esp_ota_img_states_t s;
    const char *name = image_state(run, &s);
    // A blocked first status line must not prevent arming the deadline.
    arm_trial(s);
    const esp_app_desc_t *app = esp_app_get_description();
    ESP_LOGI(TAG, "slot=%.*s version=%.*s ota_state=%s",
             (int)sizeof(run->label), run ? run->label : "?",
             (int)sizeof(app->version), app ? app->version : "?", name);
}

static bool transport_ready(bool report)
{
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
    // The CDC callback can latch a fault even while the OT lock is held.
    usb_rcp_link_state_t link = usb_rcp_get_link_state();
#ifdef LAB_USB_RECOVERY
    if (!lab_usb_trial_ready()) {
        if (report) ESP_LOGE(TAG, "USB recovery interrupted the trial");
        return false;
    }
#endif
    if (!link.ready || link.fault) {
        if (report) ESP_LOGE(TAG, "Trial USB transport unavailable");
        return false;
    }
#else
    if (atomic_load(&uart_failed)) {
        if (report) ESP_LOGE(TAG, "Trial UART reset failed");
        return false;
    }
#endif
    return true;
}

static bool trial_radio_ready(void)
{
    if (!esp_openthread_lock_acquire(pdMS_TO_TICKS(2000))) {
        ESP_LOGE(TAG, "Trial radio lock timed out");
        return false;
    }
    if (atomic_load(&state) != PENDING || deadline_passed(esp_timer_get_time()) || !transport_ready(true)) {
        esp_openthread_lock_release();
        return false;
    }
    otInstance *instance = esp_openthread_get_instance();
    int8_t power;
    // RadioSpinel can restore the RCP and retry a timed-out GET inside
    // this call. Compare cached counters under the same lock so a retry
    // cannot be mistaken for a clean checkpoint.
    otError err = OT_ERROR_INVALID_STATE;
    bool interrupted = false;
    if (instance) {
        struct lab_spinel_metrics before, after;
        lab_spinel_metrics(&before);
        err = otPlatRadioGetTransmitPower(instance, &power);
        lab_spinel_metrics(&after);
        interrupted = before.timeout != after.timeout || before.reset != after.reset ||
                      before.restore != after.restore || before.parse != after.parse;
    }
    esp_openthread_lock_release();
    if (err != OT_ERROR_NONE) ESP_LOGE(TAG, "Trial radio query failed (%d)", err);
    else if (interrupted) ESP_LOGE(TAG, "Spinel fault during trial radio query");
    else ESP_LOGI(TAG, "Trial radio query passed");
    return err == OT_ERROR_NONE && !interrupted;
}

void trial_checkpoint(bool healthy)
{
    if (atomic_load(&state) != PENDING) return;
    // A stalled Spinel read can trigger SDK recovery or reset. Only add
    // that transaction to trials protected by a verified alternate slot.
    if (healthy && fallback) {
        healthy = !deadline_passed(esp_timer_get_time()) && fallback_ready() &&
                  atomic_load(&state) == PENDING && !deadline_passed(esp_timer_get_time()) &&
                  trial_radio_ready();
    }
    // Check after the GET, including a disconnect racing a valid reply.
    // With no fallback, inspect only cached link state without any I/O.
    trial_finish(healthy && transport_ready(true));
}

void trial_finish(bool healthy)
{
    if (atomic_load(&state) != PENDING) return;
    // Keep the deadline live while reading flash, and recheck time after
    // the timer stops before committing the decision.
    bool matched = healthy && selected_image(ESP_OTA_IMG_PENDING_VERIFY);
    int expect = PENDING;
    if (!atomic_compare_exchange_strong(&state, &expect, BUSY)) return;
    if (timer) esp_timer_stop(timer);
    // A fault can race the slot read or timer stop. Sample the clock last:
    // the final CDC snapshot can itself cross the deadline with no alarm left.
    if (healthy && !transport_ready(false)) healthy = false;
    if (fallback && deadline_passed(esp_timer_get_time())) {
        atomic_store(&state, EXPIRED);
        if (fallback_ready()) {
            esp_restart();
        } else {
            ESP_LOGE(TAG, "Deadline passed, no fallback slot: staying up, data untouched");
        }
        return;
    }
    if (healthy) {
        if (!matched) {
            atomic_store(&state, FAILED);
            ESP_LOGE(TAG, "Trial metadata changed, skipping confirmation");
            return;
        }
        esp_err_t err = esp_ota_mark_app_valid_cancel_rollback();
        if (err == ESP_OK) {
            if (!selected_image(ESP_OTA_IMG_VALID)) {
                atomic_store(&state, FAILED);
                ESP_LOGE(TAG, "Confirmation readback failed, check slots before reset");
                return;
            }
            atomic_store(&state, VALID);
#if defined(LAB_USB_RECOVERY) || !CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
            atomic_store(&radio_validated, true);
#endif
            ESP_LOGI(TAG, "Image confirmed valid");
            return;
        }
        // A write error leaves the on-flash state uncertain. Let the
        // bootloader re-read it rather than attempting a second write.
        atomic_store(&state, FAILED);
        if (fallback && fallback_ready()) {
            esp_restart();
        } else {
            ESP_LOGE(TAG, "Confirm failed (%s), no fallback slot: staying up", esp_err_to_name(err));
        }
        return;
    }
    atomic_store(&state, FAILED);
    rollback("Health check failed", ESP_OTA_IMG_PENDING_VERIFY);
}

void trial_status(void)
{
    const esp_partition_t *run = esp_ota_get_running_partition();
    esp_ota_img_states_t s;
    const char *name = image_state(run, &s);
    int st = atomic_load(&state);
    int64_t left = -1;
    if (st == PENDING && timer && esp_timer_is_active(timer)) {
        int64_t now = esp_timer_get_time();
        if (now < start_us) {
            left = 0;
        } else {
            uint64_t elapsed = (uint64_t)now - (uint64_t)start_us;
            left = elapsed < (uint64_t)TRIAL_DEADLINE_US ?
                   (int64_t)(((uint64_t)TRIAL_DEADLINE_US - elapsed) / 1000000) : 0;
        }
    }
    const esp_app_desc_t *app = esp_app_get_description();
    char digest[2 * sizeof(app->app_elf_sha256) + 1];
    if (app) {
        for (size_t i = 0; i < sizeof(app->app_elf_sha256); i++)
            snprintf(digest + 2 * i, 3, "%02x", (unsigned)app->app_elf_sha256[i]);
    } else {
        digest[0] = '?';
        digest[1] = '\0';
    }
    printf("ota_slot=%.*s version=%.*s ota_state=%s trial=%s fallback=%d deadline_s=%lld elf=%s\n",
           (int)sizeof(run->label), run ? run->label : "?",
           (int)sizeof(app->version), app ? app->version : "?", name, names[st],
           st == NONE ? (int)fallback_ready() : (int)fallback,
           (long long)left, digest);
}
