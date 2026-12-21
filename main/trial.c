#include "trial.h"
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

enum { TRIAL_DEADLINE_S = 120 };

// NONE: not pending (or not begun). PENDING: deadline armed or no fallback.
// BUSY: trial_finish owns the decision, the deadline callback backs off.
enum { NONE, PENDING, BUSY, VALID, FAILED, EXPIRED };
static const char *const names[] = {"none", "pending", "busy", "valid", "failed", "expired"};
static atomic_int state;
static esp_timer_handle_t timer;
static int64_t deadline_us;
static bool fallback;

static void expired(void *arg)
{
    int expect = PENDING;
    if (!atomic_compare_exchange_strong(&state, &expect, EXPIRED)) return;
    ESP_LOGE(TAG, "Unconfirmed after %ds, restarting so the bootloader aborts this image",
             TRIAL_DEADLINE_S);
    esp_restart();
}

static const char *image_state(esp_ota_img_states_t *s)
{
    if (esp_ota_get_state_partition(esp_ota_get_running_partition(), s) != ESP_OK) {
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

void trial_begin(void)
{
    static atomic_flag once = ATOMIC_FLAG_INIT;
    if (atomic_flag_test_and_set(&once)) return;
    const esp_partition_t *run = esp_ota_get_running_partition();
    esp_ota_img_states_t s;
    const char *name = image_state(&s);
    ESP_LOGI(TAG, "slot=%s version=%s ota_state=%s", run ? run->label : "?",
             esp_app_get_description()->version, name);
    if (s != ESP_OTA_IMG_PENDING_VERIFY) return;
    fallback = esp_ota_check_rollback_is_possible();
    if (!fallback) {
        // A restart could only reboot into this same image. Stay up for diagnostics.
        ESP_LOGW(TAG, "Pending image has no fallback slot, deadline not armed");
        atomic_store(&state, PENDING);
        return;
    }
    const esp_timer_create_args_t args = {.callback = expired, .name = "ota_trial"};
    deadline_us = esp_timer_get_time() + (int64_t)TRIAL_DEADLINE_S * 1000000;
    atomic_store(&state, PENDING);
    if (esp_timer_create(&args, &timer) != ESP_OK ||
        esp_timer_start_once(timer, (uint64_t)TRIAL_DEADLINE_S * 1000000) != ESP_OK) {
        ESP_LOGE(TAG, "Cannot enforce the trial deadline");
        trial_finish(false);
    } else
        ESP_LOGW(TAG, "Trial started, confirm within %ds", TRIAL_DEADLINE_S);
}

void trial_finish(bool healthy)
{
    int expect = PENDING;
    if (!atomic_compare_exchange_strong(&state, &expect, BUSY)) return;
    if (timer) esp_timer_stop(timer);
    // The timer task may be delayed even after the deadline has passed.
    if (fallback && esp_timer_get_time() >= deadline_us) {
        atomic_store(&state, EXPIRED);
        esp_restart();
        return;
    }
    if (healthy) {
        esp_err_t err = esp_ota_mark_app_valid_cancel_rollback();
        if (err == ESP_OK) {
            atomic_store(&state, VALID);
            ESP_LOGI(TAG, "Image confirmed valid");
            return;
        }
        // A write error leaves the on-flash state uncertain. Let the
        // bootloader re-read it rather than attempting a second write.
        atomic_store(&state, FAILED);
        ESP_LOGE(TAG, "Confirm failed (%s)", esp_err_to_name(err));
        if (fallback) esp_restart();
        return;
    }
    atomic_store(&state, FAILED);
    if (!esp_ota_check_rollback_is_possible()) {
        ESP_LOGE(TAG, "Health check failed, no fallback slot: staying up, data untouched");
        return;
    }
    ESP_LOGE(TAG, "Health check failed, rolling back");
    esp_err_t err = esp_ota_mark_app_invalid_rollback_and_reboot();
    // IDF verifies the alternative again immediately before invalidation.
    if (err == ESP_ERR_OTA_ROLLBACK_FAILED) {
        ESP_LOGE(TAG, "Fallback unavailable, leaving image unconfirmed");
        return;
    }
    ESP_LOGE(TAG, "Mark invalid failed (%s), restarting", esp_err_to_name(err));
    esp_restart();
}

void trial_status(void)
{
    const esp_partition_t *run = esp_ota_get_running_partition();
    esp_ota_img_states_t s;
    const char *name = image_state(&s);
    int st = atomic_load(&state);
    int64_t left = st == PENDING && timer && esp_timer_is_active(timer) ?
                   (deadline_us - esp_timer_get_time()) / 1000000 : -1;
    const esp_app_desc_t *app = esp_app_get_description();
    char digest[2 * sizeof(app->app_elf_sha256) + 1];
    for (size_t i = 0; i < sizeof(app->app_elf_sha256); i++)
        snprintf(digest + 2 * i, 3, "%02x", (unsigned)app->app_elf_sha256[i]);
    printf("ota_slot=%s version=%s ota_state=%s trial=%s fallback=%d deadline_s=%lld elf=%s\n",
           run ? run->label : "?", app->version, name, names[st],
           st == NONE ? (int)esp_ota_check_rollback_is_possible() : (int)fallback,
           (long long)left, digest);
}
