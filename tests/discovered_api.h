#pragma once
#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

struct lab_report_trace;
struct lab_admit_trace;

typedef struct DiscoveredApi {
    void (*init)(const uint8_t *host, const uint8_t *peer, uint32_t now);
    void (*arm)(uint32_t now);
    void (*off)(void);
    void (*stop)(uint32_t now);
    void (*drop_control)(void *);
    int (*forward)(bool from_lan, const uint8_t *packet, uint16_t length, uint32_t now, uint8_t *out);
    void (*routes)(const uint8_t *link, const uint8_t *omr);
    unsigned (*discovery_epoch)(void);
    void (*arm_peer)(const uint8_t *peer, uint32_t now);
    int (*matter_enabled)(uint64_t now);
    void (*report_control)(struct lab_report_trace *trace, uint32_t now);
    void (*admit_control)(struct lab_admit_trace *trace, uint32_t now);
    void (*resume)(const uint8_t *link, const uint8_t *omr, uint32_t now);
    void (*set_time)(uint32_t now);
    void (*return_control)(void *);
} DiscoveredApi;

extern const DiscoveredApi discovered_a __attribute__((visibility("default")));
extern const DiscoveredApi discovered_b __attribute__((visibility("default")));

#ifdef __cplusplus
}
#endif
