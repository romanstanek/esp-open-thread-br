// Only the TCP/IP dispatch, policy and OpenThread side are simulated.
#include "btmf_lan.h"
static bool defer_socket;
static otInstance *ot = (otInstance *)&ot;
static otMeshLocalPrefix prefix = {.m8 = {0xfd, 1, 2, 3, 4, 5, 6, 7}};
static const otIp6Address group = {.mFields.m8 = {0xff, 0x32, 0, 0x40, 0xfd, 1, 2, 3, 4, 5, 6, 7, 0, 0, 0, 3}};
static otDeviceRole role = OT_DEVICE_ROLE_ROUTER;
static otBackboneRouterState state = OT_BACKBONE_ROUTER_STATE_DISABLED;
static otUdpSocket sock;
static unsigned tx, rx, live;
static otMessageInfo received;
static unsigned *advance_during_copy;
static struct pbuf *copied;

// Redirect only the backend's calls. The IPv6 output path requires sole
// ownership of the pbuf, so observe its release without taking a reference.
err_t test_btmf_take(struct pbuf *p, const void *data, u16_t len)
{
    err_t err = pbuf_take(p, data, len);
    if (advance_during_copy) {
        assert(in_tcpip && err == ERR_OK && !copied && p->ref == 1);
        copied = p;
        ++*advance_during_copy;
        advance_during_copy = NULL;
    }
    return err;
}

u8_t test_btmf_free(struct pbuf *p)
{
    if (copied == p) {
        assert(in_tcpip && p->ref == 1);
        copied = NULL;
    }
    return pbuf_free(p);
}

otDeviceRole otThreadGetDeviceRole(otInstance *i) { assert(i == ot); return role; }
const otMeshLocalPrefix *otThreadGetMeshLocalPrefix(otInstance *i) { assert(i == ot); return &prefix; }
otBackboneRouterState otBackboneRouterGetState(otInstance *i) { assert(i == ot); return state; }

struct otMessage { uint16_t len; uint8_t data[1280]; };
otMessage *otUdpNewMessage(otInstance *i, const otMessageSettings *settings)
{
    (void)settings;
    assert(i == ot && !in_tcpip);
    live++;
    return calloc(1, sizeof(otMessage));
}
otError otMessageAppend(otMessage *m, const void *buf, uint16_t len)
{
    assert(m && m->len + len <= sizeof(m->data));
    memcpy(m->data + m->len, buf, len);
    m->len += len;
    return OT_ERROR_NONE;
}
uint16_t otMessageGetOffset(const otMessage *m) { assert(m); return 0; }
uint16_t otMessageGetLength(const otMessage *m) { return m->len; }
uint16_t otMessageRead(const otMessage *m, uint16_t off, void *buf, uint16_t len)
{
    assert(off + len <= m->len);
    memcpy(buf, m->data + off, len);
    return len;
}
void otMessageFree(otMessage *m)
{
    assert(!in_tcpip && live && m);
    live--;
    free(m);
}

static void receive(void *context, otMessage *m, const otMessageInfo *info)
{
    assert(context == &sock && !in_tcpip && state != OT_BACKBONE_ROUTER_STATE_DISABLED);
    assert(m->len == sizeof(body) && !memcmp(m->data, body, sizeof(body)));
    received = *info;
    rx++;
}

void otBackboneRouterSetEnabled(otInstance *i, bool on)
{
    assert(i == ot && !in_tcpip);
    if (on) {
        assert(state == OT_BACKBONE_ROUTER_STATE_DISABLED);
        state = OT_BACKBONE_ROUTER_STATE_SECONDARY;
        if (defer_socket) return;
        // Mirror Udp::Open / Bind and BackboneTmfAgent::Start.
        sock = (otUdpSocket){.mHandler = receive, .mContext = &sock, .mNetifId = OT_NETIF_BACKBONE};
        assert(otPlatUdpSocket(&sock) == OT_ERROR_NONE);
        assert(otPlatUdpBindToNetif(&sock, OT_NETIF_BACKBONE) == OT_ERROR_NONE);
        sock.mSockName.mPort = PORT;
        assert(otPlatUdpBind(&sock) == OT_ERROR_NONE);
        assert(otPlatUdpJoinMulticastGroup(&sock, OT_NETIF_BACKBONE, &group) == OT_ERROR_NONE);
    } else if (state != OT_BACKBONE_ROUTER_STATE_DISABLED) {
        state = OT_BACKBONE_ROUTER_STATE_DISABLED;
        if (defer_socket) return;
        assert(otPlatUdpLeaveMulticastGroup(&sock, OT_NETIF_BACKBONE, &group) == OT_ERROR_NONE);
        assert(otPlatUdpClose(&sock) == OT_ERROR_NONE);
    }
}

static err_t capture(struct netif *n, struct pbuf *p, const ip6_addr_t *dst)
{
    if (pbuf_get_at(p, 6) != 17) return ERR_OK;
    uint8_t bytes[48 + sizeof(body)];
    assert(in_tcpip && n == &lan);
    assert(p->tot_len == sizeof(bytes) && pbuf_copy_partial(p, bytes, sizeof(bytes), 0) == sizeof(bytes));
    assert(bytes[7] == 1 && !memcmp(bytes + 8, local, 16));
    assert(!memcmp(bytes + 24, group.mFields.m8, 16) && !memcmp(dst->addr, group.mFields.m8, 16));
    assert((bytes[40] << 8 | bytes[41]) == PORT && (bytes[42] << 8 | bytes[43]) == PORT);
    assert(!memcmp(bytes + 48, body, sizeof(body)));
    tx++;
    return ERR_OK;
}

static ip6_addr_t backbone_group(void)
{
    ip6_addr_t g = {0};
    memcpy(g.addr, group.mFields.m8, 16);
    ip6_addr_assign_zone(&g, IP6_MULTICAST, &lan);
    return g;
}

static bool member(void)
{
    ip6_addr_t g = backbone_group();
    return mld6_lookfor_group(&lan, &g) != NULL;
}

static otError send_group(void)
{
    otMessage *m = otUdpNewMessage(ot, NULL);
    assert(otMessageAppend(m, body, sizeof(body)) == OT_ERROR_NONE);
    otMessageInfo info = {.mPeerAddr = group, .mPeerPort = PORT, .mSockPort = PORT, .mHopLimit = 1, .mIsHostInterface = true};
    otError error = otPlatUdpSend(&sock, m, &info);
    if (error != OT_ERROR_NONE) otMessageFree(m);
    return error;
}

static void start(void)
{
    assert(lab_btmf_start(ot, &lan));
    assert(lab_btmf_busy());
    assert(!lab_btmf_start(ot, &lan));
    assert(queued && !member() && state == OT_BACKBONE_ROUTER_STATE_DISABLED);
    drain();
    assert(member() && state == OT_BACKBONE_ROUTER_STATE_DISABLED);
    assert(!lab_btmf_standby());
    lab_btmf_poll(ot, true);
    assert(state == OT_BACKBONE_ROUTER_STATE_SECONDARY);
    drain();
    assert(!lab_btmf_primary());
    assert((lab_btmf_standby() & 1) == !defer_socket);
}

static void closed(void)
{
    assert(!queued && !live && !member() && state == OT_BACKBONE_ROUTER_STATE_DISABLED);
    assert(!lab_btmf_busy() && !lab_btmf_primary() && !lab_btmf_standby());
    struct udp_pcb *probe = udp_new_ip_type(IPADDR_TYPE_V6);
    assert(probe && udp_bind(probe, IP6_ADDR_ANY, PORT) == ERR_OK);
    udp_remove(probe);
}

static void check_rx(const uint8_t *dest)
{
    unsigned before = rx;
    inject(dest, 1);
    assert(rx == before);
    lab_btmf_poll(ot, true);
    assert(rx == before + 1 && live == 0);
    assert(received.mSockPort == PORT && received.mPeerPort == PORT);
    assert(received.mIsHostInterface && received.mHopLimit == 1);
    assert(!memcmp(received.mPeerAddr.mFields.m8, peer, 16));
    assert(!memcmp(received.mSockAddr.mFields.m8, dest, 16));
    drain();
}

static void test_tx_epoch_change(void)
{
    unsigned control = 0;
    unsigned *changes[] = {&control, &epoch, &discovery};
    for (unsigned i = 0; i < 3; i++) {
        start();
        unsigned sent = tx, before = *changes[i];
        assert(send_group() == OT_ERROR_NONE && !live);
        advance_during_copy = changes[i];
        drain();
        assert(!advance_during_copy && *changes[i] == before + 1);
        assert(!copied);
        assert(tx == sent + (changes[i] == &control));
        if (changes[i] == &control) lab_btmf_stop(ot);
        else lab_btmf_poll(ot, true);
        drain();
        closed();
    }
    start();
    unsigned sent = tx;
    assert(send_group() == OT_ERROR_NONE && !live);
    drain();
    assert(tx == sent + 1);
    lab_btmf_stop(ot);
    drain();
    closed();
    puts("PASS  Backbone TMF rechecks link and discovery epochs after copying outgoing UDP");
}

static void test_membership_loss(void)
{
    ip6_addr_t g = backbone_group();
    const unsigned sent = tx, delivered = rx;
    unsigned control = 0;
    unsigned *changes[] = {&control, &epoch, &discovery};
    for (unsigned i = 0; i < 2 * sizeof(changes) / sizeof(changes[0]); ++i) {
        bool transmit = i & 1;
        start();
        inject(local, 1); // queued while the membership is still valid
        if (transmit) assert(send_group() == OT_ERROR_NONE);
        assert(mld6_leavegroup_netif(&lan, &g) == ERR_OK && !member());
        // A cable edge or route change can invalidate the binding before
        // the first RX or TX callback observes the missing membership.
        ++*changes[i / 2];
        if (transmit) drain();
        else inject(local, 1); // unicast still reaches the bound PCB
        assert(!lab_btmf_standby());

        // A different user joins before the OT worker schedules cleanup.
        assert(mld6_joingroup_netif(&lan, &g) == ERR_OK);
        lab_btmf_poll(ot, true);
        drain();
        assert(member() && tx == sent && rx == delivered);
        assert(mld6_leavegroup_netif(&lan, &g) == ERR_OK);
        closed();
    }
    puts("PASS  Backbone TMF preserves replacement MLD joins across link and discovery changes");
}

static void sample_socket(void *arg)
{
    assert(!arg && in_tcpip);
    lab_btmf_check_socket();
}

static void test_worker_sample(void)
{
    const unsigned delivered = rx, sent = tx;
    ip6_addr_t g = backbone_group();
    ip6_addr_t original = *netif_ip6_addr(&lan, 0), other = original;
    ((uint8_t *)other.addr)[15] = 3;
    for (unsigned i = 0; i < 8; ++i) {
        bool membership = i & 1;
        start();
        if (i & 2) {
            state = OT_BACKBONE_ROUTER_STATE_PRIMARY;
            lab_btmf_poll(ot, true);
            drain();
            assert(lab_btmf_primary());
        }
        inject(local, 1);
        inject(group.mFields.m8, 1);
        if (membership)
            assert(mld6_leavegroup_netif(&lan, &g) == ERR_OK && !member());
        else
            netif_ip6_addr_set(&lan, 0, &other);
        // The routing worker samples the outage before another packet
        // or the next scheduled socket callback can observe it.
        assert(tcpip_try_callback(sample_socket, NULL) == ERR_OK);
        drain();
        assert(!lab_btmf_primary() && !lab_btmf_standby());
        assert(send_group() != OT_ERROR_NONE && !live);
        if (membership)
            assert(mld6_joingroup_netif(&lan, &g) == ERR_OK);
        else
            netif_ip6_addr_set(&lan, 0, &original);
        full = (i & 4) != 0;
        lab_btmf_poll(ot, true);
        assert(rx == delivered && tx == sent && !live);
        assert(!lab_btmf_primary() && !lab_btmf_standby());
        if (full) {
            assert(lab_btmf_busy() && !queued);
            full = false;
            lab_btmf_poll(ot, true);
        }
        drain();
        assert(member() == membership);
        if (membership) assert(mld6_leavegroup_netif(&lan, &g) == ERR_OK);
        closed();
    }
    start();
    check_rx(local);
    lab_btmf_stop(ot);
    drain();
    closed();
    puts("PASS  Backbone TMF worker samples fence both roles and preserve independent rejoins");
}

static void test_delayed_open(void)
{
    ip6_addr_t original = *netif_ip6_addr(&lan, 0), other = original;
    ((uint8_t *)other.addr)[15] = 3;
    assert(!lab_btmf_start_auto(ot, &lan, NULL));
    uint8_t expected[16];
    memcpy(expected, local, 16);
    assert(lab_btmf_start_auto(ot, &lan, expected));
    netif_ip6_addr_set(&lan, 0, &other);
    memcpy(expected, other.addr, 16); // source storage can change before setup
    drain();
    assert(!member());
    lab_btmf_poll(ot, true);
    closed();
    assert(lab_btmf_start_auto(ot, &lan, expected));
    drain();
    assert(member());
    lab_btmf_poll(ot, true);
    drain();
    assert(lab_btmf_standby());
    check_rx(expected);
    lab_btmf_stop(ot);
    drain();
    closed();
    netif_ip6_addr_set(&lan, 0, &original);
    puts("PASS  Backbone TMF rejects a replaced address before automatic setup and accepts a fresh request");
}

int main(void)
{
    init_lan();

    enabled = false;
    assert(!lab_btmf_start(ot, &lan));
    enabled = true;
    role = OT_DEVICE_ROLE_CHILD;
    assert(!lab_btmf_start(ot, &lan));
    role = OT_DEVICE_ROLE_ROUTER;
    full = true;
    assert(!lab_btmf_start(ot, &lan));
    full = false;
    closed();

    assert(lab_btmf_start(ot, &lan));
    for (unsigned i = 0; i < 50; i++) lab_btmf_poll(ot, true);
    drain();
    closed();
    start();
    lab_btmf_poll(ot, true);
    for (unsigned i = 0; i < 50; i++) lab_btmf_poll(ot, true);
    assert(state == OT_BACKBONE_ROUTER_STATE_DISABLED);
    drain();
    closed();
    start();
    inject(local, 1);
    full = true;
    lab_btmf_poll(ot, true);
    assert(!rx && state == OT_BACKBONE_ROUTER_STATE_DISABLED);
    full = false;
    lab_btmf_poll(ot, true);
    drain();
    closed();
    puts("PASS  Backbone TMF withdraws on stalled or rejected TCP/IP checks");

    struct udp_pcb *busy = udp_new_ip_type(IPADDR_TYPE_V6);
    assert(busy && udp_bind(busy, IP6_ADDR_ANY, PORT) == ERR_OK);
    assert(lab_btmf_start(ot, &lan));
    drain();
    lab_btmf_poll(ot, true);
    udp_remove(busy);
    closed();
    assert(lab_btmf_start(ot, &lan));
    generation++;
    drain();
    lab_btmf_poll(ot, true);
    closed();
    puts("PASS  Backbone TMF requires live policy, routing role, mailbox and exclusive port");

    // Exhaust the actual lwIP group pool. A successful bind alone cannot
    // enable BBR, and the failed join must release the port.
    ip6_addr_t fillers[MEMP_NUM_MLD6_GROUP];
    unsigned count = 0;
    for (; count < MEMP_NUM_MLD6_GROUP; count++) {
        assert(ip6addr_aton("ff05::100", &fillers[count]));
        fillers[count].addr[3] = lwip_htonl(0x100 + count);
        err_t err = mld6_joingroup_netif(&lan, &fillers[count]);
        if (err == ERR_MEM) break;
        assert(err == ERR_OK);
    }
    assert(count && lab_btmf_start(ot, &lan));
    drain();
    lab_btmf_poll(ot, true);
    closed();
    while (count) assert(mld6_leavegroup_netif(&lan, &fillers[--count]) == ERR_OK);

    // Enabling the role need not synchronously open a socket. Verify a
    // missing subscription times out and the next preflight can retry.
    defer_socket = true;
    start();
    for (unsigned i = 0; i < 50; i++) {
        lab_btmf_poll(ot, true);
        drain();
    }
    closed();
    defer_socket = false;
    start();
    inject(local, 1);
    prefix.m8[7]++;
    lab_btmf_poll(ot, true);
    drain();
    assert(!rx);
    closed();
    prefix.m8[7]--;
    puts("PASS  Backbone TMF fails closed on MLD exhaustion, absent subscription and prefix change");

    start();
    unsigned cancelled = lab_btmf_standby();
    lab_btmf_stop(ot);
    assert(!lab_btmf_standby());
    drain();
    closed();
    full = true;
    assert(!lab_btmf_start(ot, &lan) && !lab_btmf_standby());
    full = false;
    start();
    unsigned restored = lab_btmf_standby();
    assert(restored != cancelled);
    discovery += 2;
    assert(!lab_btmf_standby());
    lab_btmf_poll(ot, true);
    drain();
    closed();
    start();
    unsigned old_link = lab_btmf_standby();
    epoch++;
    assert(!lab_btmf_standby());
    lab_btmf_poll(ot, true);
    drain();
    closed();

    start();
    unsigned missed = lab_btmf_standby();
    // Promotion and loss before the worker poll. A coalesced notifier
    // reports only the final secondary state.
    lab_btmf_role_changed(ot);
    assert(!lab_btmf_standby());
    lab_btmf_poll(ot, true);
    drain();
    unsigned repeated = lab_btmf_standby();
    assert(repeated && repeated != missed);
    state = OT_BACKBONE_ROUTER_STATE_PRIMARY;
    lab_btmf_role_changed(ot);
    assert(lab_btmf_standby() == repeated);
    lab_btmf_role_changed(ot); // another promotion implies an intervening loss
    assert(!lab_btmf_standby() && !lab_btmf_primary());
    state = OT_BACKBONE_ROUTER_STATE_SECONDARY;
    lab_btmf_role_changed(ot);
    lab_btmf_poll(ot, true);
    drain();
    unsigned reserved = lab_btmf_standby();
    assert(reserved && reserved != repeated && reserved != missed && reserved != restored &&
           reserved != old_link && reserved != cancelled);
    lab_btmf_poll(ot, true);
    drain();
    assert(lab_btmf_standby() == reserved);
    state = OT_BACKBONE_ROUTER_STATE_PRIMARY;
    lab_btmf_revoke();
    lab_btmf_role_changed(ot);
    assert(lab_btmf_standby() == reserved && !lab_btmf_primary());
    lab_btmf_poll(ot, true);
    drain();
    unsigned first = lab_btmf_primary();
    assert(first == reserved && !lab_btmf_standby());
    puts("PASS  standby survives secondary polls and promotion only within its subscribed session");
    lab_btmf_revoke();
    assert(!lab_btmf_primary() && !lab_btmf_standby());
    lab_btmf_poll(ot, true);
    drain();
    assert(lab_btmf_primary() && lab_btmf_primary() != first);
    unsigned promoted = lab_btmf_primary();
    state = OT_BACKBONE_ROUTER_STATE_SECONDARY;
    lab_btmf_role_changed(ot);
    assert(!lab_btmf_primary() && !lab_btmf_standby());
    lab_btmf_poll(ot, true);
    drain();
    assert(!lab_btmf_primary() && lab_btmf_standby() && lab_btmf_standby() != promoted);
    puts("PASS  primary epochs change across a same-poll revocation and demotion");
    check_rx(group.mFields.m8);
    check_rx(local);
    inject(group.mFields.m8, 2);
    lab_btmf_poll(ot, true);
    drain();
    assert(rx == 2);
    assert(send_group() == OT_ERROR_NONE && !live && !tx);
    drain();
    assert(tx == 1);
    puts("PASS  Backbone TMF preserves unicast and multicast destinations and sends hop-one UDP");

    full = true;
    assert(send_group() == OT_ERROR_NO_BUFS && !live);
    full = false;
    for (unsigned i = 0; i < 4; i++) {
        assert(send_group() == OT_ERROR_NONE);
        inject(group.mFields.m8, 1);
    }
    assert(send_group() == OT_ERROR_NO_BUFS && !live);
    inject(group.mFields.m8, 1);
    drain();
    lab_btmf_poll(ot, true);
    drain();
    assert(tx == 5 && rx == 6 && !live);

    inject(local, 1);
    assert(send_group() == OT_ERROR_NONE);
    epoch++;
    drain();
    lab_btmf_poll(ot, true);
    drain();
    assert(tx == 5 && rx == 6);
    closed();
    puts("PASS  Backbone TMF bounds both queues and rejects traffic across link epochs");

    role = OT_DEVICE_ROLE_LEADER;
    start();
    assert(send_group() == OT_ERROR_NONE);
    netif_set_link_down(&lan);
    drain();
    lab_btmf_poll(ot, true);
    drain();
    assert(tx == 5);
    closed();
    netif_set_link_up(&lan);

    start();
    full = true;
    lab_btmf_stop(ot);
    assert(lab_btmf_busy() && member() && state == OT_BACKBONE_ROUTER_STATE_DISABLED);
    inject(local, 1);
    full = false;
    lab_btmf_poll(ot, true);
    drain();
    closed();
    start();
    lab_btmf_poll(ot, true);
    assert(rx == 6 && !live);
    lab_btmf_poll(ot, false);
    drain();
    closed();
    puts("PASS  Backbone TMF closes on silent carrier loss and retries blocked cleanup");
    test_membership_loss();

    // Renumbering does not necessarily change the link, generation, or
    // Thread mesh-local prefix. Check both sides of asynchronous preflight.
    assert(lab_btmf_start(ot, &lan));
    discovery++;
    drain();
    assert(!member());
    lab_btmf_poll(ot, true);
    closed();
    assert(lab_btmf_start(ot, &lan));
    drain();
    assert(member());
    discovery++;
    lab_btmf_poll(ot, true);
    assert(lab_btmf_busy() && state == OT_BACKBONE_ROUTER_STATE_DISABLED);
    drain();
    closed();

    start();
    state = OT_BACKBONE_ROUTER_STATE_PRIMARY;
    lab_btmf_poll(ot, true);
    drain();
    unsigned token = lab_btmf_primary();
    assert(token);
    inject(local, 1);
    assert(send_group() == OT_ERROR_NONE);
    discovery += 2; // prefix changed and returned before either worker ran
    assert(!lab_btmf_primary());
    assert(send_group() != OT_ERROR_NONE && !live);
    inject(local, 1);
    drain();
    assert(tx == 5);
    lab_btmf_poll(ot, true);
    assert(lab_btmf_busy() && !lab_btmf_primary() && rx == 6);
    drain();
    closed();

    start();
    state = OT_BACKBONE_ROUTER_STATE_PRIMARY;
    lab_btmf_poll(ot, true);
    drain();
    assert(lab_btmf_primary() && lab_btmf_primary() != token);
    assert(send_group() == OT_ERROR_NONE);
    drain();
    check_rx(local);
    assert(tx == 6 && rx == 7);
    lab_btmf_stop(ot);
    drain();
    closed();
    test_tx_epoch_change();
    test_delayed_open();
    test_worker_sample();
    netif_remove(&lan);
    puts("PASS  Backbone TMF fences preflight, primary and queued traffic across same-link renumbering");
    return 0;
}
