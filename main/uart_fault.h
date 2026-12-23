#pragma once

// SpinelDriver calls this on the OT owner after both reset waits fail.
// Returning from the callback goes directly to the driver's fatal exit.
static void lab_uart_reset_failed(void)
{
#ifdef LAB_OTA
    trial_uart_fault();
#endif
    lab_disable();
    lab_link_down();
    puts("UART RCP reset failed. Forwarding disabled. Waiting 30 seconds.");
    vTaskDelay(pdMS_TO_TICKS(30000));
#ifdef LAB_OTA
    // The pending trial's deadline owns fallback. Never reboot an
    // unverified single slot just because its radio is still absent.
    if (!trial_uart_restart_allowed()) {
        puts("UART restart withheld. No confirmed running slot.");
        for (;;) vTaskDelay(portMAX_DELAY);
    }
#endif
    esp_restart();
}
