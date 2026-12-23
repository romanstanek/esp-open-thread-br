// Real lwIP Ethernet frames, fake driver. No wall clock, hardware or sockets.
#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include "lwip/ethip6.h"
#include "lwip/inet_chksum.h"
#include "lwip/init.h"
#include "lwip/mld6.h"
#include "lwip/prot/icmp6.h"
#include "lwip/udp.h"
#include "netif/ethernet.h"
#include "lwip_default_hooks.h"

static struct netif lan;
static ip6_addr_t group;
static unsigned adds, removes, reports, done, blocked, delivered;
static bool reject_filter;

unsigned int lwip_port_rand(void) { return 42; }
u32_t sys_now(void) { return 1; }

struct netif *lwip_hook_ip6_route(const ip6_addr_t *src, const ip6_addr_t *dst)
{
    (void)src;
    (void)dst;
    return NULL;
}

int lwip_hook_ip6_input(struct pbuf *packet, struct netif *netif)
{
    (void)packet;
    (void)netif;
    return 0;
}

static err_t filter(struct netif *netif, const ip6_addr_t *addr, enum netif_mac_filter_action action)
{
    assert(netif == &lan);
    if (!ip6_addr_cmp(addr, &group)) return ERR_OK;
    if (action == NETIF_ADD_MAC_FILTER) adds++;
    else {
        assert(action == NETIF_DEL_MAC_FILTER);
        removes++;
    }
    return reject_filter ? ERR_IF : ERR_OK;
}

static err_t transmit(struct netif *netif, struct pbuf *p)
{
    // Ignore reports for the automatic solicited-node group and pool fillers.
    uint8_t frame[86];
    assert(netif == &lan);
    assert(pbuf_copy_partial(p, frame, sizeof(frame), 0) == sizeof(frame));
    if (memcmp(frame + 70, group.addr, 16)) return ERR_OK;
    static const uint8_t mac[] = {0x33, 0x33, 0, 0, 0x12, 0x34};
    static const uint8_t alert[] = {58, 0, 5, 2, 0, 0};
    assert(p->tot_len == sizeof(frame) && !memcmp(frame, mac, sizeof(mac)));
    assert(frame[12] == 0x86 && frame[13] == 0xdd && frame[20] == 0 && frame[21] == 1);
    assert(!memcmp(frame + 54, alert, sizeof(alert)));
    if (!netif_is_link_up(netif)) {
        blocked++;
        return ERR_IF;
    }
    if (frame[62] == ICMP6_TYPE_MLR) reports++;
    else {
        assert(frame[62] == ICMP6_TYPE_MLD);
        done++;
    }
    return ERR_OK;
}

static err_t setup(struct netif *netif)
{
    netif->name[0] = 'e';
    netif->name[1] = 't';
    netif->mtu = 1500;
    netif->hwaddr_len = 6;
    netif->hwaddr[0] = 2;
    netif->flags = NETIF_FLAG_ETHERNET | NETIF_FLAG_MLD6;
    netif->output_ip6 = ethip6_output;
    netif->linkoutput = transmit;
    netif->mld_mac_filter = filter;
    return ERR_OK;
}

static void receive(void *arg, struct udp_pcb *pcb, struct pbuf *p, const ip_addr_t *addr, u16_t port)
{
    (void)arg;
    (void)pcb;
    (void)addr;
    assert(port == 1234 && p->tot_len == 1 && pbuf_get_at(p, 0) == 42);
    delivered++;
    pbuf_free(p);
}

static void inject(bool accepted)
{
    // Inject a datagram already handed to lwIP, even across a carrier edge.
    uint8_t frame[63] = {0x33, 0x33, 0, 0, 0x12, 0x34, 2, 0, 0, 0, 0, 1, 0x86, 0xdd,
                         0x60, 0, 0, 0, 0, 9, 17, 8,
                         [54] = 4, 210, 4, 211, 0, 9, 0, 0, 42};
    ip6_addr_t src;
    assert(ip6addr_aton("fd00::1", &src));
    memcpy(frame + 22, src.addr, 16);
    memcpy(frame + 38, group.addr, 16);
    struct pbuf *p = pbuf_alloc(PBUF_RAW, sizeof(frame), PBUF_RAM);
    assert(p && pbuf_take(p, frame, sizeof(frame)) == ERR_OK);
    assert(pbuf_remove_header(p, 54) == 0);
    uint16_t sum = ip6_chksum_pseudo(p, 17, 9, &src, &group);
    assert(sum && pbuf_add_header(p, 54) == 0);
    memcpy(frame + 60, &sum, 2);
    assert(pbuf_take(p, frame, sizeof(frame)) == ERR_OK);
    unsigned before = delivered;
    assert(ethernet_input(p, &lan) == ERR_OK);
    assert(delivered == before + accepted);
}

int main(void)
{
    lwip_init();
    assert(ip6addr_aton("ff05::1234", &group));
    assert(netif_add_noaddr(&lan, NULL, setup, ethernet_input) == &lan);
    ip6_addr_t local;
    assert(ip6addr_aton("fe80::a", &local));
    ip6_addr_assign_zone(&local, IP6_UNICAST, &lan);
    netif_ip6_addr_set(&lan, 0, &local);
    netif_ip6_addr_set_state(&lan, 0, IP6_ADDR_PREFERRED);
    netif_set_link_up(&lan);
    netif_set_up(&lan);
    struct udp_pcb *pcb = udp_new_ip_type(IPADDR_TYPE_V6);
    assert(pcb && udp_bind(pcb, IP6_ADDR_ANY, 1235) == ERR_OK);
    udp_recv(pcb, receive, NULL);

    inject(false);
    assert(mld6_leavegroup_netif(&lan, &group) == ERR_VAL);
    assert(mld6_joingroup_netif(&lan, &group) == ERR_OK);
    assert(mld6_joingroup_netif(&lan, &group) == ERR_OK);
    assert(mld6_lookfor_group(&lan, &group)->use == 2 && adds == 1 && reports == 1);
    assert(mld6_leavegroup_netif(&lan, &group) == ERR_OK);
    assert(mld6_lookfor_group(&lan, &group)->use == 1 && !removes && !done);
    inject(true);
    assert(mld6_leavegroup_netif(&lan, &group) == ERR_OK);
    assert(!mld6_lookfor_group(&lan, &group) && removes == 1 && done == 1);
    inject(false);
    puts("PASS  Ethernet MLD duplicate joins share one filter and remain visible until final leave");

    // Driver rejections do not propagate through these MLD API calls.
    reject_filter = true;
    netif_set_link_down(&lan);
    assert(mld6_joingroup_netif(&lan, &group) == ERR_OK);
    assert(adds == 2 && blocked == 1 && reports == 1);
    inject(true);
    netif_set_link_up(&lan);
    for (unsigned i = 0; i < 10; i++) mld6_tmr();
    assert(reports == 2 && adds == 2);
    netif_set_link_down(&lan);
    assert(mld6_lookfor_group(&lan, &group)->use == 1);
    inject(true); // Already queued frames can still reach UDP after link down.
    assert(mld6_leavegroup_netif(&lan, &group) == ERR_OK);
    assert(removes == 2 && blocked == 2 && done == 1);
    inject(false);
    netif_set_link_up(&lan);
    for (unsigned i = 0; i < 10; i++) mld6_tmr();
    assert(reports == 2 && done == 1);
    puts("PASS  link loss and filter rejection can leave local MLD state ahead of Ethernet reports");

    reject_filter = false;
    ip6_addr_t extra[MEMP_NUM_MLD6_GROUP];
    unsigned n = 0;
    for (; n < MEMP_NUM_MLD6_GROUP; n++) {
        assert(ip6addr_aton("ff05::100", &extra[n]));
        extra[n].addr[3] = lwip_htonl(0x100 + n);
        err_t result = mld6_joingroup_netif(&lan, &extra[n]);
        if (result == ERR_MEM) break;
        assert(result == ERR_OK);
    }
    assert(n && mld6_joingroup_netif(&lan, &group) == ERR_MEM);
    assert(!mld6_lookfor_group(&lan, &group) && adds == 2 && reports == 2);
    inject(false);
    assert(mld6_leavegroup_netif(&lan, &extra[--n]) == ERR_OK);
    assert(mld6_joingroup_netif(&lan, &group) == ERR_OK);
    inject(true);
    netif_remove(&lan);
    assert(!mld6_lookfor_group(&lan, &group) && removes == 3);
    udp_remove(pcb);
    puts("PASS  lwIP MLD pool exhaustion, retry and netif removal");
    return 0;
}
