#pragma once
#include <stdbool.h>
#include <string.h>
#include "usb_rcp_transport.h"

// HDLC for IID 0, TID 0, SPINEL_CMD_RESET, SPINEL_RESET_STACK.
static const uint8_t lab_usb_reset_frame[] = {0x7e, 0x80, 0x01, 0x02, 0xea, 0xf0, 0x7e};

static inline esp_err_t lab_usb_tx_guard(const void *buf, size_t length, bool quarantined)
{
    esp_err_t err = usb_rcp_transport_tx(buf, length);
    // A failed software reset must return to SpinelDriver for hardware
    // fallback. During restoration a failed property write instead goes
    // straight to SuccessOrDie. Park under the existing supervisor.
    if (err != ESP_OK && quarantined &&
        (length != sizeof(lab_usb_reset_frame) || memcmp(buf, lab_usb_reset_frame, length)))
        usb_rcp_halt("Spinel recovery TX failed", err);
    return err;
}

// Only the Spinel owner calls this hook. The transport closes the old CDC
// handle, discards queued bytes, and either reopens or parks the caller.
// Reopening a USB serial port need not reset the radio. Request a stack
// reset explicitly and leave the notification for SpinelDriver::WaitResponse.
static void lab_usb_recover(void)
{
    usb_rcp_recover();
    // The host test checks this entire frame against OpenThread's encoder.
    esp_err_t err = usb_rcp_transport_tx(lab_usb_reset_frame, sizeof(lab_usb_reset_frame));
    if (err != ESP_OK) usb_rcp_halt("Spinel reset TX failed", err);
}
