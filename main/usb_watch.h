#pragma once
#include <stdatomic.h>
#include "usb_rcp_transport.h"

// Only the OT owner changes quarantine. The watchdog and lwIP can both
// observe it without waiting on a blocked Spinel operation.
static atomic_bool usb_quarantined;
static atomic_uint usb_confirmations, usb_idle_attempts;
static unsigned usb_attempt;
static int64_t usb_deadline;
// Protected by the OT lock. A free lock alone cannot distinguish a
// normally idle owner from a main loop stuck outside platform_process.
static int64_t usb_owner_us = -1;

#ifdef LAB_OTA
static atomic_bool usb_trial_interrupted;
#endif

static void lab_usb_lost(void)
{
#ifdef LAB_OTA
    // A successful reopen can clear quarantine before trial_checkpoint
    // notices the interruption. Keep separate evidence for this boot.
    atomic_store(&usb_trial_interrupted, true);
#endif
    if (!atomic_exchange(&usb_quarantined, true)) infra_disconnect();
}

bool lab_usb_available(void)
{
    usb_rcp_link_state_t link = usb_rcp_get_link_state();
    return link.ready && !link.fault && !atomic_load(&usb_quarantined);
}

#ifdef LAB_OTA
bool lab_usb_trial_ready(void)
{
    return lab_usb_available() && !atomic_load(&usb_trial_interrupted);
}
#endif

static void lab_usb_on_failure(void)
{
    lab_usb_lost();
    usb_attempt++;
    lab_usb_notice_begin();
    lab_usb_recover();
    usb_deadline = esp_timer_get_time() + 2000000;
}

// The IDF compatibility trampoline requires a registered callback.
// Returning would let RadioSpinel exit immediately, bypassing supervision.
static void lab_usb_incompatible(void)
{
    lab_usb_lost();
    usb_rcp_halt("Incompatible Spinel radio", ESP_FAIL);
}

static void lab_usb_reset_failed(void)
{
    // Returning leads directly to SpinelDriver's fatal exit. Park instead
    // so the independent supervisor can enforce the restart grace period.
    lab_usb_lost();
    usb_rcp_halt("No Spinel reset notification", ESP_FAIL);
}

static void lab_usb_idle_recover(void)
{
    atomic_fetch_add(&usb_idle_attempts, 1);
    lab_usb_on_failure();
}

// Run after the SDK's radio workflow under the OT lock. An unplug before
// a command is sent can bypass RadioSpinel's response timeout entirely.
static void lab_usb_owner(otInstance *instance)
{
    usb_owner_us = esp_timer_get_time();
    usb_rcp_link_state_t link = usb_rcp_get_link_state();
    if (link.fault) {
        lab_usb_idle_recover();
        return;
    }
    if (!atomic_load(&usb_quarantined) || !link.ready) return;
    if (!lab_usb_notice_seen()) {
        if (esp_timer_get_time() < usb_deadline) return;
        // CDC callbacks run outside the OT lock. A second unplug since
        // the first snapshot needs a fresh reopen, even at the deadline.
        if (usb_rcp_get_link_state().fault) lab_usb_idle_recover();
        else lab_usb_reset_failed();
        return;
    }

    // GetTransmitPower performs an uncached Spinel transaction. It can
    // itself trigger recovery, so a reply from another attempt cannot
    // authorize this one. Never run this call from the supervisor.
    unsigned before = usb_attempt;
    int8_t power;
    otError err = otPlatRadioGetTransmitPower(instance, &power);
    link = usb_rcp_get_link_state();
    if (before != usb_attempt || !link.ready || link.fault) return;
    if (err != OT_ERROR_NONE) usb_rcp_halt("Spinel power query failed", err);
    atomic_fetch_add(&usb_confirmations, 1);
    atomic_store(&usb_quarantined, false);
}

static usb_rcp_health_t lab_usb_health(bool started)
{
    // Start the grace interval after initial CDC connection, even if the
    // device was absent for a long time at boot.
    if (!started || !lab_usb_available()) return USB_RCP_UNHEALTHY;
    if (!esp_openthread_lock_acquire(0)) return USB_RCP_HEALTH_UNKNOWN;
    bool available = lab_usb_available();
    // usb_update caps select at 1 s and even idle timeouts run usb_process.
    // Allow scheduling jitter without indefinitely reusing a previous tick.
    int64_t now = esp_timer_get_time();
    bool recent = usb_owner_us >= 0 && now >= usb_owner_us && now - usb_owner_us < 3000000;
    esp_openthread_lock_release();
    if (!available) return USB_RCP_UNHEALTHY;
    return recent ? USB_RCP_HEALTHY : USB_RCP_HEALTH_UNKNOWN;
}

enum lab_usb_stage { LAB_USB_WAIT_CDC, LAB_USB_WAIT_OT, LAB_USB_RUNNING };

static inline void lab_usb_supervisor_step(enum lab_usb_stage stage)
{
#ifdef LAB_OTA
    if (!trial_usb_restart_allowed()) return;
#endif
    if (stage == LAB_USB_WAIT_CDC) {
        // Ordinary open retries may wait indefinitely for the first dongle.
        // A halted USB host or parked setup owner can no longer retry.
        usb_rcp_stats_t stats;
        usb_rcp_get_stats(&stats);
        if (!stats.halted) return;
    }
    usb_rcp_health_t health = lab_usb_health(stage == LAB_USB_RUNNING);
    // The transport times UNKNOWN from the last healthy sample and
    // UNHEALTHY from the first known fault. Keep the original clock until
    // a healthy sample cancels it. At startup use a fresh fault interval
    // so the wait for CDC or OTA validation never consumes the grace.
    static usb_rcp_health_t interval = USB_RCP_UNHEALTHY;
    if (health == USB_RCP_HEALTHY || interval == USB_RCP_HEALTHY) interval = health;
    usb_rcp_supervise(interval);
}
