#pragma once

// Avoid stdout and VFS locks while holding the OT lock. The installed
// USB Serial JTAG driver accepts a complete line or drops it under pressure.
static bool uart_fault_write(const char *line, size_t size)
{
    return usb_serial_jtag_is_driver_installed() &&
           usb_serial_jtag_write_bytes(line, size, 0) == (int)size;
}

// Append at most 20 digits without taking any stdio locks.
static char *uart_fault_number(char *end, uint64_t value)
{
    do {
        *--end = (char)('0' + value % 10);
        value /= 10;
    } while (value);
    return end;
}

// Neither failure callback can return to the driver's fatal exit.
static void uart_fault_stop(const char *reason, size_t length)
{
#ifdef LAB_OTA
    trial_uart_fault();
#endif
    lab_disable();
    lab_link_down();
    (void)uart_fault_write(reason, length);
    int64_t start = esp_timer_get_time();
    vTaskDelay(pdMS_TO_TICKS(30000));
    // The first tick may be partial. A task delay can also be aborted.
    while (esp_timer_get_time() - start < 30000000) vTaskDelay(1);
#ifdef LAB_OTA
    // The pending trial's deadline owns fallback. Never reboot an
    // unverified single slot just because its radio is still absent.
    if (!trial_uart_restart_allowed()) {
        static const char withheld[] = "UART restart withheld. No confirmed running slot.\r\n";
        (void)uart_fault_write(withheld, sizeof(withheld) - 1);
        for (;;) vTaskDelay(portMAX_DELAY);
    }
#endif
    static const char prefix[] = "uart_restart start_us=";
    static const char middle[] = " elapsed_us=";
    char line[sizeof(prefix) - 1 + 20 + sizeof(middle) - 1 + 20 + 2];
    char *end = line + sizeof(line);
    char *p = end;
    *--p = '\n';
    *--p = '\r';
    p = uart_fault_number(p, esp_timer_get_time() - start);
    p -= sizeof(middle) - 1;
    memcpy(p, middle, sizeof(middle) - 1);
    p = uart_fault_number(p, start);
    p -= sizeof(prefix) - 1;
    memcpy(p, prefix, sizeof(prefix) - 1);
    // Only wait for a decision that was actually enqueued.
    if (uart_fault_write(p, end - p))
        (void)usb_serial_jtag_wait_tx_done(pdMS_TO_TICKS(50));
    esp_restart();
}

// SpinelDriver exhausted both reset waits without a notification.
static void lab_uart_reset_failed(void)
{
    static const char reason[] = "UART RCP reset failed. Forwarding disabled. Waiting 30 seconds.\r\n";
    uart_fault_stop(reason, sizeof(reason) - 1);
}

// RadioSpinel rejected the radio after the initial handshake. This must
// never be presented as evidence of a missing reset notification.
static void lab_uart_incompatible(void)
{
    static const char reason[] = "UART RCP incompatible. Forwarding disabled. Waiting 30 seconds.\r\n";
    uart_fault_stop(reason, sizeof(reason) - 1);
}

// A protocol mismatch terminates SpinelDriver before the RadioSpinel
// compatibility callback. Generic startup failure also covers property
// timeouts, but does not establish which operation failed.
static void lab_uart_startup_exit(uint8_t code, void *context)
{
    (void)context;
    if (code == OT_EXIT_RADIO_SPINEL_INCOMPATIBLE) {
        lab_uart_incompatible();
    } else if (code == OT_EXIT_FAILURE) {
        static const char reason[] = "UART OpenThread startup failed. Forwarding disabled. Waiting 30 seconds.\r\n";
        uart_fault_stop(reason, sizeof(reason) - 1);
    }
}
