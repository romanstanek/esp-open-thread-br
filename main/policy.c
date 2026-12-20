#include "policy.h"
#include <string.h>

// Two isolated /64s. The Ethernet test computer is always ::2.
#define LAB_PREFIX 0xfd, 0x5a, 0x33, 0xb4, 0x17, 0x01, 0
const uint8_t ethernet_router[16] = { LAB_PREFIX, 1, [15] = 1 };
static const uint8_t ethernet_host[16] = { LAB_PREFIX, 1, [15] = 2 };
const uint8_t thread_prefix[8] = { LAB_PREFIX, 2 };

enum link lab_route(const void *dest)
{
    if (memcmp(dest, thread_prefix, 8) == 0) return THREAD;
    if (memcmp(dest, ethernet_router, 8) == 0) return ETHERNET;
    return OTHER;
}

enum link echo_route(enum link ingress, const uint8_t h[48], size_t total)
{
    if (total < 48 || h[0] >> 4 != 6 || h[6] != 58 || h[7] <= 1 || h[41] != 0)
        return OTHER;
    size_t length = 40u + ((unsigned)h[4] << 8) + h[5];
    if (length < 48 || length > total || length > 1280) return OTHER;

    if (ingress == ETHERNET && h[40] == 128 &&
        memcmp(h + 8, ethernet_host, 16) == 0 && lab_route(h + 24) == THREAD)
        return THREAD;
    if (ingress == THREAD && h[40] == 129 &&
        lab_route(h + 8) == THREAD && memcmp(h + 24, ethernet_host, 16) == 0)
        return ETHERNET;
    return OTHER;
}
