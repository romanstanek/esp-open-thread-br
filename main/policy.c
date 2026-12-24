#include "policy.h"
#include <string.h>
#include <stdatomic.h>

// Two isolated /64s. The Ethernet test computer is always ::2.
#define LAB_PREFIX 0xfd, 0x5a, 0x33, 0xb4, 0x17, 0x01, 0
const uint8_t ethernet_router[16] = { LAB_PREFIX, 1, [15] = 1 };
const uint8_t ethernet_host[16] = { LAB_PREFIX, 1, [15] = 2 };
const uint8_t thread_prefix[8] = { LAB_PREFIX, 2 };

static atomic_int automatic;
static int have_routes;
// Shared by the Ethernet event, console, OT and TCP/IP tasks.
static atomic_uint generation, link_epoch, discovery_epoch, routes_session;
static unsigned installed_generation;
// Zero is always off, including at generation wrap.
static atomic_uint reverse_session;
static uint8_t pair_host[16], pair_peer[16];
// (session + 1) << 32 | reports << 24 | protocol << 16 | port. Zero is off.
enum { SERVICE_REPORTS = 1u << 24 };
static atomic_ullong service_grant;
static atomic_uint service_epoch;
// Only the TCP/IP thread touches the endpoints. Console stats read the
// session and deadline, and any task can revoke the session.
static atomic_uint matter_session;
static atomic_ullong matter_deadline;
// Published by the TCP/IP thread after acceptance. High half identifies
// the service epoch, low half counts successful installations this boot.
static atomic_ullong matter_publication;
static atomic_uint matter_peer_count;
enum { MATTER_WINDOW_MS = 300000 };
static uint8_t matter_host[16], matter_peers[2][16];
static uint16_t matter_client;

unsigned lab_service_epoch(void)
{
    return atomic_load(&service_epoch);
}

static void service_arm(unsigned session, uint8_t proto, uint16_t port, unsigned flags)
{
    lab_service_off();
    unsigned long long tag = automatic || !port ||
                             (proto != SERVICE_UDP && proto != SERVICE_TCP) ? 0 : session + 1u;
    atomic_store(&service_grant, tag ? tag << 32 | flags | (unsigned)proto << 16 | port : 0);
}

void lab_service_arm(unsigned session, uint8_t proto, uint16_t port)
{
    service_arm(session, proto, port, 0);
}

void lab_service_arm_reports(unsigned session)
{
    service_arm(session, SERVICE_UDP, 5540, SERVICE_REPORTS);
}

void lab_service_off(void)
{
    atomic_store(&matter_session, 0);
    atomic_store(&service_grant, 0);
    atomic_fetch_add(&service_epoch, 1);
}

static uint32_t current_service(void)
{
    unsigned long long grant = atomic_load(&service_grant);
    unsigned tag = (unsigned)(grant >> 32);
    if (automatic || !tag || tag != lab_generation() + 1) return 0;
    return (uint32_t)grant;
}

int lab_service_reports_enabled(void)
{
    return (current_service() & SERVICE_REPORTS) != 0;
}

int lab_service_enabled(uint8_t *proto, uint16_t *port)
{
    uint32_t grant = current_service();
    if (!grant) return 0;
    if (proto) *proto = (uint8_t)(grant >> 16);
    if (port) *port = (uint16_t)grant;
    return 1;
}

void lab_reverse_arm(unsigned session)
{
    atomic_store(&reverse_session, automatic ? 0 : session + 1);
}

void lab_reverse_off(void)
{
    atomic_store(&reverse_session, 0);
}

static int reverse_current(void)
{
    unsigned tag = atomic_load(&reverse_session);
    return tag && tag == lab_generation() + 1;
}

int lab_reverse_enabled(void) { return !automatic && reverse_current(); }
int lab_pair_enabled(void) { return automatic && reverse_current(); }

int lab_pair_arm(unsigned session, const uint8_t host[16], const uint8_t peer[16])
{
    lab_reverse_off();
    if (!automatic || session != lab_generation() || lab_route(host) != ETHERNET ||
        lab_route(peer) != THREAD) return 0;
    memcpy(pair_host, host, 16);
    memcpy(pair_peer, peer, 16);
    atomic_store(&reverse_session, session + 1);
    return lab_pair_enabled();
}

unsigned lab_generation(void)
{
    return atomic_load(&generation);
}

unsigned lab_discovery_epoch(void) { return atomic_load(&discovery_epoch); }

int lab_auto_ready(void)
{
    unsigned tag = atomic_load(&routes_session);
    return tag && tag == lab_generation() + 1;
}

unsigned lab_invalidate(void)
{
    atomic_fetch_add(&discovery_epoch, 1);
    lab_reverse_off();
    lab_service_off();
    return atomic_fetch_add(&generation, 1) + 1;
}

int lab_invalidate_if_current(unsigned session)
{
    if (!atomic_compare_exchange_strong(&generation, &session, session + 1)) return 0;
    atomic_fetch_add(&discovery_epoch, 1);
    return 1;
}

static uint8_t lan64[8], mesh64[8];
// Only the TCP/IP thread installs routes or manages the promotion FIFO.
// Keep the last pair across a temporary gap in Network Data. Installing
// a different pair permanently retires requests for the previous pair.
static unsigned prefix_revision;

unsigned lab_prefix_revision(void)
{
    return prefix_revision;
}

unsigned lab_link_epoch(void)
{
    return atomic_load(&link_epoch);
}

void lab_link_down(void)
{
    atomic_fetch_add(&link_epoch, 1);
    lab_invalidate();
}

int lab_link_unverified(unsigned session)
{
    // A concurrent Thread change retires ordinary traffic, but a final
    // withdrawal is still allowed until the Ethernet epoch advances.
    atomic_fetch_add(&link_epoch, 1);
    return lab_invalidate_if_current(session);
}

int lab_automatic(void) { return atomic_load(&automatic); }

void lab_begin_auto(void)
{
    lab_reverse_off();
    lab_service_off();
    atomic_store(&routes_session, 0);
    automatic = 1;
    have_routes = 0;
}

void lab_auto_routes(unsigned epoch, const uint8_t *lan, const uint8_t *mesh)
{
    if (epoch != lab_generation()) return;
    installed_generation = epoch;
    have_routes = lan && mesh && memcmp(lan, mesh, 8) != 0;
    // Reinstalling cached prefixes starts a new authorization interval.
    // Reject requests queued while routes were withdrawn or invalidated.
    int changed = have_routes && (memcmp(lan64, lan, 8) || memcmp(mesh64, mesh, 8));
    if (changed) prefix_revision++;
    if (!have_routes || !lab_auto_ready() || changed) {
        atomic_store(&routes_session, 0);
        atomic_fetch_add(&discovery_epoch, 1);
        lab_reverse_off();
        lab_service_off();
    }
    if (have_routes) {
        memcpy(lan64, lan, 8);
        memcpy(mesh64, mesh, 8);
        atomic_store(&routes_session, epoch + 1);
    }
}

static int allowed_host(const uint8_t *addr)
{
    return automatic ? lab_route(addr) == ETHERNET : memcmp(addr, ethernet_host, 16) == 0;
}

static int manual_conflict;

void lab_manual_conflict(int conflict)
{
    manual_conflict = conflict;
}

enum link lab_route(const void *dest)
{
    if (automatic) {
        if (!have_routes || installed_generation != lab_generation()) return OTHER;
        if (memcmp(dest, mesh64, 8) == 0) return THREAD;
        if (memcmp(dest, lan64, 8) == 0) return ETHERNET;
        return OTHER;
    }
    if (manual_conflict) return OTHER;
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

    int reverse = lab_reverse_enabled();
    if (lab_pair_enabled()) {
        reverse = !memcmp(pair_host, h + (ingress == ETHERNET ? 8 : 24), 16) &&
                  !memcmp(pair_peer, h + (ingress == THREAD ? 8 : 24), 16);
    }
    if (ingress == ETHERNET && (h[40] == 128 || (reverse && h[40] == 129)) &&
        allowed_host(h + 8) && lab_route(h + 24) == THREAD)
        return THREAD;
    if (ingress == THREAD && (h[40] == 129 || (reverse && h[40] == 128)) &&
        lab_route(h + 8) == THREAD && allowed_host(h + 24))
        return ETHERNET;
    return OTHER;
}

static enum link port_route(enum link ingress, const uint8_t h[48], size_t total, unsigned mtu,
                            uint8_t proto, uint16_t port)
{
    // No extension headers, so fragments and routing headers are refused.
    if (total < 48 || h[0] >> 4 != 6 || h[6] != proto) return OTHER;
    size_t payload = ((unsigned)h[4] << 8) + h[5];
    size_t length = 40u + payload;
    if (payload < (proto == SERVICE_TCP ? 20u : 8u) || length > total || length > 1500)
        return OTHER;
    // Only hand oversize traffic to lwIP if it will reject it at the
    // egress MTU. A zero MTU disables lwIP's check.
    if (length > 1280 && (ingress != ETHERNET || mtu != 1280)) return OTHER;
    if (proto == SERVICE_UDP && (((unsigned)h[44] << 8) + h[45] != payload ||
                                 (!h[46] && !h[47]))) return OTHER;
    unsigned src = ((unsigned)h[40] << 8) + h[41], dst = ((unsigned)h[42] << 8) + h[43];
    if (!src || !dst) return OTHER;

    if (ingress == ETHERNET && dst == port && allowed_host(h + 8) && lab_route(h + 24) == THREAD)
        return THREAD;
    if (ingress == THREAD && src == port && lab_route(h + 8) == THREAD && allowed_host(h + 24))
        return ETHERNET;
    return OTHER;
}

enum link service_route(enum link ingress, const uint8_t h[48], size_t total, unsigned mtu)
{
    uint8_t proto;
    uint16_t port;
    if (!lab_service_enabled(&proto, &port)) return OTHER;
    return port_route(ingress, h, total, mtu, proto, port);
}

void lab_policy_local_address(const uint8_t address[16])
{
    if (lab_pair_enabled() && (!memcmp(address, pair_host, 16) || !memcmp(address, pair_peer, 16)))
        lab_reverse_off();
    // Both slots hold the first peer for a single-device grant.
    if (atomic_load(&matter_session) &&
        (!memcmp(address, matter_host, 16) || !memcmp(address, matter_peers[0], 16) ||
         !memcmp(address, matter_peers[1], 16)))
        lab_service_off();
}

int lab_matter_enabled(uint64_t now)
{
    unsigned tag = atomic_load(&matter_session);
    return tag && tag == lab_generation() + 1 && now < atomic_load(&matter_deadline);
}

struct lab_matter_stats lab_matter_stats(uint64_t now)
{
    uint64_t published = atomic_load(&matter_publication);
    struct lab_matter_stats stats = { .grants = (uint32_t)published };
    unsigned peers = atomic_load(&matter_peer_count);
    uint64_t deadline = atomic_load(&matter_deadline);
    unsigned tag = atomic_load(&matter_session);
    // Every replacement changes the epoch before touching the deadline
    // or peer count. Suppress live fields if the sample crossed a change.
    if (tag && tag == lab_generation() + 1 && deadline > now &&
        (published >> 32) == lab_service_epoch()) {
        // The console may have sampled its clock just before installation.
        uint64_t remaining = deadline - now;
        stats.remaining_ms = remaining > MATTER_WINDOW_MS ? MATTER_WINDOW_MS : (unsigned)remaining;
        stats.peers = peers;
    }
    return stats;
}

int lab_unicast_endpoint(const uint8_t addr[16])
{
    // Unique-local or global unicast, excluding subnet-router anycast.
    return ((addr[0] & 0xfe) == 0xfc || (addr[0] & 0xe0) == 0x20) &&
           memcmp(addr + 8, (const uint8_t[8]){0}, 8);
}

int lab_matter_arm_peers(unsigned session, const uint8_t host[16], uint16_t client_port,
                         const uint8_t peer[16], const uint8_t second[16], uint64_t now)
{
    lab_service_off();
    unsigned epoch = lab_service_epoch();
    if (!automatic || !host || !peer || !client_port || session != lab_generation() ||
        now > UINT64_MAX - MATTER_WINDOW_MS ||
        !lab_unicast_endpoint(host) || !lab_unicast_endpoint(peer) ||
        lab_route(host) != ETHERNET || lab_route(peer) != THREAD) return 0;
    if (second && (!memcmp(peer, second, 16) || !lab_unicast_endpoint(second) ||
                   lab_route(second) != THREAD)) return 0;
    memcpy(matter_host, host, 16);
    memcpy(matter_peers[0], peer, 16);
    // Overwrite both slots on a one-peer replacement, too.
    memcpy(matter_peers[1], second ? second : peer, 16);
    matter_client = client_port;
    atomic_store(&matter_deadline, now + MATTER_WINDOW_MS);
    atomic_store(&matter_peer_count, second ? 2 : 1);
    atomic_store(&matter_session, session + 1);
    if (epoch != lab_service_epoch()) atomic_store(&matter_session, 0);
    if (!lab_matter_enabled(now)) return 0;
    uint32_t grants = (uint32_t)atomic_load(&matter_publication) + 1u;
    atomic_store(&matter_publication, (uint64_t)epoch << 32 | grants);
    return 1;
}

int lab_matter_arm(unsigned session, const uint8_t host[16], uint16_t client_port,
                   const uint8_t peer[16], uint64_t now)
{
    return lab_matter_arm_peers(session, host, client_port, peer, NULL, now);
}

enum link matter_route(enum link ingress, const uint8_t h[48], size_t total, uint64_t now)
{
    if (!lab_matter_enabled(now) || total > 1280) return OTHER;
    enum link to = port_route(ingress, h, total, 0, SERVICE_UDP, 5540);
    if (to == OTHER) return OTHER;
    const uint8_t *client = h + (to == THREAD ? 40 : 42);
    const uint8_t *peer = h + (to == THREAD ? 24 : 8);
    if (((unsigned)client[0] << 8 | client[1]) != matter_client ||
        memcmp(matter_host, h + (to == THREAD ? 8 : 24), 16) ||
        (memcmp(matter_peers[0], peer, 16) && memcmp(matter_peers[1], peer, 16))) return OTHER;
    return to;
}
