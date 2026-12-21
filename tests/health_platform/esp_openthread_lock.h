#pragma once

#include <stdbool.h>
#include "freertos/FreeRTOS.h"

bool esp_openthread_lock_acquire(TickType_t block_ticks);
void esp_openthread_lock_release(void);
