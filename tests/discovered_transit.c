// One OpenBR forwarding instance between a simulated LAN and a Nexus router.
// Keep lwIP headers here so the Nexus C++ target needs only a byte interface.
#include <assert.h>
#include <string.h>
#include "lwip/init.h"
#include "lwip/ip6.h"
#include "discovered_api.h"
#include "forward.h"
#include "policy.h"

static struct netif lan, mesh, *sent;
static struct lab_matter grant;
static uint32_t clock_ms;
static uint8_t frame[1280];
static uint16_t captured;

uint32_t sys_now(void) { return clock_ms; }
unsigned int lwip_port_rand(void) { return 42; }

static err_t capture(struct netif *out, struct pbuf *p, const ip6_addr_t *dst)
{
    assert(!sent && p->tot_len >= 40 && p->tot_len <= sizeof(frame));
    captured = pbuf_copy_partial(p, frame, p->tot_len, 0);
    assert(captured == p->tot_len && !memcmp(dst->addr, frame + 24, 16));
    sent = out;
    return ERR_OK;
}

static err_t setup(struct netif *n)
{
    n->name[0] = n == &lan ? 'e' : 'o';
    n->name[1] = 't';
    n->mtu = n == &lan ? 1500 : 1280;
    n->output_ip6 = capture;
    return ERR_OK;
}

static void discovered_off(void)
{
    lab_service_off();
}

static void discovered_set_time(uint32_t now)
{
    assert(now >= clock_ms);
    clock_ms = now;
}

static void discovered_stop(uint32_t now)
{
    discovered_set_time(now);
    lab_stop_forwarding();
    lab_invalidate();
    assert(!lab_enabled() && !lab_auto_ready());
}

static void discovered_arm(uint32_t now)
{
    assert(now >= clock_ms);
    clock_ms = now;
    grant.session = lab_generation();
    grant.discovery = lab_discovery_epoch();
    lab_matter_control(&grant);
    assert(grant.accepted);
}

static void discovered_arm_peer(const uint8_t *peer, uint32_t now)
{
    memcpy(grant.peer, peer, sizeof(grant.peer));
    discovered_arm(now);
}

static void discovered_init(const uint8_t *host, const uint8_t *peer, uint32_t now)
{
    assert(!netif_list);
    clock_ms = now;
    lwip_init();
    struct netif *nets[] = {&lan, &mesh};
    for (unsigned i = 0; i < 2; i++) {
        struct netif *n = nets[i];
        ip6_addr_t local;
        assert(netif_add_noaddr(n, NULL, setup, ip6_input));
        assert(ip6addr_aton(i ? "fe80::b" : "fe80::a", &local));
        ip6_addr_assign_zone(&local, IP6_UNICAST, n);
        netif_ip6_addr_set(n, 0, &local);
        netif_ip6_addr_set_state(n, 0, IP6_ADDR_PREFERRED);
        netif_set_link_up(n);
        netif_set_up(n);
    }
    lab_bind(&lan, &mesh);
    lab_begin_auto();
    lab_auto_routes(lab_generation(), host, peer);
    lab_enable();
    memcpy(grant.host, host, 16);
    memcpy(grant.peer, peer, 16);
    grant.client_port = 49153;
    discovered_arm(now);
}

static void discovered_routes(const uint8_t *link, const uint8_t *omr)
{
    lab_auto_routes(lab_generation(), link, omr);
}

static void discovered_resume(const uint8_t *link, const uint8_t *omr, uint32_t now)
{
    assert(now >= clock_ms && !lab_enabled() && !lab_auto_ready());
    clock_ms = now;
    lab_begin_auto();
    discovered_routes(link, omr);
    assert(lab_auto_ready());
    lab_enable();
}

static void discovered_report_control(struct lab_report_trace *trace, uint32_t now)
{
    assert(now >= clock_ms);
    clock_ms = now;
    lab_report_control(trace);
}

static void discovered_admit_control(struct lab_admit_trace *trace, uint32_t now)
{
    assert(now >= clock_ms);
    clock_ms = now;
    lab_admit_control(trace);
}

static int discovered_forward(bool from_lan, const uint8_t *packet, uint16_t length, uint32_t now, uint8_t *out)
{
    assert(now >= clock_ms);
    clock_ms = now;
    if (!packet || !out || length < 48 || length > sizeof(frame)) return 0;
    struct pbuf *p = pbuf_alloc(PBUF_LINK, length, PBUF_RAM);
    assert(p && pbuf_take(p, packet, length) == ERR_OK);
    sent = NULL;
    assert(ip6_input(p, from_lan ? &lan : &mesh) == ERR_OK);
    if (!sent) return 0;
    // Only an intact transit packet counts. A local reply cannot substitute.
    assert(sent == (from_lan ? &mesh : &lan) && captured == length);
    assert(frame[7] + 1 == packet[7] && !memcmp(frame, packet, 7) &&
           !memcmp(frame + 8, packet + 8, length - 8));
    memcpy(out, frame, length);
    return length;
}

// Each library exports only its own table. The callbacks and every symbol
// they call in lwIP and the firmware stay local to this particular router.
__attribute__((visibility("default"))) const DiscoveredApi DISCOVERED_API = {
    .init = discovered_init,
    .arm = discovered_arm,
    .arm_peer = discovered_arm_peer,
    .matter_enabled = lab_matter_enabled,
    .off = discovered_off,
    .stop = discovered_stop,
    .drop_control = lab_drop_control,
    .forward = discovered_forward,
    .routes = discovered_routes,
    .discovery_epoch = lab_discovery_epoch,
    .report_control = discovered_report_control,
    .admit_control = discovered_admit_control,
    .resume = discovered_resume,
    .set_time = discovered_set_time,
    .return_control = lab_return_control,
};
