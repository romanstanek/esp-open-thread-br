#pragma once
// Host substitutes for IDF platform services outside the reset path.
extern "C" {
#include "stubs.h"
}
#include <unistd.h>
typedef int gpio_num_t, uart_port_t, uart_config_t;
typedef int esp_ieee802154_frame_info_t, esp_ieee802154_pending_mode_t, esp_ieee802154_tx_error_t;
typedef struct {
    esp_err_t (*transport_tx)(const void *, size_t);
    esp_err_t (*transport_rx)(void *, size_t, size_t *);
    uint32_t bus_speed;
} esp_openthread_transport_config_t;
#define CONFIG_OPENTHREAD_TRANSPORT_BUFFER_SIZE 2048
#define ESP_LOGD(tag, ...) ((void)(tag))
#define MALLOC_CAP_8BIT 0
#define EFD_SUPPORT_ISR 0
#define heap_caps_malloc(size, caps) malloc(size)
#define heap_caps_free free
// One pipe emulates the reader and wakeup for this single-interface test.
extern int wake_writer;
static inline int eventfd(unsigned, int)
{
    int fds[2];
    if (pipe(fds)) return -1;
    wake_writer = fds[1];
    return fds[0];
}
