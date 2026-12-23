#pragma once

#include "lib/platform/exit_code.h"

// The pinned driver calls SuccessOrDie on its first property reads, even
// when CDC stayed connected. No transport callback sees the final timeout.
// Registered only for initialization, with the Spinel owner's query flag.
static void lab_usb_startup_exit(uint8_t code, void *context)
{
    if (code != OT_EXIT_FAILURE && code != OT_EXIT_RADIO_SPINEL_INCOMPATIBLE) return;
    if (!context || !*(const bool *)context) return;
    // Termination is already latched. Do not re-enter OT or try to resume
    // this instance. The independent supervisor or OTA deadline owns reset.
    lab_usb_lost();
    usb_rcp_halt("Spinel startup failed", ESP_FAIL);
}
