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
    int64_t start = esp_timer_get_time();
    vTaskDelay(pdMS_TO_TICKS(30000));
    // The first tick may be partial. A task delay can also be aborted.
    while (esp_timer_get_time() - start < 30000000) vTaskDelay(1);
#ifdef LAB_OTA
    // The pending trial's deadline owns fallback. Never reboot an
    // unverified single slot just because its radio is still absent.
    if (!trial_uart_restart_allowed()) {
        puts("UART restart withheld. No confirmed running slot.");
        for (;;) vTaskDelay(portMAX_DELAY);
    }
#endif
    printf("uart_restart start_us=%lld elapsed_us=%lld\n", (long long)start,
           (long long)(esp_timer_get_time() - start));
    // The newline submits the console line, but the USB driver can still
    // have queued bytes. A missing host must never veto the restart.
    if (usb_serial_jtag_is_driver_installed())
        (void)usb_serial_jtag_wait_tx_done(pdMS_TO_TICKS(50));
    esp_restart();
}
