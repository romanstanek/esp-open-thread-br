// Keep the pinned CDC driver and its fake host in C, including its halt trap.
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wreturn-type"
#define main transport_test_main
#define esp_openthread_transport_notify_host_rx fake_transport_notify_host_rx
#include "transport.c"
#undef esp_openthread_transport_notify_host_rx
#undef main
#pragma GCC diagnostic pop

void dispatch_test(void (*reset)(void), void (*bind_handler)(void), void (*send_frame)(void))
{
    usb_rcp_stats_t stats;
    assert(usb_rcp_start() == ESP_OK && usb_rcp_wait_ready() == ESP_OK);
    assert(callbacks.data_cb((const uint8_t *)"old", 3, NULL));
    disconnect();
    reset();
    usb_rcp_get_stats(&stats);
    assert(!stats.ready && stats.fault && !stats.recovery_attempts && !stats.recoveries);
    assert(opens == 1 && !closes && !resets && used == 3);
    puts("PASS  unregistered ESP Spinel reset returns success without CDC recovery");

    bind_handler();
    failures = 2;
    reset();
    usb_rcp_get_stats(&stats);
    assert(stats.ready && !stats.fault && !stats.halted && stats.recoveries == 1);
    assert(stats.recovery_attempts == 3 && opens == 4 && closes == 1 && resets == 1);
    assert(driver_open && !used && !stats.rcp_restorations);
    send_frame();
    usb_rcp_get_stats(&stats);
    assert(stats.tx_bytes > 0 && !stats.tx_failures);
    puts("PASS  registered ESP Spinel reset purges stale RX and reopens CDC on attempt three");

    disconnect();
    failures = 5;
    if (!setjmp(parked)) {
        reset();
        assert(false); // The exhausted transport must park instead of reporting success.
    }
    usb_rcp_get_stats(&stats);
    assert(stats.halted && stats.fault && !stats.ready && !restarts && !driver_open);
    assert(stats.recoveries == 1 && stats.recovery_attempts == 8 && !stats.rcp_restorations);
    assert(!strcmp(stats.halt_reason.reason, "USB recovery exhausted"));
    puts("PASS  five more failed CDC attempts halt the ESP Spinel reset callback");
}

void dispatch_input(const uint8_t *bytes, size_t len)
{
    assert(callbacks.data_cb(bytes, len, NULL));
}

void dispatch_disconnect(void)
{
    assert(used);
    disconnect();
}
