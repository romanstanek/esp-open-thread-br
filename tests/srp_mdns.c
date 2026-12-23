// Drive the real lab mDNS binding and SRP adapter against fake OpenThread
// mDNS, message and socket layers. The upstream simulation covers the mDNS
// core and advertising proxy themselves.
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <openthread/ip6.h>
#include <openthread/mdns.h>
#include <openthread/message.h>
#include <openthread/platform/mdns_socket.h>
#include <openthread/srp_server.h>
#include "srp.h"
#include "srp_mdns.h"

void test_srp(otInstance *ot);
void test_srp_set_state(otSrpServerState s);
void test_srp_set_port(uint16_t value);

enum { IF = 3 };
static otInstance *ot = (otInstance *)&ot;

// Fake message pool.
struct otMessage { uint16_t len; uint8_t data[2048]; };
static int live, fail_alloc, fail_append;
static otMessage *new_message(const void *data, uint16_t len)
{
    otMessage *m = calloc(1, sizeof(*m));
    assert(m && len <= sizeof(m->data));
    if (len) memcpy(m->data, data, len);
    m->len = len;
    live++;
    return m;
}
otMessage *otIp6NewMessage(otInstance *i, const otMessageSettings *s)
{
    return fail_alloc ? NULL : new_message(NULL, 0);
}
otError otMessageAppend(otMessage *m, const void *buf, uint16_t len)
{
    if (fail_append || m->len + (size_t)len > sizeof(m->data)) return OT_ERROR_NO_BUFS;
    memcpy(m->data + m->len, buf, len);
    m->len += len;
    return OT_ERROR_NONE;
}
uint16_t otMessageGetLength(const otMessage *m) { return m->len; }
uint16_t otMessageRead(const otMessage *m, uint16_t offset, void *buf, uint16_t len)
{
    assert(offset == 0 && len <= m->len);
    memcpy(buf, m->data, len);
    return len;
}
void otMessageFree(otMessage *m) { live--; free(m); }

// Fake upstream mDNS core: calls into the platform like the real one.
static bool enabled, automatic, fail_disable, fail_enable_after_open;
static unsigned enables;
static uint32_t expected_if = IF;
bool otMdnsIsEnabled(otInstance *i) { return enabled; }
bool otMdnsGetAutoEnableMode(otInstance *i) { return automatic; }
otError otMdnsSetEnabled(otInstance *i, bool on, uint32_t ifindex)
{
    enables++;
    automatic = false; // Even an idempotent user request clears auto mode.
    if (!on && fail_disable) return OT_ERROR_FAILED;
    if (on == enabled) return OT_ERROR_NONE;
    enabled = on; // like upstream, this sticks even when the platform refuses
    otError err = otPlatMdnsSetListeningEnabled(i, on, ifindex);
    if (on && fail_enable_after_open) return OT_ERROR_FAILED;
    return err;
}
static unsigned received, removed_all, added;
static bool last_unicast;
static otPlatMdnsAddressInfo last_from;
static uint8_t last_added[16];
void otPlatMdnsHandleReceive(otInstance *i, otMessage *m, bool unicast, const otPlatMdnsAddressInfo *from)
{
    assert(m->len >= LAB_MDNS_MIN_MESSAGE && m->data[0] == 0xa5 && m->data[m->len - 1] == 0x5a);
    received++;
    last_unicast = unicast;
    last_from = *from;
    otMessageFree(m);
}
void otPlatMdnsHandleHostAddressRemoveAll(otInstance *i, uint32_t ifindex)
{
    assert(ifindex == expected_if);
    removed_all++;
}
void otPlatMdnsHandleHostAddressEvent(otInstance *i, const otIp6Address *a, bool add, uint32_t ifindex)
{
    assert(add && ifindex == expected_if);
    memcpy(last_added, a->mFields.m8, 16);
    added++;
}

// Fake socket backend.
static unsigned opens, closes, sends;
static bool open_ok = true, send_ok = true, reenter_open;
static uint8_t sent_dst[16];
static uint16_t sent_port, sent_len;
static void rx(uint32_t ifindex, const uint8_t src[16], uint16_t port, size_t len);
static bool fake_open(uint32_t ifindex)
{
    assert(ifindex == expected_if);
    opens++;
    if (reenter_open) {
        static const uint8_t ll[16] = {0xfe, 0x80, [15] = 2};
        lab_srp_mdns_addresses(ot, ifindex, &ll, 1);
        rx(ifindex, ll, 5353, 100);
        lab_srp_mdns_status(ot);
    }
    return open_ok;
}
static void fake_close(void) { closes++; }
static bool fake_send(const uint8_t dst[16], uint16_t port, uint32_t ifindex, const uint8_t *data, uint16_t len)
{
    assert(ifindex == expected_if && data[0] == 0xa5 && data[len - 1] == 0x5a);
    sends++;
    memcpy(sent_dst, dst, 16);
    sent_port = port;
    sent_len = len;
    return send_ok;
}
static const struct lab_mdns_backend fake = {fake_open, fake_close, fake_send, NULL};

static uint8_t payload[2048];
static otMessage *dns(uint16_t len)
{
    memset(payload, 0, sizeof(payload));
    payload[0] = 0xa5;
    if (len) payload[len - 1] = 0x5a;
    return new_message(payload, len);
}
static void rx(uint32_t ifindex, const uint8_t src[16], uint16_t port, size_t len)
{
    memset(payload, 0, sizeof(payload));
    payload[0] = 0xa5;
    if (len) payload[len - 1] = 0x5a;
    lab_srp_mdns_rx(ot, ifindex, src, port, false, payload, len);
}

#ifdef LAB_SRP_INTERPOSE
void __wrap_otSrpServerSetEnabled(otInstance *, bool);
void __wrap_otSrpServerSetAutoEnableMode(otInstance *, bool);
void __wrap_otMdnsSetAutoEnableMode(otInstance *, bool);

// With the same running infrastructure interface, the pinned OT core
// changes only the auto flag. There is no platform listening callback.
static bool other_automatic;
void __real_otMdnsSetAutoEnableMode(otInstance *i, bool on)
{
    if (i == ot) automatic = on;
    else other_automatic = on;
}

static void test_external_mdns_control(void)
{
    enum { AUTO_OFF, MANUAL_ENABLE, PENDING_STOP };
    otInstance *other = (otInstance *)&other;
    for (unsigned scenario = AUTO_OFF; scenario <= PENDING_STOP; scenario++) {
        assert(lab_srp_start(ot) && lab_srp_mdns_start(ot));
        unsigned before = closes, sent = sends, opened = opens;
        __wrap_otMdnsSetAutoEnableMode(ot, false);
        __wrap_otMdnsSetAutoEnableMode(other, true);
        assert(other_automatic && !automatic && lab_srp_mdns_active(ot) && closes == before);
        __wrap_otMdnsSetAutoEnableMode(other, false);

        if (scenario == PENDING_STOP) {
            // SRP loss inside TX fences the socket and defers core shutdown.
            test_srp_set_state(OT_SRP_SERVER_STATE_DISABLED);
            otPlatMdnsSendMulticast(ot, dns(100), expected_if);
            assert(enabled && closes == before + 1 && sends == sent);
        }
        __wrap_otMdnsSetAutoEnableMode(ot, true);
        assert(automatic && enabled && closes == before + 1);
        // No lab status read or worker poll between the two writes.
        if (scenario == MANUAL_ENABLE)
            assert(otMdnsSetEnabled(ot, true, expected_if) == OT_ERROR_NONE);
        else
            __wrap_otMdnsSetAutoEnableMode(ot, false);
        assert(!automatic && enabled);
        unsigned calls = enables;
        lab_srp_mdns_finish_stop(ot);
        otPlatMdnsSendMulticast(ot, dns(100), expected_if);
        assert(lab_srp_owned(ot) == (scenario != PENDING_STOP));
        assert(!lab_srp_mdns_active(ot) && !lab_srp_mdns_start(ot));
        lab_srp_stop(ot);
        assert(enabled && enables == calls && closes == before + 1 && opens == opened && sends == sent && !live);
        assert(otMdnsSetEnabled(ot, false, 0) == OT_ERROR_NONE && closes == before + 1);
        assert(lab_srp_idle(ot) && lab_srp_mdns_idle(ot));
    }
    puts("PASS  Same-interface mDNS takeover closes the lab socket and preserves the external core");
}

static void test_external_srp_control(void)
{
    enum { RESTART, DISABLED, TAKEOVER };
    unsigned expected_closes = closes;
    test_srp_set_state(OT_SRP_SERVER_STATE_DISABLED);
    test_srp_set_port(53536);
    assert(lab_srp_start(ot) && lab_srp_mdns_start(ot));
    // Before publication there is no port to compare. No poll may
    // intervene between the external disable and the replacement enable.
    assert(!otSrpServerGetPort(ot));
    __wrap_otSrpServerSetEnabled(ot, false);
    expected_closes++;
    assert(!enabled && closes == expected_closes && otSrpServerGetState(ot) == OT_SRP_SERVER_STATE_DISABLED);
    __wrap_otSrpServerSetEnabled(ot, true);
    assert(!lab_srp_owned(ot) && !lab_srp_mdns_start(ot));
    lab_srp_stop(ot);
    assert(otSrpServerGetState(ot) == OT_SRP_SERVER_STATE_STOPPED);

    for (unsigned scenario = RESTART; scenario <= TAKEOVER; scenario++) {
        __wrap_otSrpServerSetEnabled(ot, false);
        assert(lab_srp_start(ot) && lab_srp_mdns_start(ot));
        test_srp_set_state(OT_SRP_SERVER_STATE_RUNNING);
        assert(lab_srp_owned(ot) && otSrpServerGetPort(ot) == 53536);
        if (scenario == RESTART) {
            // The replacement eventually selects the same port.
            __wrap_otSrpServerSetEnabled(ot, false);
            __wrap_otSrpServerSetEnabled(ot, true);
        } else if (scenario == DISABLED) {
            // Another path disabled the server before the external enable.
            test_srp_set_state(OT_SRP_SERVER_STATE_DISABLED);
            __wrap_otSrpServerSetEnabled(ot, true);
        } else {
            // The automatic controller can take over and relinquish
            // management without any observed server state transition.
            __wrap_otSrpServerSetAutoEnableMode(ot, true);
            assert(otSrpServerIsAutoEnableMode(ot));
            __wrap_otSrpServerSetAutoEnableMode(ot, false);
            assert(!otSrpServerIsAutoEnableMode(ot));
        }
        test_srp_set_state(OT_SRP_SERVER_STATE_RUNNING);
        expected_closes++;
        assert(!enabled && closes == expected_closes && !lab_srp_owned(ot));
        assert(!lab_srp_start(ot) && !lab_srp_mdns_start(ot));
        lab_srp_stop(ot);
        assert(otSrpServerGetState(ot) == OT_SRP_SERVER_STATE_RUNNING);
    }

    __wrap_otSrpServerSetEnabled(ot, false);
    assert(lab_srp_start(ot) && lab_srp_mdns_start(ot));
    test_srp_set_state(OT_SRP_SERVER_STATE_RUNNING);
    __wrap_otSrpServerSetEnabled(ot, true);
    __wrap_otSrpServerSetAutoEnableMode(ot, false);
    assert(otSrpServerGetState(ot) == OT_SRP_SERVER_STATE_RUNNING);
    assert(lab_srp_owned(ot) && lab_srp_mdns_active(ot) && closes == expected_closes);
    lab_srp_stop(ot);
    assert(lab_srp_idle(ot) && lab_srp_mdns_idle(ot) && !enabled && closes == expected_closes + 1);
    puts("PASS  External SRP takeover closes lab mDNS and preserves the replacement server");
}
#endif

int main(void)
{
    static const uint8_t peer[16] = {0xfe, 0x80, [15] = 7}, global[16] = {0x20, 0x01, 0x0d, 0xb8, [15] = 7};
    static const uint8_t mapped[16] = {[10] = 0xff, 0xff, 192, 0, 2, 1}, mdns6[16] = {0xff, 0x02, [15] = 0xfb};
    otPlatMdnsAddressInfo to = {.mPort = 5353, .mInfraIfIndex = IF};
    memcpy(to.mAddress.mFields.m8, peer, 16);
    struct lab_mdns_stats s;

    test_srp(ot); // leaves the fake SRP server disabled and unowned

    assert(lab_srp_idle(ot) && lab_srp_mdns_idle(ot));
    // Nothing bound: no start, no socket, traffic is dropped and freed.
    assert(!lab_srp_mdns_start(NULL) && !lab_srp_mdns_start(ot) && !enables);
    assert(otPlatMdnsSetListeningEnabled(ot, true, IF) == OT_ERROR_FAILED);
    otPlatMdnsSendMulticast(ot, dns(100), IF);
    otPlatMdnsSendUnicast(ot, dns(100), &to);
    rx(IF, peer, 5353, 100);
    lab_srp_mdns_addresses(ot, IF, &peer, 1);
    assert(!live && !opens && !sends && !received && !removed_all);
    s = lab_srp_mdns_stats();
    assert(s.tx_dropped == 2 && s.rx_dropped == 1 && s.open_failed == 1);

    // Bind validation. A bound backend alone still opens nothing.
    struct lab_mdns_backend partial = fake;
    partial.send = NULL;
    assert(!lab_srp_mdns_bind(&partial, IF) && !lab_srp_mdns_bind(&fake, 0));
    assert(lab_srp_mdns_bind(&fake, IF));
    assert(otPlatMdnsSetListeningEnabled(ot, true, IF) == OT_ERROR_FAILED && !opens);
    // The upstream CLI gets no socket. The lab refuses to adopt its session.
    assert(otMdnsSetEnabled(ot, true, IF) == OT_ERROR_FAILED && enabled && !opens);
    assert(!lab_srp_mdns_idle(ot));
    otPlatMdnsSendMulticast(ot, dns(100), IF);
    assert(lab_srp_start(ot) && !lab_srp_mdns_start(ot) && !sends && !live);
    lab_srp_stop(ot);
    assert(enabled && otMdnsSetEnabled(ot, false, IF) == OT_ERROR_NONE);
    // Needs a lab-owned SRP server.
    assert(!lab_srp_mdns_start(ot) && !opens);
    assert(lab_srp_start(ot));
    // Refuses automatic control and a failed socket.
    automatic = true;
    assert(!lab_srp_mdns_idle(ot) && !lab_srp_idle(ot));
    assert(!lab_srp_mdns_start(ot) && !opens);
    automatic = false;
    open_ok = false;
    assert(!lab_srp_mdns_start(ot) && opens == 1 && !enabled);
    assert(otPlatMdnsSetListeningEnabled(ot, true, IF) == OT_ERROR_FAILED && opens == 1);
    open_ok = true;
    assert(lab_srp_mdns_start(ot) && lab_srp_mdns_start(ot) && opens == 2 && enabled);
    assert(!lab_srp_mdns_bind(NULL, 0)); // not while running
    assert(otPlatMdnsSetListeningEnabled(ot, true, IF) == OT_ERROR_NONE && opens == 2);
    assert(otPlatMdnsSetListeningEnabled(ot, true, IF + 1) == OT_ERROR_FAILED);

    // Transmit bounds, destination policy and ownership of every message.
    s = lab_srp_mdns_stats();
    uint32_t dropped = s.tx_dropped;
    otPlatMdnsSendMulticast(ot, dns(LAB_MDNS_MAX_MESSAGE), IF);
    assert(sends == 1 && sent_port == 5353 && sent_len == LAB_MDNS_MAX_MESSAGE && !memcmp(sent_dst, mdns6, 16));
    otPlatMdnsSendMulticast(ot, dns(LAB_MDNS_MAX_MESSAGE + 1), IF);
    otPlatMdnsSendMulticast(ot, dns(LAB_MDNS_MIN_MESSAGE - 1), IF);
    otPlatMdnsSendMulticast(ot, dns(100), IF + 1);
    otPlatMdnsSendMulticast(ot, NULL, IF);
    assert(sends == 1);
    to.mPort = 40000;
    otPlatMdnsSendUnicast(ot, dns(LAB_MDNS_MIN_MESSAGE), &to);
    assert(sends == 2 && sent_port == 40000 && sent_len == LAB_MDNS_MIN_MESSAGE && !memcmp(sent_dst, peer, 16));
    to.mPort = 0;
    otPlatMdnsSendUnicast(ot, dns(100), &to);
    to.mPort = 5353;
    memcpy(to.mAddress.mFields.m8, mapped, 16);
    otPlatMdnsSendUnicast(ot, dns(100), &to);
    memcpy(to.mAddress.mFields.m8, global, 16);
    otPlatMdnsSendUnicast(ot, dns(100), &to);
    otPlatMdnsSendUnicast(ot, dns(100), NULL);
    assert(sends == 2);
    send_ok = false;
    otPlatMdnsSendMulticast(ot, dns(100), IF);
    send_ok = true;
    s = lab_srp_mdns_stats();
    assert(sends == 3 && !live && s.tx_multicast == 1 && s.tx_unicast == 1 && s.tx_dropped == dropped + 8);

    // Receive policy.
    dropped = s.rx_dropped;
    rx(IF, peer, 5353, LAB_MDNS_MAX_MESSAGE);
    assert(received == 1 && !last_unicast && last_from.mPort == 5353 && last_from.mInfraIfIndex == IF &&
           !memcmp(last_from.mAddress.mFields.m8, peer, 16));
    payload[0] = 0xa5;
    payload[LAB_MDNS_MIN_MESSAGE - 1] = 0x5a;
    lab_srp_mdns_rx(ot, IF, peer, 40000, true, payload, LAB_MDNS_MIN_MESSAGE);
    assert(received == 2 && last_unicast && last_from.mPort == 40000);
    rx(IF, peer, 5353, LAB_MDNS_MAX_MESSAGE + 1);
    rx(IF, peer, 5353, LAB_MDNS_MIN_MESSAGE - 1);
    rx(IF, peer, 0, 100);
    rx(IF + 1, peer, 5353, 100);
    rx(IF, global, 5353, 100);
    rx(IF, mapped, 5353, 100);
    rx(IF, mdns6, 5353, 100);
    lab_srp_mdns_rx(ot, IF, NULL, 5353, false, payload, 100);
    lab_srp_mdns_rx(ot, IF, peer, 5353, false, NULL, 100);
    lab_srp_mdns_rx(NULL, IF, peer, 5353, false, payload, 100);
    fail_alloc = 1;
    rx(IF, peer, 5353, 100);
    fail_alloc = 0;
    fail_append = 1;
    rx(IF, peer, 5353, 100);
    fail_append = 0;
    s = lab_srp_mdns_stats();
    assert(received == 2 && !live && s.rx == 2 && s.rx_dropped == dropped + 12);

    // Address list: full replacement, filtered and capped.
    uint8_t list[12][16] = {{0}, {[15] = 1}, {0xff, 0x02, [15] = 1}};
    memcpy(list[3], mapped, 16);
    for (int i = 4; i < 12; i++) {
        memcpy(list[i], i == 4 ? peer : global, 16);
        list[i][15] = (uint8_t)i;
    }
    lab_srp_mdns_addresses(ot, IF + 1, list, 12);
    assert(!removed_all && !added);
    lab_srp_mdns_addresses(ot, IF, list, 12);
    assert(removed_all == 1 && added == LAB_MDNS_MAX_ADDRESSES && last_added[15] == 11);
    lab_srp_mdns_addresses(ot, IF, list, 5);
    assert(removed_all == 2 && added == LAB_MDNS_MAX_ADDRESSES + 1 && last_added[0] == 0xfe);
    lab_srp_mdns_addresses(ot, IF, NULL, 0); // link lost every address
    assert(removed_all == 3 && added == LAB_MDNS_MAX_ADDRESSES + 1);

    lab_srp_status(ot); // includes the mDNS line

    // An external disable revokes the grant. A later foreign enable fails.
    assert(otMdnsSetEnabled(ot, false, IF) == OT_ERROR_NONE && closes == 1);
    assert(otMdnsSetEnabled(ot, true, IF) == OT_ERROR_FAILED && opens == 2);
    unsigned before = enables;
    lab_srp_mdns_stop(ot);
    assert(enables == before && !lab_srp_mdns_start(ot));
    assert(otMdnsSetEnabled(ot, false, IF) == OT_ERROR_NONE);
    rx(IF, peer, 5353, 100);
    assert(received == 2 && !live);

    // Stopping the lab SRP server stops lab mDNS first.
    assert(lab_srp_mdns_start(ot) && opens == 3);
    lab_srp_stop(ot);
    assert(!enabled && closes == 2 && !lab_srp_owned(ot));
    assert(!lab_srp_mdns_start(ot) && opens == 3);

    // A server disabled behind the lab's back blocks a new start.
    assert(lab_srp_start(ot) && lab_srp_mdns_start(ot) && opens == 4);
    lab_srp_mdns_stop(ot);
    lab_srp_mdns_stop(ot);
    assert(!enabled && closes == 3);
    test_srp_set_state(OT_SRP_SERVER_STATE_DISABLED);
    assert(!lab_srp_mdns_start(ot) && opens == 4);
    assert(lab_srp_mdns_bind(NULL, 0) && !lab_srp_mdns_start(ot));
    lab_srp_mdns_status(ot);
    // SRP disabled elsewhere must immediately block traffic and a repeat start.
    assert(lab_srp_mdns_bind(&fake, IF));
    assert(lab_srp_start(ot) && lab_srp_mdns_start(ot));
    test_srp_set_state(OT_SRP_SERVER_STATE_DISABLED);
    unsigned sent_before = sends;
    otPlatMdnsSendMulticast(ot, dns(100), IF);
    rx(IF, peer, 5353, 100);
    assert(sends == sent_before && received == 2);
    assert(!lab_srp_mdns_start(ot) && !enabled && closes == 4);
    // Automatic takeover may retain the same interface without a disable.
    assert(lab_srp_start(ot) && lab_srp_mdns_start(ot));
    automatic = true;
    otPlatMdnsSendMulticast(ot, dns(100), IF);
    assert(enabled && sends == sent_before && closes == 5);
    lab_srp_stop(ot);
    assert(enabled && closes == 5);
    automatic = false;
    assert(otMdnsSetEnabled(ot, false, IF) == OT_ERROR_NONE);
    assert(!live);

    // Regression 1: SRP loss observed on TX must immediately close and fence
    // the session so a later SRP restart cannot silently resume stale records.
    assert(lab_srp_start(ot) && lab_srp_mdns_start(ot));
    unsigned closes_before = closes, opens_before = opens, enables_before = enables;
    sent_before = sends;
    test_srp_set_state(OT_SRP_SERVER_STATE_DISABLED);
    otPlatMdnsSendMulticast(ot, dns(100), IF);
    assert(closes == closes_before + 1 && sends == sent_before && enabled);
    assert(otPlatMdnsSetListeningEnabled(ot, true, IF) == OT_ERROR_FAILED && opens == opens_before);
    assert(!lab_srp_mdns_bind(NULL, 0)); // fenced core still needs teardown
    assert(lab_srp_start(ot));           // SRP returns without explicit mDNS restart
    otPlatMdnsSendMulticast(ot, dns(100), IF);
    otPlatMdnsSendUnicast(ot, dns(100), &to);
    // Restarting SRP retires the fenced core. Only an explicit mDNS
    // request may open a new socket and enable publication again.
    assert(sends == sent_before && !enabled && enables == enables_before + 1);
    assert(closes == closes_before + 1 && opens == opens_before);
    assert(lab_srp_mdns_start(ot) && enables == enables_before + 2 && opens == opens_before + 1 && enabled);
    otPlatMdnsSendMulticast(ot, dns(100), IF);
    assert(sends == sent_before + 1);

    // Regression 2: SRP loss observed via RX, addresses or status fences/stops cleanly.
    test_srp_set_state(OT_SRP_SERVER_STATE_DISABLED);
    unsigned rx_before = received, rem_before = removed_all, add_before = added;
    closes_before = closes;
    rx(IF, peer, 5353, 100);
    assert(!enabled && closes == closes_before + 1 && received == rx_before);

    assert(lab_srp_start(ot) && lab_srp_mdns_start(ot));
    test_srp_set_state(OT_SRP_SERVER_STATE_DISABLED);
    closes_before = closes;
    lab_srp_mdns_addresses(ot, IF, &peer, 1);
    assert(!enabled && closes == closes_before + 1 && removed_all == rem_before && added == add_before);

    assert(lab_srp_start(ot) && lab_srp_mdns_start(ot));
    test_srp_set_state(OT_SRP_SERVER_STATE_DISABLED);
    closes_before = closes;
    sent_before = sends;
    lab_srp_mdns_status(ot); // closes socket and fences without disabling OT core
    assert(enabled && closes == closes_before + 1);
    assert(lab_srp_start(ot));
    otPlatMdnsSendMulticast(ot, dns(100), IF);
    assert(sends == sent_before);
    lab_srp_mdns_stop(ot);
    assert(!enabled && closes == closes_before + 1);

    // Regression 3: Failed disable during stop or start rollback must never leak an open socket.
    assert(lab_srp_mdns_start(ot));
    closes_before = closes;
    fail_disable = true;
    lab_srp_mdns_stop(ot);
    assert(closes == closes_before + 1 && enabled);
    assert(lab_srp_mdns_bind(NULL, 0));
    fail_disable = false;
    assert(otMdnsSetEnabled(ot, false, IF) == OT_ERROR_NONE && !enabled);
    assert(lab_srp_mdns_bind(&fake, IF));

    opens_before = opens;
    closes_before = closes;
    fail_enable_after_open = true;
    fail_disable = true;
    assert(!lab_srp_mdns_start(ot) && opens == opens_before + 1 && closes == closes_before + 1);
    assert(lab_srp_mdns_bind(NULL, 0));
    fail_enable_after_open = false;
    fail_disable = false;
    assert(otMdnsSetEnabled(ot, false, IF) == OT_ERROR_NONE && !enabled);
    assert(lab_srp_mdns_bind(&fake, IF));

    // Regression 4: Re-entrant callbacks inside backend->open() must not corrupt ownership.
    rx_before = received;
    rem_before = removed_all;
    reenter_open = true;
    assert(lab_srp_mdns_start(ot) && enabled);
    reenter_open = false;
    assert(received == rx_before && removed_all == rem_before);
    sent_before = sends;
    otPlatMdnsSendMulticast(ot, dns(100), IF);
    assert(sends == sent_before + 1);

    // Regression 5: Stale/foreign enable while listening must revoke socket on auto takeover or SRP loss.
    closes_before = closes;
    automatic = true;
    assert(otPlatMdnsSetListeningEnabled(ot, true, IF) == OT_ERROR_FAILED && closes == closes_before + 1 && enabled);
    automatic = false;
    assert(otMdnsSetEnabled(ot, false, IF) == OT_ERROR_NONE && !enabled);

    assert(lab_srp_mdns_start(ot));
    closes_before = closes;
    test_srp_set_state(OT_SRP_SERVER_STATE_DISABLED);
    assert(otPlatMdnsSetListeningEnabled(ot, true, IF) == OT_ERROR_FAILED && closes == closes_before + 1 && enabled);
    lab_srp_mdns_stop(ot);
    assert(!enabled && closes == closes_before + 1);

    // Regression 6: Callbacks from a mismatched otInstance cannot hijack or disrupt active session.
    otInstance *other_ot = (otInstance *)&other_ot;
    assert(lab_srp_start(ot) && lab_srp_mdns_start(ot));
    closes_before = closes;
    sent_before = sends;
    rx_before = received;
    rem_before = removed_all;
    assert(otPlatMdnsSetListeningEnabled(other_ot, false, IF) == OT_ERROR_NONE && closes == closes_before);
    assert(otPlatMdnsSetListeningEnabled(other_ot, true, IF) == OT_ERROR_FAILED && closes == closes_before);
    assert(!lab_srp_owned(other_ot) && !lab_srp_start(other_ot));
    lab_srp_stop(other_ot);
    assert(lab_srp_owned(ot) && lab_srp_mdns_active(ot));
    assert(!lab_srp_mdns_start(other_ot));
    lab_srp_mdns_stop(other_ot);
    otPlatMdnsSendMulticast(other_ot, dns(100), IF);
    otPlatMdnsSendUnicast(other_ot, dns(100), &to);
    lab_srp_mdns_rx(other_ot, IF, peer, 5353, false, payload, 100);
    lab_srp_mdns_addresses(other_ot, IF, &peer, 1);
    assert(enabled && closes == closes_before && sends == sent_before && received == rx_before && removed_all == rem_before);
    otPlatMdnsSendMulticast(ot, dns(100), IF);
    rx(IF, peer, 5353, 100);
    assert(sends == sent_before + 1 && received == rx_before + 1);

    // Regression 7: Duplicate IPv6 addresses are deduplicated before the 8-address cap,
    // and malformed (NULL, count > 0) does not wipe existing addresses.
    uint8_t dup_list[12][16];
    for (int i = 0; i < 4; i++) memcpy(dup_list[i], peer, 16);
    for (int i = 4; i < 6; i++) {
        memcpy(dup_list[i], global, 16);
        dup_list[i][15] = 2;
    }
    for (int i = 6; i < 12; i++) {
        memcpy(dup_list[i], global, 16);
        dup_list[i][15] = (uint8_t)(i - 3); // 3..8
    }
    rem_before = removed_all;
    add_before = added;
    lab_srp_mdns_addresses(ot, IF, dup_list, 12);
    assert(removed_all == rem_before + 1 && added == add_before + LAB_MDNS_MAX_ADDRESSES && last_added[15] == 8);
    lab_srp_mdns_addresses(ot, IF, NULL, 3);
    assert(removed_all == rem_before + 1 && added == add_before + LAB_MDNS_MAX_ADDRESSES);
    lab_srp_mdns_addresses(ot, IF, NULL, 0);
    assert(removed_all == rem_before + 2);

    // Regression 8: Reconnect onto a renumbered interface rejects stale ifindex traffic.
    lab_srp_mdns_stop(ot);
    expected_if = IF + 1;
    assert(lab_srp_mdns_bind(&fake, expected_if) && lab_srp_mdns_start(ot));
    sent_before = sends;
    rx_before = received;
    rem_before = removed_all;
    otPlatMdnsSendMulticast(ot, dns(100), IF);
    rx(IF, peer, 5353, 100);
    lab_srp_mdns_addresses(ot, IF, &peer, 1);
    assert(sends == sent_before && received == rx_before && removed_all == rem_before);
    otPlatMdnsSendMulticast(ot, dns(100), expected_if);
    rx(expected_if, peer, 5353, 100);
    lab_srp_mdns_addresses(ot, expected_if, &peer, 1);
    assert(sends == sent_before + 1 && received == rx_before + 1 && removed_all == rem_before + 1);
    // The server changed ports between polls. The first send must fence
    // the old publisher without disabling the replacement Thread server.
    test_srp_set_state(OT_SRP_SERVER_STATE_RUNNING);
    assert(lab_srp_owned(ot));
    test_srp_set_port(53536);
    sent_before = sends;
    closes_before = closes;
    otPlatMdnsSendMulticast(ot, dns(100), expected_if);
    assert(sends == sent_before && closes == closes_before + 1 && !lab_srp_owned(ot));
    lab_srp_stop(ot);
    assert(otSrpServerGetState(ot) == OT_SRP_SERVER_STATE_RUNNING);
    assert(!enabled && !live);
#ifdef LAB_SRP_INTERPOSE
    test_external_srp_control();
    test_external_mdns_control();
#endif
    puts("PASS  Lab mDNS socket binding stays closed until bound and started");
    return 0;
}
