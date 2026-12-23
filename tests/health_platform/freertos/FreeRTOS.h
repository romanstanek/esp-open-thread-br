#pragma once

#include <stdint.h>

typedef uint32_t TickType_t;
typedef unsigned int UBaseType_t;
typedef uint8_t StackType_t;

#define configMAX_TASK_NAME_LEN 16u
#define pdMS_TO_TICKS(ms) ((TickType_t)(ms))
