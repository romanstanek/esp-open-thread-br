// Keep the pinned fake CDC driver and halt trap on the C side of the adapter.
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wreturn-type"
#define main transport_test_main
#define esp_openthread_transport_notify_host_rx fake_transport_notify_host_rx
#include "transport.c"
#undef esp_openthread_transport_notify_host_rx
#undef main
#pragma GCC diagnostic pop
#include "usb_recovery.h"

void unplug(void) { disconnect(); }
void reopen(void) { lab_usb_recover(); }

esp_err_t guarded_write(const void *buf, size_t length, bool quarantine, bool expect_halt)
{
    // Keep longjmp strictly inside this C call, never across SDK C++ frames.
    if (!setjmp(parked)) return lab_usb_tx_guard(buf, length, quarantine, NULL);
    usb_rcp_stats_t stats;
    usb_rcp_get_stats(&stats);
    assert(expect_halt && quarantine && stats.halted && stats.fault && !stats.ready);
    assert(!strcmp(stats.halt_reason.reason, "Spinel recovery TX failed"));
    assert(stats.disconnects == 2 && stats.recoveries == 1 && !restarts);
    puts("PASS  second unplug during PHY restoration parks before Spinel fatal exit");
    exit(0);
}
