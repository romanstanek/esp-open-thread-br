#pragma once
#include <stdbool.h>
#include <string.h>
#include "usb_rcp_transport.h"

// HDLC for IID 0, TID 0, SPINEL_CMD_RESET, SPINEL_RESET_STACK.
static const uint8_t lab_usb_reset_frame[] = {0x7e, 0x80, 0x01, 0x02, 0xea, 0xf0, 0x7e};

// The Spinel owner passes a query flag only during initialization.
// SpinelDriver::Init uses SuccessOrDie for its first property reads.
// A failed software reset must still reach the SDK's hardware fallback.
static inline esp_err_t lab_usb_tx_guard(const void *buf, size_t length, bool quarantined, bool *startup_query)
{
    bool reset = length == sizeof(lab_usb_reset_frame) && !memcmp(buf, lab_usb_reset_frame, length);
    if (startup_query) *startup_query = !reset;
    esp_err_t err = usb_rcp_transport_tx(buf, length);
    if (err != ESP_OK && !reset && (startup_query || quarantined))
        usb_rcp_halt(startup_query ? "Spinel startup TX failed" : "Spinel recovery TX failed", err);
    return err;
}

static inline esp_err_t lab_usb_rx_result(esp_err_t err, bool startup_query)
{
    // ESP_ERR_TIMEOUT means the nonblocking stream is empty. A CDC
    // disconnect wakes the reader and returns ESP_FAIL instead.
    if (startup_query && err == ESP_FAIL) usb_rcp_halt("Spinel startup RX failed", err);
    return err;
}

// Only the Spinel owner calls this hook. The transport closes the old CDC
// handle, discards queued bytes, and either reopens or parks the caller.
// Reopening a USB serial port need not reset the radio. Request a stack
// reset explicitly and leave the notification for SpinelDriver::WaitResponse.
static inline void lab_usb_recover(void)
{
    usb_rcp_recover();
    // The host test checks this entire frame against OpenThread's encoder.
    esp_err_t err = usb_rcp_transport_tx(lab_usb_reset_frame, sizeof(lab_usb_reset_frame));
    if (err != ESP_OK) usb_rcp_halt("Spinel reset TX failed", err);
}
