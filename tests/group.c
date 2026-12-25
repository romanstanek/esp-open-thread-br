// Real IP ingress and Ethernet egress. Stub the OT primary and TX queue.
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "group.h"
#include "group_tx.h"
#include "forward.h"
#include "policy.h"
#include "mld.h"
#include "lwip/ethip6.h"
#include "lwip/init.h"
#include "lwip/ip6.h"
#include "lwip/mld6.h"
#include "lwip_default_hooks.h"

static struct netif lan, mesh;
static uint32_t now = 500;
static unsigned wired;
#ifdef GROUP_NEXUS
static unsigned notifications;
#endif
#ifndef GROUP_STACK
static unsigned primary = 1, seq, queued;
#endif
static uint8_t expected[56];
#ifdef GROUP_NEXUS
static uint8_t group[16] = {0xff, 0x35, 0, 64, 0xfd, 1, [14] = 0x12, 0x34};
#else
static const uint8_t group[16] = {0xff, 0x35, 0, 64, 0xfd, 1, [14] = 0x12, 0x34};
#endif

u32_t sys_now(void) { return now; }
unsigned lwip_port_rand(void) { return 42; }
#ifndef GROUP_STACK
unsigned lab_btmf_primary(void) { return primary; }
unsigned lab_group_sent(void) { return 0; }
unsigned lab_group_dropped(void) { return 0; }

bool lab_group_enqueue(unsigned token, const uint8_t *bytes, size_t len, uint64_t time)
{
    assert(token && token == lab_group_token() && time == now);
    assert(len == sizeof(expected) && !memcmp(bytes, expected, len));
    queued++;
    return true;
}

#endif

static err_t output(struct netif *net, struct pbuf *p)
{
    if (pbuf_get_at(p, 20) != 17) return ERR_OK;
    assert(net == &lan);
#ifdef GROUP_NEXUS
    if (pbuf_get_at(p, 56) == (61631 >> 8) && pbuf_get_at(p, 57) == (61631 & 255)) {
        // Ethernet + IPv6 + UDP + CoAP header and variable token.
        uint8_t bytes[128];
        assert(p->tot_len <= sizeof(bytes) && p->tot_len >= 66);
        assert(pbuf_copy_partial(p, bytes, p->tot_len, 0) == p->tot_len);
        assert(bytes[21] == 1 && bytes[38] == 0xff && bytes[39] == 0x32);
        assert((bytes[62] & 0xf0) == 0x50 && bytes[63] == 2);
        unsigned offset = 66 + (bytes[62] & 15);
        const uint8_t path[] = {0xb1, 'b', 3, 'b', 'm', 'r', 0xff, 14, 16};
        const uint8_t timeout[] = {11, 4, 0, 0, 1, 44};
        assert(p->tot_len == offset + sizeof(path) + 16 + sizeof(timeout));
        assert(!memcmp(bytes + offset, path, sizeof(path)));
        assert(!memcmp(bytes + offset + sizeof(path), group, 16));
        assert(!memcmp(bytes + p->tot_len - sizeof(timeout), timeout, sizeof(timeout)));
        if (getenv("OPENBR_BMLR_FIXTURE")) {
            printf("bmlr_frame ");
            for (unsigned i = 0; i < p->tot_len; i++) printf("%02x", bytes[i]);
            puts("");
        }
        notifications++;
        return ERR_OK;
    }
#endif
    uint8_t bytes[14 + sizeof(expected)];
    assert(p->tot_len == sizeof(bytes) && pbuf_copy_partial(p, bytes, sizeof(bytes), 0) == sizeof(bytes));
    assert(!memcmp(bytes, "\x33\x33\x00\x00\x12\x34", 6));
    assert(bytes[12] == 0x86 && bytes[13] == 0xdd);
    assert(!memcmp(bytes + 14, expected, sizeof(expected)));
    wired++;
    return ERR_OK;
}

static err_t setup(struct netif *n)
{
    n->name[0] = 'e';
    n->name[1] = 'n';
    n->hwaddr_len = 6;
    n->mtu = 1280;
    n->output_ip6 = ethip6_output;
    n->linkoutput = output;
    n->flags |= NETIF_FLAG_MLD6;
    return ERR_OK;
}

#ifndef GROUP_STACK
static void view(bool live, bool member)
{
    struct thread_listeners_entry entry = {.ttl_ms = 30000};
    memcpy(entry.group, group, 16);
    uint8_t frame[LISTENER_SNAPSHOT_MAX_LEN];
    size_t len;
    assert(listener_snapshot_encode(frame, sizeof(frame), ++seq, now,
                                    live ? LISTENER_SNAPSHOT_FLAG_AUTHORITATIVE : 0,
                                    &entry, member, &len) == LISTENER_SNAPSHOT_OK);
    assert(lab_mld_post(lab_mld_session(), frame, len));
}

#endif

static struct lab_group_request command(int action, unsigned port)
{
    struct lab_group_request s = {.action = action, .port = port};
    memcpy(s.address, group, 16);
    lab_group_control(&s);
    return s;
}

static void report(unsigned type, unsigned src)
{
    uint8_t b[72] = {0x60, [5] = 32, [7] = 1, [8] = 0xfe, 0x80, [23] = src,
                     [40] = 58, 0, 5, 2, 0, 0, 1, 0, type};
    memcpy(b + 56, group, 16);
    if (type == 131) memcpy(b + 24, group, 16);
    else b[24] = 0xff, b[25] = b[39] = 2;
    uint16_t sum = mld_icmpv6_checksum(b + 8, b + 24, b + 48, 24);
    b[50] = sum >> 8;
    b[51] = sum;
    struct pbuf *p = pbuf_alloc(PBUF_RAW, sizeof(b), PBUF_RAM);
    assert(p && pbuf_take(p, b, sizeof(b)) == ERR_OK);
    assert(ip6_input(p, &lan) == ERR_OK);
}

static void inject_from(struct netif *in, unsigned id, unsigned hop, unsigned port, bool bad,
                        const uint8_t source[16])
{
    uint8_t b[56] = {0x60, [5] = 16, 17, hop, [40] = 0xc0, 1, port >> 8, port & 255,
                     [45] = 16, [55] = id};
    memcpy(b + 8, source, 16);
    memcpy(b + 24, group, 16);
    uint16_t sum = mcast_ipv6_checksum(b + 8, b + 24, 17, b + 40, 16);
    b[46] = sum >> 8;
    b[47] = sum ^ bad;
    memcpy(expected, b, sizeof(b));
    expected[7]--;
    struct pbuf *p = pbuf_alloc(PBUF_RAW, 43, PBUF_RAM);
    struct pbuf *tail = pbuf_alloc(PBUF_RAW, 13, PBUF_RAM);
    assert(p && tail);
    pbuf_cat(p, tail);
    assert(pbuf_take(p, b, sizeof(b)) == ERR_OK);
#ifdef GROUP_STACK
    assert(ip6_input(p, in) == ERR_OK);
#else
    assert(!lwip_hook_ip6_input(p, in));
    uint8_t retained[56];
    assert(pbuf_copy_partial(p, retained, 56, 0) == 56 && !memcmp(b, retained, 56));
    assert(pbuf_free(p) == 2);
#endif
}

static void inject(struct netif *in, unsigned id, unsigned hop, unsigned port, bool bad, bool spoof)
{
    uint8_t peer[16] = {[15] = 3};
    memcpy(peer, thread_prefix, 8);
    inject_from(in, id, hop, port, bad, (in == &lan) != spoof ? ethernet_host : peer);
}

static void initialize(void)
{
    lwip_init();
    for (unsigned i = 0; i < 2; i++) {
        struct netif *n = i ? &mesh : &lan;
        assert(netif_add_noaddr(n, NULL, setup, ip6_input) == n);
#ifdef GROUP_NEXUS
        n->hwaddr[0] = 2;
        n->hwaddr[5] = i + 1;
#endif
        ip6_addr_t ll;
        assert(ip6addr_aton(i ? "fe80::b" : "fe80::a", &ll));
        ip6_addr_assign_zone(&ll, IP6_UNICAST, n);
        netif_ip6_addr_set(n, 0, &ll);
        netif_ip6_addr_set_state(n, 0, IP6_ADDR_PREFERRED);
        netif_set_up(n);
        netif_set_link_up(n);
    }
    lab_bind(&lan, &mesh);
    lab_enable();
    struct lab_mld_snapshot m = {.action = LAB_MLD_START};
    lab_mld_control(&m);
}

static struct lab_group_request auto_grant(const uint8_t host[16])
{
    struct lab_group_request s = {.action = GROUP_ON, .port = 5540, .automatic = true};
    memcpy(s.address, group, 16);
    memcpy(s.host, host, 16);
    lab_group_control(&s);
    return s;
}

#ifndef GROUP_NEXUS
static void manual_host_conflict(struct netif *n, unsigned id)
{
    ip6_addr_t own = {0};
    memcpy(own.addr, ethernet_host, 16);
    assert(!command(GROUP_OFF, 0).active);
    netif_ip6_addr_set(n, 1, &own);
    netif_ip6_addr_set_state(n, 1, IP6_ADDR_PREFERRED);
    struct lab_group_request blocked = command(GROUP_ON, 5540);
    assert(!blocked.active && !blocked.joined && !lab_group_token());
    netif_ip6_addr_set_state(n, 1, IP6_ADDR_INVALID);

    struct lab_group_request armed = command(GROUP_ON, 5540);
    assert(armed.joined && lab_group_token());
    inject(&lan, id, 64, 5540, false, false);
    assert(command(GROUP_STATUS, 0).queued == armed.queued + 1);
    // No ingress or status poll can observe this transient acquisition.
    netif_ip6_addr_set_state(n, 1, IP6_ADDR_PREFERRED);
    netif_ip6_addr_set_state(n, 1, IP6_ADDR_INVALID);
    assert(!lab_group_token());
}
#endif

#ifndef GROUP_STACK
static unsigned standby;
unsigned lab_btmf_standby(void) { return standby; }

static struct lab_group_request request_standby(const uint8_t host[16], unsigned expected_primary)
{
    struct lab_group_request s = {.action = GROUP_STANDBY, .port = 5540, .automatic = true};
    s.expected_primary = expected_primary;
    memcpy(s.address, group, 16);
    memcpy(s.host, host, 16);
    lab_group_control(&s);
    return s;
}

static void check_standby(bool pending)
{
    struct lab_group_request s = command(GROUP_STATUS, 0);
    assert(s.pending == pending && !s.active && !s.joined && !lab_group_token());
}

static void standby_groups(void)
{
    const uint8_t host[16] = {0xfd, 0x21, [15] = 42};
    unsigned session = lab_generation(), before = queued;
    lab_auto_routes(session, host, thread_prefix);
    assert(!request_standby(host, standby).pending); // still primary
    primary = 0;
    assert(!request_standby(host, standby).pending); // no next-primary token
    standby = 7;
    assert(!request_standby(host, 0).pending);
    assert(!request_standby(host, standby - 2).pending); // stale CLI request
    assert(!command(GROUP_STANDBY, 5540).pending); // manual request
    assert(!request_standby(ethernet_host, standby).pending);
    lab_auto_routes(session, NULL, NULL);
    assert(!request_standby(host, standby).pending);
    lab_auto_routes(session, host, thread_prefix);
    struct lab_mld_snapshot m = {.action = LAB_MLD_STOP};
    lab_mld_control(&m);
    assert(!m.active && !request_standby(host, standby).pending);
    m.action = LAB_MLD_START;
    lab_mld_control(&m);
    assert(m.active);
    assert(request_standby(host, standby).pending);
    check_standby(true);
    inject_from(&lan, 30, 64, 5540, false, host);
    assert(queued == before);

    // A capture queued before promotion cannot authorize traffic from the new primary.
    now += 299000;
    view(true, true);
    primary = standby;
    standby = 0;
    check_standby(true);
    view(true, false);
    check_standby(true);
    inject_from(&lan, 31, 64, 5540, false, host);
    assert(queued == before);
    view(true, true);
    struct lab_group_request s = command(GROUP_STATUS, 0);
    assert(s.active && s.joined && !s.pending && s.automatic && !memcmp(s.host, host, 16));
    now += 999;
    inject_from(&lan, 32, 64, 5540, false, host);
    assert(queued == before + 1);
    unsigned previous_grant = lab_group_token();
    view(true, false);
    s = command(GROUP_STATUS, 0);
    assert(s.active && !s.joined && !s.pending);
    view(true, true);
    assert(command(GROUP_STATUS, 0).joined);
    assert(lab_group_token() && lab_group_token() != previous_grant);
    now++;
    assert(!lab_group_token()); // The OT queue must reject it before the next TCP/IP poll.
    inject_from(&lan, 33, 64, 5540, false, host);
    assert(queued == before + 1);
    check_standby(false);

    // Each cancellation must survive promotion and a new authoritative listener report.
    enum { EXPIRE, OFF, STOP, RENUMBER, MISSED, WRONG_PRIMARY, LOCAL_LAN, LOCAL_MESH };
    for (unsigned reason = EXPIRE; reason <= LOCAL_MESH; reason++) {
        standby = primary + 2;
        primary = 0;
        assert(request_standby(host, standby).pending);
        switch (reason) {
        case EXPIRE:
            now += 299999;
            check_standby(true);
            now++;
            break;
        case OFF:
            assert(!command(GROUP_OFF, 0).pending);
            break;
        case STOP:
            m.action = LAB_MLD_STOP;
            lab_mld_control(&m);
            assert(!m.active);
            m.action = LAB_MLD_START;
            lab_mld_control(&m);
            assert(m.active);
            break;
        case RENUMBER:
            lab_auto_routes(session, ethernet_host, thread_prefix);
            lab_auto_routes(session, host, thread_prefix);
            break;
        case MISSED:
            standby += 2; // the reserved primary epoch already came and went
            break;
        case LOCAL_LAN:
        case LOCAL_MESH: {
            struct netif *n = reason == LOCAL_LAN ? &lan : &mesh;
            ip6_addr_t source = {0}, other = {0};
            memcpy(source.addr, host, 16);
            other = source;
            ((uint8_t *)other.addr)[15]++;
            netif_ip6_addr_set(n, 1, &other);
            netif_ip6_addr_set_state(n, 1, IP6_ADDR_PREFERRED);
            check_standby(true);
            // Both state transitions occur before the next poll.
            netif_ip6_addr_set_state(n, 1, IP6_ADDR_INVALID);
            netif_ip6_addr_set(n, 1, &source);
            netif_ip6_addr_set_state(n, 1, IP6_ADDR_DEPRECATED);
            netif_ip6_addr_set_state(n, 1, IP6_ADDR_INVALID);
            break;
        }
        case WRONG_PRIMARY:
            primary = standby + 2;
            standby = 0;
            break;
        }
        check_standby(false);
        if (!primary) primary = standby;
        standby = 0;
        lab_mld_service(NULL);
        view(true, true);
        check_standby(false);
        inject_from(&lan, 40 + reason, 64, 5540, false, host);
        assert(queued == before + 1);
    }
    // An explicit fresh reservation can still take over after cancellation.
    standby = primary + 2;
    primary = 0;
    assert(request_standby(host, standby).pending);
    primary = standby;
    standby = 0;
    lab_mld_service(NULL);
    view(true, true);
    assert(command(GROUP_STATUS, 0).joined && lab_group_token());
    inject_from(&lan, 50, 64, 5540, false, host);
    assert(queued == before + 2);
    assert(!command(GROUP_OFF, 0).active);
    puts("PASS  transient local source ownership cancels active and standby grants on either interface");
    puts("PASS  standby requires the next primary and fresh MLR, with one five-minute deadline");
}

static void automatic_groups(void)
{
    const uint8_t host[16] = {0xfd, 0x21, [15] = 42};
    const uint8_t other[16] = {0xfd, 0x21, [15] = 43};
    const uint8_t global[16] = {0x20, 1, 0x0d, 0xb8, [15] = 42};
    const uint8_t anycast[16] = {0xfd, 0x21};
    const uint8_t linklocal[16] = {0xfe, 0x80, [15] = 42};
    unsigned session = lab_generation(), before = queued, frames = wired;
    lab_disable();
    lab_begin_auto();
    lab_enable();
    struct lab_mld_snapshot m = {.action = LAB_MLD_START};
    lab_mld_control(&m);
    assert(m.active);
    view(true, true);
    assert(!auto_grant(host).active && !command(GROUP_ON, 5540).active);
    lab_auto_routes(session, linklocal, thread_prefix);
    assert(!auto_grant(linklocal).active);
    lab_auto_routes(session, host, thread_prefix);
    assert(!command(GROUP_ON, 5540).active);
    assert(!auto_grant(anycast).active && !auto_grant(ethernet_host).active);
    ip6_addr_t own = {0};
    memcpy(own.addr, host, 16);
    netif_ip6_addr_set(&lan, 1, &own);
    netif_ip6_addr_set_state(&lan, 1, IP6_ADDR_PREFERRED);
    assert(!auto_grant(host).active);
    netif_ip6_addr_set_state(&lan, 1, IP6_ADDR_INVALID);

    struct lab_group_request s = auto_grant(host);
    assert(s.active && s.joined && s.automatic && !memcmp(s.host, host, 16));
    unsigned token = lab_group_token();
    assert(token);
    lab_auto_routes(session, host, thread_prefix);
    assert(lab_group_token() == token);
    inject_from(&lan, 20, 64, 5540, false, host);
    inject_from(&lan, 21, 64, 5540, false, other);
    inject_from(&lan, 22, 64, 5541, false, host);
    inject_from(&lan, 27, 1, 5540, false, host);
    struct lab_group_request trial = command(GROUP_STATUS, 0);
    assert(trial.queued == s.queued + 1 && trial.rejected == s.rejected + 3);
    assert(trial.errors == s.errors && trial.ethernet == s.ethernet);
    report(131, 2);
    inject(&mesh, 23, 64, 5540, false, false);
    assert(queued == before + 1 && wired == frames);
    view(true, false);
    inject_from(&lan, 24, 64, 5540, false, host);
    assert(queued == before + 1 && !command(GROUP_STATUS, 0).joined);
    unsigned replacement = lab_group_token();
    assert(replacement && replacement != token);
    view(true, true);
    assert(command(GROUP_STATUS, 0).joined && lab_group_token() == replacement);
    view(true, true);
    assert(command(GROUP_STATUS, 0).joined && lab_group_token() == replacement);
    puts("PASS  listener withdrawal invalidates queued multicast while renewal keeps the grant");
    netif_ip6_addr_set_state(&lan, 1, IP6_ADDR_PREFERRED);
    inject_from(&lan, 26, 64, 5540, false, host);
    assert(queued == before + 1 && !lab_group_token());
    netif_ip6_addr_set_state(&lan, 1, IP6_ADDR_INVALID);
    assert(auto_grant(host).joined);

    ip6_addr_t unrelated = {0};
    memcpy(unrelated.addr, other, 16);
    for (unsigned i = 0; i < 2; ++i) {
        struct netif *n = i ? &mesh : &lan;
        unsigned active = lab_group_token();
        netif_ip6_addr_set(n, 1, &unrelated);
        netif_ip6_addr_set_state(n, 1, IP6_ADDR_PREFERRED);
        assert(active && lab_group_token() == active);
        // Replace a valid address in place, then undo the change before
        // any ingress or status call could run group_sync.
        netif_ip6_addr_set(n, 1, &own);
        netif_ip6_addr_set(n, 1, &unrelated);
        assert(!lab_group_token());
        inject_from(&lan, 60 + i, 64, 5540, false, host);
        assert(queued == before + 1 && !command(GROUP_STATUS, 0).active);
        netif_ip6_addr_set_state(n, 1, IP6_ADDR_INVALID);
        assert(auto_grant(host).joined && lab_group_token() != active);
    }

    lab_auto_routes(session, global, thread_prefix);
    lab_auto_routes(session, host, thread_prefix);
    assert(!lab_group_token() && !command(GROUP_STATUS, 0).active);
    lab_auto_routes(session, global, thread_prefix);
    assert(auto_grant(global).joined);
    inject_from(&lan, 25, 64, 5540, false, global);
    assert(queued == before + 2);
    lab_auto_routes(session, NULL, NULL);
    assert(!lab_group_token() && !command(GROUP_STATUS, 0).joined);
    lab_auto_routes(session, global, thread_prefix);
    assert(!lab_group_token() && auto_grant(global).joined);
    primary += 2;
    assert(!lab_group_token() && !command(GROUP_STATUS, 0).active);
    puts("PASS  automatic multicast pins one wired source, requires MLR and fences route or primary changes");
}

int main(void)
{
    initialize();
    assert(!command(GROUP_ON, 5540).active);
    view(true, true);
    assert(!auto_grant(ethernet_host).active);
    assert(!command(GROUP_ON, 5353).active);
    assert(!command(GROUP_ON, 61631).active);
    report(131, 2);
    assert(command(GROUP_ON, 5540).joined);
    inject(&lan, 1, 64, 5540, false, false);
    inject(&lan, 1, 62, 5540, false, false);
    inject(&mesh, 2, 64, 5540, false, false);
    report(131, 10);
    inject(&mesh, 3, 64, 5540, false, false);
    assert(queued == 1 && !wired);
    report(131, 2);
    inject(&mesh, 4, 2, 5540, false, false);
    assert(wired == 1);
    puts("PASS  scoped UDP preserves ingress and reaches the Thread queue and Ethernet MAC with one hop removed");

    inject(&mesh, 5, 1, 5540, false, false);
    inject(&mesh, 6, 2, 5540, false, true);
    inject(&lan, 7, 3, 5540, true, false);
    inject(&lan, 8, 3, 5540, false, true);
    inject(&lan, 9, 3, 5541, false, false);
    report(132, 2);
    inject(&mesh, 10, 2, 5540, false, false);
    view(true, false);
    inject(&lan, 11, 2, 5540, false, false);
    assert(!command(GROUP_STATUS, 0).joined && queued == 1 && wired == 1);
    puts("PASS  leaves, missing listeners, duplicates, spoofed sources, port, checksum and hop checks");

    view(false, false);
    view(true, true);
    assert(!command(GROUP_STATUS, 0).active);
    assert(command(GROUP_ON, 5540).joined);
    unsigned old = lab_group_token();
    primary += 2;
    assert(!lab_group_token() && !command(GROUP_ON, 5540).active);
    view(true, true);
    assert(command(GROUP_ON, 5540).joined && lab_group_token() != old);
    now += LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS + 1;
    inject(&lan, 12, 2, 5540, false, false);
    assert(!command(GROUP_STATUS, 0).active && queued == 1);
    view(true, true);
    assert(command(GROUP_ON, 5540).joined);
    unsigned current = lab_group_token();
    assert(current);
    now += LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS;
    view(true, true);
    assert(command(GROUP_STATUS, 0).joined && lab_group_token() == current);
    now += LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS;
    assert(lab_group_token() == current);
    now++;
    assert(!lab_group_token()); // OT drain can run before the next TCP/IP poll.
    view(true, true);
    assert(!command(GROUP_STATUS, 0).active && !lab_group_token());
    // A delayed capture must not restart the five-second clock at receipt.
    view(true, true);
    now += 4000;
    assert(command(GROUP_ON, 5540).joined && lab_group_token() != current);
    now += LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS - 4000;
    assert(lab_group_token());
    now++;
    assert(!lab_group_token());
    view(true, true);
    assert(command(GROUP_ON, 5540).joined);
    puts("PASS  timely listener refresh preserves the grant and expired monitoring requires explicit rearm");
    manual_host_conflict(&lan, 14);
    manual_host_conflict(&mesh, 15);
    assert(!command(GROUP_STATUS, 0).active && command(GROUP_ON, 5540).joined);
    puts("PASS  manual wired host must remain remote on both interfaces");
    lab_link_down();
    assert(!lab_group_token() && !command(GROUP_STATUS, 0).joined);
    puts("PASS  group grant revoked on superseded loss marker, primary change, silence and link loss");
    automatic_groups();
    standby_groups();
}

#else
#include "lwip/tcpip.h"
#include "btmf.h"
#include "bbr_observer.h"
#include <openthread/tasklet.h>
#include <openthread/thread.h>

#ifdef GROUP_NEXUS
static struct { tcpip_callback_fn fn; void *arg; } jobs[12];
static unsigned count;
err_t tcpip_try_callback(tcpip_callback_fn fn, void *arg)
{
    assert(count < 12);
    jobs[count].fn = fn;
    jobs[count++].arg = arg;
    return ERR_OK;
}
static void pump(void)
{
    for (unsigned i = 0; i < count; i++) jobs[i].fn(jobs[i].arg);
    count = 0;
}

void mlr_start(otInstance *instance)
{
    initialize();
    assert(lab_btmf_start(instance, &lan));
    pump();
}

void mlr_step(otInstance *instance, uint32_t elapsed)
{
    static struct bbr_producer producer;
    now += elapsed;
    pump();
    lab_btmf_poll(instance, true);
    lab_group_drain(instance);
    pump();
    if (now % 1000 == 0) {
        uint8_t frame[LISTENER_SNAPSHOT_MAX_LEN];
        size_t len;
        assert(bbr_capture(&producer, instance, true, otBackboneRouterGetState(instance),
                           now, frame, sizeof(frame), &len) == LISTENER_SNAPSHOT_OK);
        assert(lab_mld_post(lab_mld_session(), frame, len));
        lab_mld_service(NULL);
    }
}
void mlr_wired(bool join) { report(join ? 131 : 132, 2); }
unsigned mlr_frames(void) { return wired; }
void mlr_input(const uint8_t *bytes)
{
    struct pbuf *p = pbuf_alloc(PBUF_LINK, sizeof(expected), PBUF_RAM);
    memcpy(expected, bytes, sizeof(expected));
    expected[7]--;
    assert(p && pbuf_take(p, bytes, sizeof(expected)) == ERR_OK);
    assert(ip6_input(p, &mesh) == ERR_OK);
}
void mlr_withdraw(otInstance *instance)
{
    inject(&lan, 5, 64, 5540, false, false);
    unsigned dropped = lab_group_dropped();
    lab_btmf_stop(instance);
    lab_group_drain(instance);
    assert(lab_group_dropped() == dropped + 1);
    pump();
    assert(!command(GROUP_STATUS, 0).active);
}
// Install simulated automatic prefixes only while the firmware adapter
// is stopped. The independent routing-worker tests cover qualification.
void mlr_auto_start(const uint8_t host[16])
{
    assert(!lab_btmf_busy());
    lab_disable();
    lab_begin_auto();
    lab_auto_routes(lab_generation(), host, thread_prefix);
    lab_enable();
    struct lab_mld_snapshot m = {.action = LAB_MLD_START};
    lab_mld_control(&m);
    assert(m.active && lab_auto_ready());
}

// Observe the worker without a GROUP_STATUS request, which itself services MLD.
bool mlr_joined(void)
{
    ip6_addr_t destination = {0};
    memcpy(destination.addr, group, 16);
    ip6_addr_assign_zone(&destination, IP6_MULTICAST, &lan);
    bool member = mld6_lookfor_group(&lan, &destination) != NULL;
    assert(member == (lab_group_token() != 0));
    return member;
}

void mlr_standby(otInstance *instance, const uint8_t host[16])
{
    struct lab_group_request request = {.action = GROUP_STANDBY, .port = 5540, .automatic = true};
    memcpy(request.address, group, 16);
    memcpy(request.host, host, 16);
    request.expected_primary = lab_group_preflight(instance, group);
    assert(request.expected_primary);
    lab_group_control(&request);
    assert(request.pending && !request.active && !request.joined && !lab_group_token());
    unsigned sent = lab_group_sent();
    inject_from(&lan, 98, 64, 5540, false, host);
    lab_group_drain(instance);
    assert(lab_group_sent() == sent);
}

unsigned mlr_queue_before_deadline(const uint8_t host[16])
{
    struct lab_group_request before = command(GROUP_STATUS, 0);
    assert(before.active && before.joined && lab_group_token());
    inject_from(&lan, 97, 64, 5540, false, host);
    assert(command(GROUP_STATUS, 0).queued == before.queued + 1);
    return lab_group_dropped();
}

bool mlr_expired(unsigned drops)
{
    assert(!lab_group_token() && lab_group_dropped() == drops + 1);
    struct lab_group_request after = command(GROUP_STATUS, 0);
    return !after.pending && !after.active && !after.joined;
}

void mlr_auto_arm(const uint8_t host[16])
{
    assert(!command(GROUP_ON, 5540).active);
    assert(auto_grant(host).joined);
}

// Feed the same six cases as tools/group_trial.py into the actual lwIP hook.
void mlr_trial(otInstance *instance, const uint8_t host[16], unsigned i)
{
    static struct lab_group_request initial;
    if (i == 0) {
        initial = (struct lab_group_request){.action = GROUP_ON, .automatic = true, .port = 49170};
        memcpy(initial.address, group, 16);
        memcpy(initial.host, host, 16);
        lab_group_control(&initial);
        assert(initial.active && initial.joined);
    }
    uint8_t b[71] = {0x60, [5] = 31, 17, i == 3 ? 1 : 8,
                     [40] = 0xc0, 20, 0xc0, i == 2 ? 19 : 18, [45] = 31};
    memcpy(b + 8, host, 16);
    if (i == 1) b[23] ^= 1;
    memcpy(b + 24, group, 16);
    if (i == 4) {
        b[25] = 0x12;
        memset(b + 26, 0, 10);
    }
    memcpy(b + 48, "OBR1-1234567890abcdef-0", 23);
    b[70] += i;
    uint16_t sum = mcast_ipv6_checksum(b + 8, b + 24, 17, b + 40, 31);
    b[46] = sum >> 8;
    b[47] = sum;
    struct pbuf *p = pbuf_alloc(PBUF_RAW, sizeof(b), PBUF_RAM);
    assert(p && pbuf_take(p, b, sizeof(b)) == ERR_OK);
    assert(ip6_input(p, &lan) == ERR_OK);
    lab_group_drain(instance);
    struct lab_group_request after = command(GROUP_STATUS, 0);
    unsigned allowed = 1 + (i == 5);
    assert(after.active && after.joined && after.queued == initial.queued + allowed &&
           after.sent == initial.sent + allowed && after.rejected == initial.rejected + (i < 3 ? i : 3) &&
           after.dropped == initial.dropped && after.ethernet == initial.ethernet && after.errors == initial.errors);
}

void mlr_auto_send(otInstance *instance, const uint8_t host[16], unsigned id, bool renumber)
{
    unsigned drops = lab_group_dropped();
    unsigned sent = lab_group_sent();
    uint8_t other[16];
    memcpy(other, host, 16);
    other[15] ^= 1;
    inject_from(&lan, 99, 64, 5540, false, other);
    inject_from(&lan, id, 64, 5540, false, host);
    if (renumber) {
        const uint8_t replacement[8] = {0xfd, 0x77};
        lab_auto_routes(lab_generation(), host, replacement);
        lab_auto_routes(lab_generation(), host, thread_prefix);
        assert(!lab_group_token() && !lab_btmf_primary());
    }
    lab_group_drain(instance);
    assert(lab_group_dropped() == drops + renumber && lab_group_sent() == sent + !renumber);
}

void mlr_restart(otInstance *instance)
{
    assert(lab_btmf_start(instance, &lan));
    pump();
}

void mlr_set_group(const uint8_t addr[16])
{
    assert(!netif_list && addr && addr[1] == 0x35);
    assert(mcast_validate_group(addr, MCAST_SCOPE_SITE_LOCAL) == MCAST_OK);
    memcpy(group, addr, sizeof(group));
}

void mlr_matter_start(otInstance *instance, const uint8_t host[16])
{
    // Automatic prefixes must be installed before the adapter takes ownership.
    initialize();
    mlr_auto_start(host);
    mlr_restart(instance);
}

void mlr_matter_off(void)
{
    struct lab_group_request state = command(GROUP_OFF, 0);
    assert(!state.active && !state.pending && !state.joined && !lab_group_token());
}

void mlr_regrant_queued(otInstance *instance, const uint8_t host[16], unsigned fresh_id)
{
    // Both packets have the same tuple, listener, timestamp and primary.
    // Only the grant changes. Use different payloads to avoid deduplication.
    struct lab_group_request before = command(GROUP_STATUS, 0);
    unsigned token = lab_group_token();
    assert(before.automatic && before.port == 5540 && !memcmp(before.host, host, 16));
    assert(!memcmp(before.address, group, 16) && fresh_id != 97);
    unsigned drops = mlr_queue_before_deadline(host); // payload 97, still queued
    mlr_matter_off();
    assert(auto_grant(host).joined && lab_group_token() && lab_group_token() != token);
    inject_from(&lan, fresh_id, 64, 5540, false, host);
    struct lab_group_request queued = command(GROUP_STATUS, 0);
    assert(queued.queued == before.queued + 2 && queued.sent == before.sent && queued.dropped == drops);
    lab_group_drain(instance);
    assert(lab_group_dropped() == drops + 1 && lab_group_sent() == before.sent + 1);
}

void mlr_matter_send(otInstance *instance, const uint8_t host[16], const uint8_t *data,
                     unsigned len, bool allowed)
{
    assert(data && len && len <= MCAST_MAX_PACKET_LEN - 48);
    unsigned udp = len + 8;
    uint8_t b[MCAST_MAX_PACKET_LEN] = {0x60, [4] = udp >> 8, udp, 17, 64,
                                       [40] = 0x15, 0xae, 0x15, 0xa4, udp >> 8, udp};
    memcpy(b + 8, host, 16);
    memcpy(b + 24, group, 16);
    memcpy(b + 48, data, len);
    uint16_t sum = mcast_ipv6_checksum(b + 8, b + 24, 17, b + 40, udp);
    if (!sum) sum = 0xffff;
    b[46] = sum >> 8;
    b[47] = sum;

    struct lab_group_request before = command(GROUP_STATUS, 0);
    for (unsigned copy = 0; copy < 2; ++copy) {
        struct pbuf *p = pbuf_alloc(PBUF_LINK, len + 48, PBUF_RAM);
        assert(p && pbuf_take(p, b, len + 48) == ERR_OK);
        assert(ip6_input(p, &lan) == ERR_OK);
        lab_group_drain(instance);
        struct lab_group_request after = command(GROUP_STATUS, 0);
        assert(after.sent == before.sent + allowed && after.queued == before.queued + allowed);
        assert(after.errors == before.errors && after.dropped == before.dropped);
        if (allowed) assert(after.rejected == before.rejected + copy);
    }
}

bool mlr_active(void) { return command(GROUP_STATUS, 0).active; }
void mlr_arm(void) { assert(command(GROUP_ON, 5540).active); }
bool mlr_ready(void) { return command(GROUP_STATUS, 0).joined; }
unsigned mlr_reports(void) { return notifications; }
void mlr_maximum(otInstance *instance, unsigned id)
{
    uint8_t b[1280] = {0x60, [4] = 4, 216, 17, 64, [40] = 0xc0, 1, 0x15, 0xa4, 4, 216};
    memcpy(b + 8, ethernet_host, 16);
    memcpy(b + 24, group, 16);
    for (unsigned i = 48; i < sizeof(b); i++) b[i] = (uint8_t)(i + id);
    uint16_t sum = mcast_ipv6_checksum(b + 8, b + 24, 17, b + 40, sizeof(b) - 40);
    b[46] = sum >> 8;
    b[47] = sum;
    struct pbuf *p = pbuf_alloc(PBUF_LINK, sizeof(b), PBUF_RAM);
    assert(p && pbuf_take(p, b, sizeof(b)) == ERR_OK);
    assert(ip6_input(p, &lan) == ERR_OK);
    lab_group_drain(instance);
}
void mlr_inject(otInstance *instance, unsigned id)
{
    inject(&lan, id, 64, 5540, false, false);
    lab_group_drain(instance);
}
#else
static tcpip_callback_fn pending;
err_t tcpip_try_callback(tcpip_callback_fn fn, void *arg)
{
    assert(!pending && !arg);
    pending = fn;
    return ERR_OK;
}
static void pump(otInstance *instance)
{
    for (unsigned i = 0; i < 100 && otTaskletsArePending(instance); i++)
        otTaskletsProcess(instance);
    assert(!otTaskletsArePending(instance));
    if (pending) {
        tcpip_callback_fn job = pending;
        pending = NULL;
        job(NULL);
    }
}

static void post_listeners(otInstance *instance)
{
    static struct bbr_producer producer;
    uint8_t frame[LISTENER_SNAPSHOT_MAX_LEN];
    size_t len;
    assert(bbr_capture(&producer, instance, true, otBackboneRouterGetState(instance),
                       now, frame, sizeof(frame), &len) == LISTENER_SNAPSHOT_OK);
    assert(lab_mld_post(lab_mld_session(), frame, len));
}

static void start_primary(otInstance *instance, void (*add)(const uint8_t *))
{
    assert(otThreadGetDeviceRole(instance) == OT_DEVICE_ROLE_LEADER);
    assert(lab_btmf_start(instance, &lan));
    pump(instance);
    lab_btmf_poll(instance, true);
    pump(instance);
    assert(otBackboneRouterGetState(instance) == OT_BACKBONE_ROUTER_STATE_PRIMARY);
    lab_btmf_poll(instance, true);
    pump(instance);
    assert(lab_btmf_primary());
    lab_mld_service(NULL);
    add(group);
    post_listeners(instance);
    if (!lab_automatic()) assert(command(GROUP_ON, 5540).joined);
}

void group_cycle(otInstance *instance, void (*add)(const uint8_t *), void (*remove_listener)(const uint8_t *),
                 void (*inspect)(const uint8_t *, unsigned))
{
    initialize();
    start_primary(instance, add);
    inject(&lan, 1, 64, 5540, false, false);
    lab_group_drain(instance);
    assert(lab_group_sent() == 1 && !lab_group_dropped());
    inspect(expected, 1);
    report(131, 2);
    inject(&mesh, 2, 2, 5540, false, false);
    assert(wired == 1);
    inject(&lan, 3, 64, 5540, false, false);
    lab_btmf_stop(instance);
    lab_group_drain(instance);
    assert(lab_group_sent() == 1 && lab_group_dropped() == 1);
    inspect(expected, 0);
    pump(instance);
    assert(!command(GROUP_STATUS, 0).joined);

    start_primary(instance, add);
    struct lab_group_request before = command(GROUP_STATUS, 0);
    inject(&lan, 4, 64, 5540, false, false);
    assert(command(GROUP_STATUS, 0).queued == before.queued + 1);
    // Remove only the Backbone TMF subscription. The data group, link,
    // OpenThread role and listener are still live at the worker sample.
    ip6_addr_t backbone = {0};
    uint8_t address[16] = {0xff, 0x32, 0, 64, [15] = 3};
    memcpy(address + 4, otThreadGetMeshLocalPrefix(instance)->m8, 8);
    memcpy(backbone.addr, address, 16);
    ip6_addr_assign_zone(&backbone, IP6_MULTICAST, &lan);
    assert(mld6_leavegroup_netif(&lan, &backbone) == ERR_OK);
    assert(!mld6_lookfor_group(&lan, &backbone));
    assert(lab_group_token() && command(GROUP_STATUS, 0).joined);
    lab_btmf_check_socket();
    // Another user restoring membership cannot restore the old grant.
    assert(mld6_joingroup_netif(&lan, &backbone) == ERR_OK);
    lab_btmf_poll(instance, true);
    // The scheduled TCP/IP reconciliation has not run yet.
    lab_group_drain(instance);
    assert(lab_group_sent() == before.sent && lab_group_dropped() == before.dropped + 1);
    inspect(expected, 0);
    assert(!lab_group_token());
    pump(instance);
    assert(mld6_lookfor_group(&lan, &backbone));
    assert(mld6_leavegroup_netif(&lan, &backbone) == ERR_OK);
    assert(!command(GROUP_STATUS, 0).joined);
    puts("PASS  Backbone TMF membership loss fences queued multicast before asynchronous cleanup");

    // Keep the backbone subscription but lose the data group itself.
    start_primary(instance, add);
    before = command(GROUP_STATUS, 0);
    inject(&lan, 5, 64, 5540, false, false);
    assert(command(GROUP_STATUS, 0).queued == before.queued + 1);
    ip6_addr_t data = {0};
    memcpy(data.addr, group, 16);
    ip6_addr_assign_zone(&data, IP6_MULTICAST, &lan);
    assert(mld6_leavegroup_netif(&lan, &data) == ERR_OK);
    assert(!mld6_lookfor_group(&lan, &data) && mld6_lookfor_group(&lan, &backbone));
    lab_btmf_check_socket();
    lab_group_check_membership(&lan);
    assert(mld6_joingroup_netif(&lan, &data) == ERR_OK);
    lab_btmf_poll(instance, true);
    lab_group_drain(instance);
    assert(lab_group_sent() == before.sent && lab_group_dropped() == before.dropped + 1);
    inspect(expected, 0);
    pump(instance);
    assert(lab_btmf_primary() && !lab_group_token() && !command(GROUP_STATUS, 0).active);
    assert(mld6_leavegroup_netif(&lan, &data) == ERR_OK && !mld6_lookfor_group(&lan, &data));
    assert(command(GROUP_ON, 5540).joined);
    inject(&lan, 6, 64, 5540, false, false);
    lab_group_drain(instance);
    assert(lab_group_sent() == before.sent + 1);
    inspect(expected, 1);

    // Queue just before a periodic snapshot observes the last listener
    // disappear. A new registration reaches OT before the next drain,
    // while the old datagram is still well inside its 500 ms lifetime.
    unsigned primary = lab_btmf_primary(), monitor = lab_mld_session();
    now += 950;
    before = command(GROUP_STATUS, 0);
    assert(before.active && before.joined);
    inject(&lan, 10, 64, 5540, false, false);
    remove_listener(group);
    now += 50;
    post_listeners(instance);
    struct lab_group_request empty = command(GROUP_STATUS, 0);
    assert(empty.active && !empty.joined && empty.queued == before.queued + 1);
    add(group);
    now += 100;
    lab_group_drain(instance);
    assert(lab_group_sent() == before.sent && lab_group_dropped() == before.dropped + 1);
    inspect(expected, 0);
    now += 900;
    post_listeners(instance);
    assert(command(GROUP_STATUS, 0).joined);
    assert(primary && primary == lab_btmf_primary() && monitor == lab_mld_session());
    inject(&lan, 11, 64, 5540, false, false);
    lab_group_drain(instance);
    assert(lab_group_sent() == before.sent + 1 && lab_group_dropped() == before.dropped + 1);
    inspect(expected, 1);
    puts("PASS  observed listener gap fences queued multicast before rapid re-registration and fresh MPL delivery");
    // A new snapshot is waiting, but the OT worker runs before TCP/IP
    // services it. The queued packet is only 51 ms old at drain time.
    now += LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS - 50;
    before = command(GROUP_STATUS, 0);
    assert(before.joined);
    inject(&lan, 12, 64, 5540, false, false);
    assert(command(GROUP_STATUS, 0).queued == before.queued + 1);
    now += 51;
    post_listeners(instance);
    lab_group_drain(instance);
    assert(lab_group_sent() == before.sent && lab_group_dropped() == before.dropped + 1);
    inspect(expected, 0);
    assert(!command(GROUP_STATUS, 0).active);
    assert(command(GROUP_ON, 5540).joined);
    inject(&lan, 13, 64, 5540, false, false);
    lab_group_drain(instance);
    assert(lab_group_sent() == before.sent + 1 && lab_group_dropped() == before.dropped + 1);
    inspect(expected, 1);
    puts("PASS  queued multicast expires with the snapshot and resumes after explicit rearm");
    for (unsigned i = 0; i < 2; i++) {
        before = command(GROUP_STATUS, 0);
        manual_host_conflict(i ? &mesh : &lan, 14 + i);
        lab_group_drain(instance);
        assert(lab_group_sent() == before.sent && lab_group_dropped() == before.dropped + 1);
        inspect(expected, 0);
        assert(lab_btmf_primary() && !command(GROUP_STATUS, 0).joined);
    }
    assert(command(GROUP_ON, 5540).joined);
    inject(&lan, 16, 64, 5540, false, false);
    lab_group_drain(instance);
    assert(lab_group_sent() == before.sent + 1);
    inspect(expected, 1);
    puts("PASS  transient local manual host drops queued multicast before MPL");
    lab_btmf_stop(instance);
    pump(instance);
    assert(!command(GROUP_STATUS, 0).joined);
    puts("PASS  data membership loss drops queued multicast and preserves the primary for a fresh grant");

    lab_disable();
    lab_begin_auto();
    lab_enable();
    struct lab_mld_snapshot m = {.action = LAB_MLD_START};
    lab_mld_control(&m);
    assert(m.active);
    const uint8_t host[16] = {0xfd, 0x21, [15] = 42};
    lab_auto_routes(lab_generation(), host, thread_prefix);
    start_primary(instance, add);
    ip6_addr_t own = {0};
    memcpy(own.addr, host, 16);
    struct netif *interfaces[] = {&lan, &mesh};
    for (unsigned i = 0; i < 2; i++) {
        before = auto_grant(host);
        assert(before.joined);
        inject_from(&lan, 7 + i, 64, 5540, false, host);
        assert(command(GROUP_STATUS, 0).queued == before.queued + 1);
        // No status poll between acquiring the controller address and draining.
        netif_ip6_addr_set(interfaces[i], 1, &own);
        netif_ip6_addr_set_state(interfaces[i], 1, IP6_ADDR_PREFERRED);
        netif_ip6_addr_set_state(interfaces[i], 1, IP6_ADDR_INVALID);
        lab_group_drain(instance);
        assert(lab_group_sent() == before.sent && lab_group_dropped() == before.dropped + 1);
        inspect(expected, 0);
        assert(lab_btmf_primary() && !lab_group_token() && !command(GROUP_STATUS, 0).joined);
    }
    assert(auto_grant(host).joined);
    inject_from(&lan, 9, 64, 5540, false, host);
    lab_group_drain(instance);
    assert(lab_group_sent() == before.sent + 1);
    inspect(expected, 1);
    lab_btmf_stop(instance);
    pump(instance);
    assert(!command(GROUP_STATUS, 0).joined);
    puts("PASS  transient local controller on either interface drops queued multicast before MPL");
}
#endif
#endif
