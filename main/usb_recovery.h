#pragma once
#include "usb_rcp_transport.h"

// Only the Spinel owner calls this hook. The transport closes the old CDC
// handle, discards queued bytes, and either reopens or parks the caller.
// Reopening a USB serial port need not reset the radio. Request a stack
// reset explicitly and leave the notification for SpinelDriver::WaitResponse.
static void lab_usb_recover(void)
{
    usb_rcp_recover();
    // HDLC for IID 0, TID 0, SPINEL_CMD_RESET, SPINEL_RESET_STACK.
    // The host test checks this entire frame against OpenThread's encoder.
    static const uint8_t reset[] = {0x7e, 0x80, 0x01, 0x02, 0xea, 0xf0, 0x7e};
    esp_err_t err = usb_rcp_transport_tx(reset, sizeof(reset));
    if (err != ESP_OK) usb_rcp_halt("Spinel reset TX failed", err);
}
