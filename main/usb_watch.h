#pragma once
#include <stdatomic.h>
#include "usb_rcp_transport.h"

// A fast reopen can finish between supervisor samples. Invalidate old
// grants in the owner hook too, before the transport can become ready.
static atomic_bool usb_quarantined;

static void lab_usb_lost(void)
{
    if (!atomic_exchange(&usb_quarantined, true)) infra_disconnect();
}

bool lab_usb_available(void)
{
    usb_rcp_link_state_t link = usb_rcp_get_link_state();
    return link.ready && !link.fault && !atomic_load(&usb_quarantined);
}

static void lab_usb_on_failure(void)
{
    lab_usb_lost();
    lab_usb_recover();
}

// Don't wait on a parked OT owner. Reopen alone cannot clear quarantine.
// The owner must return from Spinel restoration and release the OT lock.
static usb_rcp_health_t lab_usb_health(bool started)
{
    usb_rcp_link_state_t link = usb_rcp_get_link_state();
    if (!link.ready || link.fault) {
        lab_usb_lost();
        return USB_RCP_UNHEALTHY;
    }
    // Start a full grace interval at first CDC connection. An unknown
    // sample here would count an arbitrarily long pre-connection wait.
    if (!started) return USB_RCP_UNHEALTHY;
    if (!esp_openthread_lock_acquire(0)) return USB_RCP_HEALTH_UNKNOWN;
    link = usb_rcp_get_link_state();
    if (link.ready && !link.fault) atomic_store(&usb_quarantined, false);
    else lab_usb_lost();
    esp_openthread_lock_release();
    return link.ready && !link.fault ? USB_RCP_HEALTHY : USB_RCP_UNHEALTHY;
}

static void lab_usb_reset_failed(void)
{
    // Returning leads directly to SpinelDriver's fatal exit. Park instead
    // so the independent supervisor can enforce the restart grace period.
    lab_usb_lost();
    usb_rcp_halt("No Spinel reset notification", ESP_FAIL);
}
