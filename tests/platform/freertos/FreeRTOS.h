#pragma once
typedef unsigned TickType_t;
#define portMAX_DELAY UINT32_MAX
#ifndef pdMS_TO_TICKS
#define pdMS_TO_TICKS(ms) (ms)
#endif
#define pdTRUE 1
#define pdPASS 1
