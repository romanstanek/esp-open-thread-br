// Reuse the pinned component's actual driver callbacks and fake CDC host.
// Its standalone main relies on C's implicit return for that name only.
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wreturn-type"
#define main transport_test_main
#include "transport.c"
#undef main
#pragma GCC diagnostic pop
#include "usb_status.h"

int main(void)
{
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
