// Isolated lwIP transit. Capture Thread-bound requests and check wired replies.
#include "weight_wire.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>
#include "lwip/init.h"
#include "lwip/ip6.h"
#include "lwip/inet_chksum.h"
#include "forward.h"
#include "policy.h"

static struct netif eth, mesh;
static ip6_addr_t host, peer;
static uint32_t clock_ms;
static uint64_t hold_until_ms;
static unsigned count;
enum { HEADER_SIZE = 48, MAX_SIZE = 1280 };
static uint8_t frames[4][MAX_SIZE];
static const uint8_t *pending_reply;
// A delayed reply may outlive several later probes. Keep the size of each
// retry by ICMP identifier for the entire host simulation.
static struct { uint16_t id, length; } repeats[15];
static unsigned repeat_count;

uint32_t sys_now(void) { return clock_ms; }
unsigned int lwip_port_rand(void) { return 42; }

unsigned weight_wire_length_for(unsigned id)
{
    assert(id && id <= UINT16_MAX);
    for (unsigned i = 0; i < repeat_count; ++i)
        if (repeats[i].id == id) return repeats[i].length;
    const char *payload = getenv("OPENBR_WEIGHT_PAYLOAD");
    if (!payload || !strcmp(payload, "0")) return HEADER_SIZE;
    if (!strcmp(payload, "small-first")) return id % 2 ? HEADER_SIZE : MAX_SIZE;
    if (!strcmp(payload, "large-first")) return id % 2 ? MAX_SIZE : HEADER_SIZE;
    assert(!strcmp(payload, "1232"));
    return MAX_SIZE;
}

void weight_wire_repeat(unsigned id, unsigned parent)
{
    assert(id && id <= UINT16_MAX && id != parent && repeat_count < sizeof(repeats) / sizeof(repeats[0]));
    for (unsigned i = 0; i < repeat_count; ++i) assert(id != repeats[i].id);
    repeats[repeat_count].length = weight_wire_length_for(parent);
    repeats[repeat_count++].id = id;
}

static unsigned packet_id(const uint8_t *packet)
{
    return (packet[44] << 8) | packet[45];
}

static uint8_t payload_byte(unsigned id, unsigned offset)
{
    return (uint8_t)(id + (id >> 8) + offset + (offset >> 8));
}

static void echo(uint8_t *packet, unsigned id, unsigned hops)
{
    unsigned length = weight_wire_length_for(id);
    uint16_t icmp_size = length - 40;
    memset(packet, 0, HEADER_SIZE);
    packet[0] = 0x60;
    packet[4] = icmp_size >> 8;
    packet[5] = (uint8_t)icmp_size;
    packet[6] = 58;
    packet[7] = hops;
    memcpy(packet + 8, host.addr, 16);
    memcpy(packet + 24, peer.addr, 16);
    packet[40] = 128;
    packet[44] = id >> 8;
    packet[45] = id;
    for (unsigned i = HEADER_SIZE; i < length; ++i) packet[i] = payload_byte(id, i - HEADER_SIZE);
    struct pbuf body = {.payload = packet + 40, .len = icmp_size, .tot_len = icmp_size};
    uint16_t checksum = ip6_chksum_pseudo(&body, 58, icmp_size, &host, &peer);
    memcpy(packet + 42, &checksum, 2);
}

static err_t capture(struct netif *out, struct pbuf *p, const ip6_addr_t *dst)
{
    uint8_t wire[MAX_SIZE], expected[MAX_SIZE];
    unsigned length = p->tot_len;
    assert(length >= HEADER_SIZE && length <= MAX_SIZE);
    assert(pbuf_copy_partial(p, wire, length, 0) == length);
    unsigned id = packet_id(wire);
    assert(length == weight_wire_length_for(id));
    if (pending_reply) {
        assert(out == &eth && ip6_addr_cmp(dst, &host) && id == packet_id(pending_reply));
        assert(wire[7] + 1 == pending_reply[7] && !memcmp(wire, pending_reply, 7) &&
               !memcmp(wire + 8, pending_reply + 8, length - 8));
        pending_reply = NULL;
        return ERR_OK;
    }
    assert(out == &mesh && ip6_addr_cmp(dst, &peer));
    echo(expected, id, 63);
    assert(id && !memcmp(wire, expected, length));
    assert(count < sizeof(frames) / sizeof(frames[0]));
    memcpy(frames[count], wire, length);
    count++;
    return ERR_OK;
}

static err_t setup(struct netif *n)
{
    n->output_ip6 = capture;
    n->name[0] = n == &eth ? 'e' : 'o';
    n->name[1] = 't';
    n->mtu = n == &eth ? 1500 : 1280;
    return ERR_OK;
}

void weight_wire_start(void)
{
    ip6_addr_t wired, thread;
    assert(ip6addr_aton("fd02::5678", &wired) && ip6addr_aton("fd01::1234", &thread));
    weight_wire_init((const uint8_t *)wired.addr, (const uint8_t *)thread.addr);
}

void weight_wire_init(const uint8_t wired[16], const uint8_t thread[16])
{
    assert(!netif_list && memcmp(wired, thread, 8));
    repeat_count = 0;
    memcpy(host.addr, wired, 16);
    memcpy(peer.addr, thread, 16);
    lwip_init();
    struct netif *nets[] = {&eth, &mesh};
    for (unsigned i = 0; i < 2; ++i) {
        struct netif *n = nets[i];
        assert(netif_add_noaddr(n, NULL, setup, ip6_input) == n);
        ip6_addr_t addr;
        assert(ip6addr_aton(i ? "fe80::b" : "fe80::a", &addr));
        ip6_addr_assign_zone(&addr, IP6_UNICAST, n);
        netif_ip6_addr_set(n, 0, &addr);
        netif_ip6_addr_set_state(n, 0, IP6_ADDR_PREFERRED);
        netif_set_link_up(n);
        netif_set_up(n);
    }
    lab_bind(&eth, &mesh);
    lab_begin_auto();
    lab_auto_routes(lab_generation(), (const uint8_t *)host.addr, (const uint8_t *)peer.addr);
    lab_enable();
    assert(lab_auto_ready());
}

void weight_wire_routes(const uint8_t omr[16])
{
    lab_auto_routes(lab_generation(), (const uint8_t *)host.addr, omr);
}

// Changing the probe endpoint must never install its prefix implicitly.
void weight_wire_target(const uint8_t address[16])
{
    assert(address && !pending_reply);
    memcpy(peer.addr, address, 16);
}

static void set_clock(uint32_t now)
{
    assert(now >= clock_ms);
    clock_ms = now;
    count = 0;
}

static void inject(struct netif *in, const uint8_t *packet)
{
    unsigned length = weight_wire_length_for(packet_id(packet));
    struct pbuf *p = pbuf_alloc(PBUF_LINK, length, PBUF_RAM);
    assert(p && pbuf_take(p, packet, length) == ERR_OK);
    assert(ip6_input(p, in) == ERR_OK);
}

unsigned weight_wire_ping(uint16_t id, uint32_t now)
{
    set_clock(now);
    uint8_t packet[MAX_SIZE];
    echo(packet, id, 64);
    inject(&eth, packet);
    return count;
}

void weight_wire_reply(const uint8_t *packet)
{
    unsigned id = packet_id(packet);
    unsigned length = weight_wire_length_for(id);
    uint16_t icmp_size = length - 40;
    assert(!pending_reply && packet[0] >> 4 == 6 && ((packet[4] << 8) | packet[5]) == icmp_size &&
           packet[6] == 58 && packet[7] > 1);
    assert(!memcmp(packet + 8, peer.addr, 16) && !memcmp(packet + 24, host.addr, 16));
    assert(packet[40] == 129 && !packet[41] && (packet[44] || packet[45]) &&
           !packet[46] && !packet[47]);
    for (unsigned i = HEADER_SIZE; i < length; ++i) assert(packet[i] == payload_byte(id, i - HEADER_SIZE));
    uint8_t icmp[MAX_SIZE - 40];
    memcpy(icmp, packet + 40, icmp_size);
    struct pbuf body = {.payload = icmp, .len = icmp_size, .tot_len = icmp_size};
    assert(ip6_chksum_pseudo(&body, 58, icmp_size, &peer, &host) == 0);
    // ip6_input is synchronous. Only the Ethernet output callback clears
    // this pointer. Leave the request batch intact while handling replies.
    pending_reply = packet;
    inject(&mesh, packet);
    assert(!pending_reply);
}

void weight_wire_hold(uint32_t now, uint32_t window_ms)
{
    set_clock(now);
    // Use the original promotion time, even if requests arrive much later.
    hold_until_ms = (uint64_t)now + window_ms;
    lab_hold_transit();
}

unsigned weight_wire_release(uint32_t now)
{
    set_clock(now);
    lab_finish_hold(lab_hold_token(), hold_until_ms);
    return count;
}

const uint8_t *weight_wire_packet(unsigned index)
{
    assert(index < count);
    return frames[index];
}

void weight_wire_verify(unsigned enqueued, unsigned expired, unsigned cancelled, unsigned max_wait_ms)
{
    struct lab_hold_stats stats = lab_hold_stats();
    assert(expired <= enqueued && stats.enqueued == enqueued && stats.expired == expired);
    assert(stats.cancelled == cancelled && cancelled <= enqueued - expired);
    assert(stats.reinjected == enqueued - expired - cancelled && stats.max_wait_ms == max_wait_ms);
    assert(!stats.full && !stats.no_memory);
}

void weight_wire_check_expiry(unsigned enqueued, unsigned expired, unsigned max_wait_ms)
{
    weight_wire_verify(enqueued, expired, 0, max_wait_ms);
    lab_disable();
    netif_remove(&mesh);
    netif_remove(&eth);
}

void weight_wire_check(unsigned enqueued, unsigned max_wait_ms)
{
    weight_wire_check_expiry(enqueued, 0, max_wait_ms);
}

void weight_wire_finish(void)
{
    weight_wire_check(2, 1154);
}
