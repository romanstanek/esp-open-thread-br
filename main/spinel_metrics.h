#pragma once

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

struct lab_spinel_metrics {
    uint32_t timeout;
    uint32_t reset;
    uint32_t restore; // Restoration attempts, including failures.
    uint32_t parse;
};

// Read cached host counters under the OpenThread lock. No RCP transaction.
void lab_spinel_metrics(struct lab_spinel_metrics *out);

#ifdef __cplusplus
}
#endif
