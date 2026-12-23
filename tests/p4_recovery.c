// Reuse the pinned component's actual driver callbacks and fake CDC host.
// Its standalone main relies on C's implicit return for that name only.
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wreturn-type"
#define main transport_test_main
#include "transport.c"
#undef main
#pragma GCC diagnostic pop
#include "usb_status.h"

// A simulated restart exits via longjmp. Run each case in its own process
// so no previous grace period or transport state can leak into the next.
static void sample(uint64_t ms, usb_rcp_health_t health, uint64_t due)
{
    clock_us = (int64_t)ms * 1000;
    usb_rcp_supervise(health);
    usb_rcp_stats_t stats;
    usb_rcp_get_stats(&stats);
    assert(!restarts && stats.restart_due_uptime_ms == due);
}

static void watchdog(const char *scenario)
{
    const uint64_t grace = 900000;
    const uint64_t start = UINT32_MAX - 500;
    uint64_t due;
    if (!strcmp(scenario, "unsampled")) {
        due = grace;
        sample(100, USB_RCP_HEALTH_UNKNOWN, due);
    } else if (!strcmp(scenario, "blocked")) {
        sample(start, USB_RCP_HEALTHY, 0);
        due = start + grace;
        sample(start + 600, USB_RCP_HEALTH_UNKNOWN, due);
    } else if (!strcmp(scenario, "fault")) {
        sample(start, USB_RCP_HEALTHY, 0);
        due = start + 100 + grace;
        sample(start + 100, USB_RCP_UNHEALTHY, due);
        sample(start + 700, USB_RCP_HEALTH_UNKNOWN, due);
        sample(start + grace, USB_RCP_UNHEALTHY, due);
    } else {
        assert(!strcmp(scenario, "cancel"));
        sample(start, USB_RCP_UNHEALTHY, start + grace);
        sample(start + grace - 1, USB_RCP_HEALTHY, 0);
        sample(start + grace, USB_RCP_HEALTH_UNKNOWN, start + 2 * grace - 1);
        usb_rcp_set_observe_only(true);
        sample(start + 2 * grace, USB_RCP_UNHEALTHY, 0);
        sample(start + 4 * grace, USB_RCP_HEALTH_UNKNOWN, 0);
        return;
    }
    if (!setjmp(rebooted)) {
        sample(due - 1, USB_RCP_HEALTH_UNKNOWN, due);
        sample(due, USB_RCP_HEALTH_UNKNOWN, due);
        assert(false);
    }
    assert(restarts == 1 && s_stats.restart_due_uptime_ms == due);
    assert((uint64_t)clock_us / 1000 == due);
}

int main(int argc, char **argv)
{
    if (argc == 2) {
        watchdog(argv[1]);
        return 0;
    }
    assert(argc == 1);
    assert(usb_rcp_start() == ESP_OK && usb_rcp_wait_ready() == ESP_OK);
    lab_usb_status();
    assert(callbacks.data_cb((const uint8_t *)"old", 3, NULL));
    disconnect();
    lab_usb_status();
    failures = 2;
    usb_rcp_recover();
    lab_usb_status();
    unsigned char packet[8];
    size_t n;
    assert(usb_rcp_transport_rx(packet, sizeof packet, &n) == ESP_ERR_TIMEOUT && !n);
    usb_rcp_before_rcp_restore();
    lab_usb_status();
    assert(callbacks.data_cb((const uint8_t *)"new", 3, NULL));
    assert(usb_rcp_transport_rx(packet, sizeof packet, &n) == ESP_OK);
    assert(n == 3 && !memcmp(packet, "new", n));

    disconnect();
    failures = 5;
    if (!setjmp(parked)) {
        usb_rcp_recover();
        assert(false);
    }
    lab_usb_status();
    assert(!restarts && !driver_open);
}
