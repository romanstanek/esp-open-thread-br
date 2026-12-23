#pragma once
#include <stdbool.h>
#include <stddef.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

// Call only from the Spinel owner. Begin before reopening CDC, which discards the old stream.
void lab_usb_notice_begin(void);
bool lab_usb_notice_seen(void);
esp_err_t lab_usb_rx(void *buf, size_t length, size_t *received);

#ifdef __cplusplus
}
#endif
