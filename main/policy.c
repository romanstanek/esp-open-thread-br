#include "policy.h"
#include <string.h>
#include <stdatomic.h>

// Two isolated /64s. The Ethernet test computer is always ::2.
#define LAB_PREFIX 0xfd, 0x5a, 0x33, 0xb4, 0x17, 0x01, 0
const uint8_t ethernet_router[16] = { LAB_PREFIX, 1, [15] = 1 };
static const uint8_t ethernet_host[16] = { LAB_PREFIX, 1, [15] = 2 };
const uint8_t thread_prefix[8] = { LAB_PREFIX, 2 };

static int automatic, have_routes;
// Shared by the Ethernet event, console, OT and TCP/IP tasks.
static atomic_uint generation, link_epoch;
static unsigned installed_generation;
// Zero is always off, including at generation wrap.
static atomic_uint reverse_session;

void lab_reverse_arm(unsigned session)
{
    atomic_store(&reverse_session, automatic ? 0 : session + 1);
}

void lab_reverse_off(void)
{
    atomic_store(&reverse_session, 0);
}

int lab_reverse_enabled(void)
{
    unsigned tag = atomic_load(&reverse_session);
    return tag && tag == lab_generation() + 1;
}

unsigned lab_generation(void)
{
    return atomic_load(&generation);
}

unsigned lab_invalidate(void)
{
    lab_reverse_off();
    return atomic_fetch_add(&generation, 1) + 1;
}

void lab_invalidate_if_current(unsigned session)
{
    atomic_compare_exchange_strong(&generation, &session, session + 1);
}

static uint8_t lan64[8], mesh64[8];

unsigned lab_link_epoch(void)
{
    return atomic_load(&link_epoch);
}

void lab_link_down(void)
{
    atomic_fetch_add(&link_epoch, 1);
    lab_invalidate();
}

void lab_begin_auto(void)
{
    lab_reverse_off();
    automatic = 1;
    have_routes = 0;
}

void lab_auto_routes(unsigned epoch, const uint8_t *lan, const uint8_t *mesh)
{
    if (epoch != lab_generation()) return;
    installed_generation = epoch;
    have_routes = lan && mesh && memcmp(lan, mesh, 8) != 0;
    if (have_routes) {
        memcpy(lan64, lan, 8);
        memcpy(mesh64, mesh, 8);
    }
}

static int allowed_host(const uint8_t *addr)
{
    return automatic ? lab_route(addr) == ETHERNET : memcmp(addr, ethernet_host, 16) == 0;
}

enum link lab_route(const void *dest)
{
    if (automatic) {
        if (!have_routes || installed_generation != lab_generation()) return OTHER;
        if (memcmp(dest, mesh64, 8) == 0) return THREAD;
        if (memcmp(dest, lan64, 8) == 0) return ETHERNET;
        return OTHER;
    }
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

    int reverse = !automatic && lab_reverse_enabled();
    if (ingress == ETHERNET && (h[40] == 128 || (reverse && h[40] == 129)) &&
        allowed_host(h + 8) && lab_route(h + 24) == THREAD)
        return THREAD;
    if (ingress == THREAD && (h[40] == 129 || (reverse && h[40] == 128)) &&
        lab_route(h + 8) == THREAD && allowed_host(h + 24))
        return ETHERNET;
    return OTHER;
}
