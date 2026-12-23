#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <arpa/inet.h>
#include "policy.h"
#include "eligibility.h"

static void address(uint8_t *out, const char *ip)
{
    assert(inet_pton(AF_INET6, ip, out) == 1);
}

static void build_echo(uint8_t out[48], uint8_t type, const char *src, const char *dst)
{
    memset(out, 0, 48);
    out[0] = 0x60;
    out[5] = 8;
    out[6] = 58;
    out[7] = 64;
    address(out + 8, src);
    address(out + 24, dst);
    out[40] = type;
}

static void check_reverse_packet(enum link from, enum link to, const uint8_t original[48])
{
    uint8_t pkt[48];
    memcpy(pkt, original, sizeof(pkt));
    for (unsigned ttl = 0; ttl <= 2; ttl++) {
        pkt[7] = ttl;
        assert(echo_route(from, pkt, 48) == (ttl == 2 ? to : OTHER));
    }
    pkt[5] = 7;
    assert(echo_route(from, pkt, 48) == OTHER);
    pkt[4] = 4;
    pkt[5] = 216;
    assert(echo_route(from, pkt, 1280) == to);
    assert(echo_route(from, pkt, 1279) == OTHER);
    pkt[5]++;
    assert(echo_route(from, pkt, 1281) == OTHER);

    // Mutate each checked header field, the full wired address, and
    // the Thread prefix. Only manual grants allow the Thread IID to vary.
    for (unsigned i = 0; i < 42; i++) {
        if ((i >= 1 && i <= 3) || i == 7) continue;
        if (lab_reverse_enabled() &&
            (from == THREAD ? (i >= 16 && i < 24) : (i >= 32 && i < 40))) continue;
        memcpy(pkt, original, sizeof(pkt));
        pkt[i] ^= 0xff;
        assert(echo_route(from, pkt, 48) == OTHER);
    }
    memcpy(pkt, original, sizeof(pkt));
    const uint8_t bad_next[] = {6, 17, 44, 59};
    for (unsigned i = 0; i < sizeof(bad_next); i++) {
        pkt[6] = bad_next[i];
        assert(echo_route(from, pkt, 48) == OTHER);
    }
    pkt[6] = 58;
    const uint8_t bad_types[] = {1, 2, 3, 133, 134, 135, 136};
    for (unsigned i = 0; i < sizeof(bad_types); i++) {
        pkt[40] = bad_types[i];
        assert(echo_route(from, pkt, 48) == OTHER);
    }
}

static void test_manual_reverse(void)
{
    static const char *const peer = "fd5a:33b4:1701:2:1234:5678:ab00:cdef";
    static const char *const peer2 = "fd5a:33b4:1701:2::1";
    static const char *const host = "fd5a:33b4:1701:1::2";
    uint8_t fwd_req[48], fwd_rep[48], rev_req[48], rev_rep[48], pkt[48];

    build_echo(fwd_req, 128, host, peer);
    build_echo(fwd_rep, 129, peer, host);
    build_echo(rev_req, 128, peer, host);
    build_echo(rev_rep, 129, host, peer);

    // Default off: forward flow works, reverse echo request and reply are denied.
    assert(!lab_reverse_enabled());
    assert(echo_route(ETHERNET, fwd_req, 48) == THREAD);
    assert(echo_route(THREAD, fwd_rep, 48) == ETHERNET);
    assert(echo_route(THREAD, rev_req, 48) == OTHER);
    assert(echo_route(ETHERNET, rev_rep, 48) == OTHER);

    // Enable only for the current session.
    lab_reverse_arm(lab_generation());
    assert(lab_reverse_enabled());

    // Forward flow remains unchanged while reverse is enabled.
    assert(echo_route(ETHERNET, fwd_req, 48) == THREAD);
    assert(echo_route(THREAD, fwd_rep, 48) == ETHERNET);

    // Reverse echo request (Thread lab /64 -> manual Ethernet ::2) and reply inverse.
    assert(echo_route(THREAD, rev_req, 48) == ETHERNET);
    assert(echo_route(THREAD, rev_req, 60) == ETHERNET); // padding
    assert(echo_route(ETHERNET, rev_req, 48) == OTHER);
    assert(echo_route(OTHER, rev_req, 48) == OTHER);
    assert(echo_route(THREAD, rev_req, 47) == OTHER);

    assert(echo_route(ETHERNET, rev_rep, 48) == THREAD);
    assert(echo_route(ETHERNET, rev_rep, 60) == THREAD); // padding
    assert(echo_route(THREAD, rev_rep, 48) == OTHER);
    assert(echo_route(OTHER, rev_rep, 48) == OTHER);
    assert(echo_route(ETHERNET, rev_rep, 47) == OTHER);

    // Any IID in the Thread lab /64 is permitted.
    build_echo(pkt, 128, peer2, host);
    assert(echo_route(THREAD, pkt, 48) == ETHERNET);
    build_echo(pkt, 129, host, peer2);
    assert(echo_route(ETHERNET, pkt, 48) == THREAD);

    check_reverse_packet(THREAD, ETHERNET, rev_req);
    check_reverse_packet(ETHERNET, THREAD, rev_rep);

    // Only manual Ethernet ::2 is allowed; router ::1, other LAN hosts, foreign,
    // link-local, multicast and same-link addresses are denied.
    static const char *const bad_eth[] = {
        "fd5a:33b4:1701:1::1",
        "fd5a:33b4:1701:1::3",
        "fd5a:33b4:1701:1::",
        "fd5a:33b4:1701:2::2",
        "fd00:55::2",
        "2001:db8::2",
        "fe80::2",
        "ff02::1",
    };
    for (unsigned i = 0; i < sizeof(bad_eth) / sizeof(bad_eth[0]); i++) {
        build_echo(pkt, 128, peer, bad_eth[i]);
        assert(echo_route(THREAD, pkt, 48) == OTHER);
        build_echo(pkt, 129, bad_eth[i], peer);
        assert(echo_route(ETHERNET, pkt, 48) == OTHER);
    }

    // Foreign, LAN, link-local and multicast Thread addresses are denied.
    static const char *const bad_thread[] = {
        "fd5a:33b4:1701:3::1",
        "fd5a:33b4:1701:1::2",
        "fd5a:33b4:1701:1::1",
        "fd00:42::1234",
        "2001:db8::1",
        "fe80::1",
        "ff02::1",
    };
    for (unsigned i = 0; i < sizeof(bad_thread) / sizeof(bad_thread[0]); i++) {
        build_echo(pkt, 128, bad_thread[i], host);
        assert(echo_route(THREAD, pkt, 48) == OTHER);
        build_echo(pkt, 129, host, bad_thread[i]);
        assert(echo_route(ETHERNET, pkt, 48) == OTHER);
    }

    // Explicit disable restores default denial while preserving forward flow.
    lab_reverse_off();
    assert(!lab_reverse_enabled());
    assert(echo_route(THREAD, rev_req, 48) == OTHER);
    assert(echo_route(ETHERNET, rev_rep, 48) == OTHER);
    assert(echo_route(ETHERNET, fwd_req, 48) == THREAD);
    assert(echo_route(THREAD, fwd_rep, 48) == ETHERNET);

    // Policy invalidation and Ethernet link loss both clear volatile reverse opt-in.
    lab_reverse_arm(lab_generation());
    assert(lab_reverse_enabled());
    lab_invalidate();
    assert(!lab_reverse_enabled());
    assert(echo_route(THREAD, rev_req, 48) == OTHER);
    assert(echo_route(ETHERNET, rev_rep, 48) == OTHER);

    lab_reverse_arm(lab_generation());
    assert(lab_reverse_enabled());
    lab_link_down();
    assert(!lab_reverse_enabled());
    assert(echo_route(THREAD, rev_req, 48) == OTHER);
    assert(echo_route(ETHERNET, rev_rep, 48) == OTHER);

    // Leave reverse enabled to verify lab_begin_auto() clears it.
    lab_reverse_arm(lab_generation());
    assert(lab_reverse_enabled());
    puts("PASS  manual-only reverse echo opt-in, validation and resets");
}

static void build_port(uint8_t out[48], uint8_t proto, const char *src, const char *dst,
                       unsigned sport, unsigned dport)
{
    memset(out, 0, 48);
    out[0] = 0x60;
    out[5] = proto == SERVICE_TCP ? 20 : 8;
    out[6] = proto;
    out[7] = 64;
    address(out + 8, src);
    address(out + 24, dst);
    out[40] = sport >> 8;
    out[41] = (uint8_t)sport;
    out[42] = dport >> 8;
    out[43] = (uint8_t)dport;
    if (proto == SERVICE_UDP) {
        out[45] = 8;
        out[47] = 1;
    }
}

static void set_service_length(uint8_t pkt[48], unsigned length)
{
    unsigned payload = length - 40u;
    pkt[4] = (uint8_t)(payload >> 8);
    pkt[5] = (uint8_t)payload;
    if (pkt[6] == SERVICE_UDP) {
        pkt[44] = pkt[4];
        pkt[45] = pkt[5];
    }
}

static void check_service_mtu(const uint8_t req[48], const uint8_t rep[48])
{
    uint8_t pkt[48];

    // Policy admits 1280 bytes in both directions for each tested mesh MTU.
    memcpy(pkt, req, 48);
    set_service_length(pkt, 1280);
    assert(service_route(ETHERNET, pkt, 1280, 1280) == THREAD);
    assert(service_route(ETHERNET, pkt, 1280, 0) == THREAD);
    assert(service_route(ETHERNET, pkt, 1280, 1500) == THREAD);
    assert(service_route(ETHERNET, pkt, 1279, 1280) == OTHER);

    memcpy(pkt, rep, 48);
    set_service_length(pkt, 1280);
    assert(service_route(THREAD, pkt, 1280, 1280) == ETHERNET);
    assert(service_route(THREAD, pkt, 1280, 0) == ETHERNET);
    assert(service_route(THREAD, pkt, 1280, 1500) == ETHERNET);
    assert(service_route(THREAD, pkt, 1279, 1280) == OTHER);

    // 1281..1500 bytes are admitted only from Ethernet while the mesh MTU is 1280
    // so lwIP can return Packet Too Big. Oversize replies are always dropped.
    static const unsigned oversize[] = {1281, 1500};
    for (unsigned i = 0; i < sizeof(oversize) / sizeof(oversize[0]); i++) {
        unsigned len = oversize[i];
        memcpy(pkt, req, 48);
        set_service_length(pkt, len);
        assert(service_route(ETHERNET, pkt, len, 1280) == THREAD);
        assert(service_route(ETHERNET, pkt, len - 1, 1280) == OTHER);
        assert(service_route(ETHERNET, pkt, len, 0) == OTHER);
        assert(service_route(ETHERNET, pkt, len, 1279) == OTHER);
        assert(service_route(ETHERNET, pkt, len, 1281) == OTHER);
        assert(service_route(ETHERNET, pkt, len, 1500) == OTHER);

        memcpy(pkt, rep, 48);
        set_service_length(pkt, len);
        assert(service_route(THREAD, pkt, len, 1280) == OTHER);
        assert(service_route(THREAD, pkt, len, 0) == OTHER);
        assert(service_route(THREAD, pkt, len, 1500) == OTHER);
    }

    // Packets above 1500 bytes are always refused in both directions.
    memcpy(pkt, req, 48);
    set_service_length(pkt, 1501);
    assert(service_route(ETHERNET, pkt, 1501, 1280) == OTHER);
    memcpy(pkt, rep, 48);
    set_service_length(pkt, 1501);
    assert(service_route(THREAD, pkt, 1501, 1280) == OTHER);
}

static void grant_service(uint8_t proto, uint16_t port)
{
    lab_service_arm(lab_generation(), proto, port);
}

static void test_manual_service(void)
{
    static const char *const peer = "fd5a:33b4:1701:2:1234:5678:ab00:cdef";
    static const char *const host = "fd5a:33b4:1701:1::2";
    uint8_t req[48], rep[48], pkt[48], proto;
    uint16_t port;

    // Off by default. Port zero and other protocols are never granted.
    lab_reverse_off();
    assert(!lab_service_enabled(&proto, &port));
    build_port(req, SERVICE_UDP, host, peer, 49152, 5683);
    build_port(rep, SERVICE_UDP, peer, host, 5683, 49152);
    assert(service_route(ETHERNET, req, 48, 1280) == OTHER);
    assert(service_route(THREAD, rep, 48, 1280) == OTHER);
    grant_service(SERVICE_UDP, 0);
    assert(!lab_service_enabled(NULL, NULL));
    grant_service(58, 5683);
    assert(!lab_service_enabled(NULL, NULL));

    // A service grant leaves reverse echo untouched, and vice versa.
    grant_service(SERVICE_UDP, 5683);
    assert(lab_service_enabled(&proto, &port) && proto == SERVICE_UDP && port == 5683);
    assert(!lab_reverse_enabled());
    lab_reverse_arm(lab_generation());
    assert(lab_reverse_enabled() && lab_service_enabled(NULL, NULL));
    lab_reverse_off();
    assert(lab_service_enabled(NULL, NULL));

    assert(service_route(ETHERNET, req, 48, 1280) == THREAD);
    assert(service_route(ETHERNET, req, 60, 1280) == THREAD); // padding
    assert(service_route(THREAD, rep, 48, 1280) == ETHERNET);
    assert(service_route(THREAD, rep, 60, 1280) == ETHERNET); // padding
    assert(service_route(THREAD, req, 48, 1280) == OTHER);
    assert(service_route(ETHERNET, rep, 48, 1280) == OTHER);
    assert(service_route(OTHER, req, 48, 1280) == OTHER);
    assert(service_route(OTHER, rep, 48, 1280) == OTHER);
    assert(service_route(ETHERNET, req, 47, 1280) == OTHER);
    assert(service_route(THREAD, rep, 47, 1280) == OTHER);
    // Echo policy is unaffected by the service grant.
    assert(echo_route(ETHERNET, req, 48) == OTHER);

    // The port rule is directional. The lwIP hook separately checks recent clients.
    build_port(pkt, SERVICE_UDP, host, peer, 49152, 5684);
    assert(service_route(ETHERNET, pkt, 48, 1280) == OTHER);
    build_port(pkt, SERVICE_UDP, peer, host, 5684, 49152);
    assert(service_route(THREAD, pkt, 48, 1280) == OTHER);
    build_port(pkt, SERVICE_UDP, host, peer, 5683, 49152);
    assert(service_route(ETHERNET, pkt, 48, 1280) == OTHER);
    build_port(pkt, SERVICE_UDP, peer, host, 49152, 5683);
    assert(service_route(THREAD, pkt, 48, 1280) == OTHER);
    build_port(pkt, SERVICE_TCP, host, peer, 49152, 5683);
    assert(service_route(ETHERNET, pkt, 48, 1280) == OTHER);
    build_port(pkt, SERVICE_TCP, peer, host, 5683, 49152);
    assert(service_route(THREAD, pkt, 48, 1280) == OTHER);
    build_port(pkt, SERVICE_UDP, host, peer, 0, 5683);
    assert(service_route(ETHERNET, pkt, 48, 1280) == OTHER);
    build_port(pkt, SERVICE_UDP, peer, host, 5683, 0);
    assert(service_route(THREAD, pkt, 48, 1280) == OTHER);

    // Header validation: hop limit, lengths, UDP length, version, extension headers.
    const uint8_t bad_next[] = {0, 6, 43, 44, 58, 59, 60};
    for (unsigned dir = 0; dir < 2; dir++) {
        enum link from = dir == 0 ? ETHERNET : THREAD;
        enum link to = dir == 0 ? THREAD : ETHERNET;
        const uint8_t *base = dir == 0 ? req : rep;
        memcpy(pkt, base, 48);
        for (unsigned ttl = 0; ttl <= 2; ttl++) {
            pkt[7] = ttl;
            assert(service_route(from, pkt, 48, 1280) == to);
        }
        memcpy(pkt, base, 48);
        pkt[5] = 7;
        assert(service_route(from, pkt, 48, 1280) == OTHER);
        pkt[45] = 7;
        assert(service_route(from, pkt, 48, 1280) == OTHER);
        memcpy(pkt, base, 48);
        pkt[47] = 0;
        assert(service_route(from, pkt, 48, 1280) == OTHER);
        memcpy(pkt, base, 48);
        pkt[45] = 9;
        assert(service_route(from, pkt, 48, 1280) == OTHER);
        for (unsigned i = 0; i < sizeof(bad_next); i++) {
            memcpy(pkt, base, 48);
            pkt[6] = bad_next[i];
            assert(service_route(from, pkt, 48, 1280) == OTHER);
        }
        memcpy(pkt, base, 48);
        pkt[0] = 0x40;
        assert(service_route(from, pkt, 48, 1280) == OTHER);
    }
    check_service_mtu(req, rep);

    // Only the fixed wired host ::2 and Thread /64 peers.
    static const char *const bad_eth[] = {
        "fd5a:33b4:1701:1::1", "fd5a:33b4:1701:1::3", "fd5a:33b4:1701:2::2",
        "2001:db8::2", "fe80::2", "ff02::1",
    };
    for (unsigned i = 0; i < sizeof(bad_eth) / sizeof(bad_eth[0]); i++) {
        build_port(pkt, SERVICE_UDP, bad_eth[i], peer, 49152, 5683);
        assert(service_route(ETHERNET, pkt, 48, 1280) == OTHER);
        build_port(pkt, SERVICE_UDP, peer, bad_eth[i], 5683, 49152);
        assert(service_route(THREAD, pkt, 48, 1280) == OTHER);
    }
    static const char *const bad_thread[] = {
        "fd5a:33b4:1701:3::1", "fd5a:33b4:1701:1::2", "2001:db8::1", "fe80::1", "ff02::1",
    };
    for (unsigned i = 0; i < sizeof(bad_thread) / sizeof(bad_thread[0]); i++) {
        build_port(pkt, SERVICE_UDP, host, bad_thread[i], 49152, 5683);
        assert(service_route(ETHERNET, pkt, 48, 1280) == OTHER);
        build_port(pkt, SERVICE_UDP, bad_thread[i], host, 5683, 49152);
        assert(service_route(THREAD, pkt, 48, 1280) == OTHER);
    }

    // TCP needs a full 20-byte header; replacing the grant drops UDP.
    uint8_t tcp_req[48], tcp_rep[48];
    grant_service(SERVICE_TCP, 8080);
    assert(lab_service_enabled(&proto, &port) && proto == SERVICE_TCP && port == 8080);
    assert(service_route(ETHERNET, req, 48, 1280) == OTHER);
    assert(service_route(THREAD, rep, 48, 1280) == OTHER);
    build_port(tcp_req, SERVICE_TCP, host, peer, 49152, 8080);
    build_port(tcp_rep, SERVICE_TCP, peer, host, 8080, 49152);
    assert(service_route(ETHERNET, tcp_req, 60, 1280) == THREAD);
    assert(service_route(ETHERNET, tcp_req, 59, 1280) == OTHER);
    memcpy(pkt, tcp_req, 48);
    pkt[5] = 19;
    assert(service_route(ETHERNET, pkt, 60, 1280) == OTHER);
    assert(service_route(THREAD, tcp_rep, 60, 1280) == ETHERNET);
    assert(service_route(THREAD, tcp_rep, 59, 1280) == OTHER);
    assert(service_route(ETHERNET, tcp_rep, 60, 1280) == OTHER);
    assert(service_route(OTHER, tcp_rep, 60, 1280) == OTHER);
    memcpy(pkt, tcp_rep, 48);
    pkt[5] = 19;
    assert(service_route(THREAD, pkt, 60, 1280) == OTHER);
    build_port(pkt, SERVICE_TCP, peer, host, 8081, 49152);
    assert(service_route(THREAD, pkt, 60, 1280) == OTHER);
    build_port(pkt, SERVICE_TCP, peer, host, 49152, 8080);
    assert(service_route(THREAD, pkt, 60, 1280) == OTHER);
    build_port(pkt, SERVICE_TCP, peer, host, 8080, 0);
    assert(service_route(THREAD, pkt, 60, 1280) == OTHER);
    build_port(pkt, SERVICE_UDP, peer, host, 8080, 49152);
    assert(service_route(THREAD, pkt, 48, 1280) == OTHER);
    check_service_mtu(tcp_req, tcp_rep);
    memcpy(pkt, tcp_rep, 48);

    // Off, invalidation and link loss all clear the grant.
    lab_service_off();
    assert(!lab_service_enabled(NULL, NULL));
    assert(service_route(THREAD, pkt, 60, 1280) == OTHER);
    grant_service(SERVICE_TCP, 8080);
    lab_invalidate();
    assert(!lab_service_enabled(NULL, NULL));
    assert(service_route(THREAD, pkt, 60, 1280) == OTHER);
    grant_service(SERVICE_TCP, 8080);
    lab_link_down();
    assert(!lab_service_enabled(NULL, NULL));
    // A grant for a stale session is never active.
    lab_service_arm(lab_generation() - 1, SERVICE_TCP, 8080);
    assert(!lab_service_enabled(NULL, NULL));

    // Leave a grant active to verify lab_begin_auto() clears it.
    grant_service(SERVICE_UDP, 5683);
    assert(lab_service_enabled(NULL, NULL));
    puts("PASS  manual-only UDP/TCP service opt-in, port, host, header checks and resets");
}

static void test_auto_reverse_policy(void)
{
    uint8_t lan[16], mesh[16], pkt[48];

    // The manual shortcut never grants automatic reverse transit.
    assert(!lab_reverse_enabled());
    assert(!lab_service_enabled(NULL, NULL));
    grant_service(SERVICE_UDP, 5683);
    assert(!lab_service_enabled(NULL, NULL));
    lab_reverse_arm(lab_generation());
    assert(!lab_reverse_enabled());

    address(lan, "fd00:55::abcd");
    address(mesh, "fd00:42::1234");
    lab_auto_routes(lab_generation(), lan, mesh);

    // Forward automatic flow remains permitted.
    build_echo(pkt, 128, "fd00:55::abcd", "fd00:42::1234");
    assert(echo_route(ETHERNET, pkt, 48) == THREAD);
    build_echo(pkt, 129, "fd00:42::1234", "fd00:55::abcd");
    assert(echo_route(THREAD, pkt, 48) == ETHERNET);

    // Reverse automatic echo request and reply are denied.
    build_echo(pkt, 128, "fd00:42::1234", "fd00:55::abcd");
    assert(echo_route(THREAD, pkt, 48) == OTHER);
    build_echo(pkt, 129, "fd00:55::abcd", "fd00:42::1234");
    assert(echo_route(ETHERNET, pkt, 48) == OTHER);
    build_echo(pkt, 128, "fd00:42::1234", "fd00:55::2");
    assert(echo_route(THREAD, pkt, 48) == OTHER);
    build_echo(pkt, 129, "fd00:55::2", "fd00:42::1234");
    assert(echo_route(ETHERNET, pkt, 48) == OTHER);

    // Manual lab prefixes are also denied for reverse in automatic mode, even
    // if automatic routes happen to install the same /64 prefixes.
    build_echo(pkt, 128, "fd5a:33b4:1701:2::1", "fd5a:33b4:1701:1::2");
    assert(echo_route(THREAD, pkt, 48) == OTHER);
    build_echo(pkt, 129, "fd5a:33b4:1701:1::2", "fd5a:33b4:1701:2::1");
    assert(echo_route(ETHERNET, pkt, 48) == OTHER);

    address(lan, "fd5a:33b4:1701:1::2");
    address(mesh, "fd5a:33b4:1701:2::1");
    lab_auto_routes(lab_generation(), lan, mesh);
    lab_reverse_arm(lab_generation());
    assert(!lab_reverse_enabled());
    build_echo(pkt, 128, "fd5a:33b4:1701:1::2", "fd5a:33b4:1701:2::1");
    assert(echo_route(ETHERNET, pkt, 48) == THREAD);
    build_echo(pkt, 129, "fd5a:33b4:1701:2::1", "fd5a:33b4:1701:1::2");
    assert(echo_route(THREAD, pkt, 48) == ETHERNET);
    build_echo(pkt, 128, "fd5a:33b4:1701:2::1", "fd5a:33b4:1701:1::2");
    assert(echo_route(THREAD, pkt, 48) == OTHER);
    build_echo(pkt, 129, "fd5a:33b4:1701:1::2", "fd5a:33b4:1701:2::1");
    assert(echo_route(ETHERNET, pkt, 48) == OTHER);

    build_port(pkt, SERVICE_UDP, "fd5a:33b4:1701:1::2", "fd5a:33b4:1701:2::1", 49152, 5683);
    assert(service_route(ETHERNET, pkt, 48, 1280) == OTHER);
    build_port(pkt, SERVICE_UDP, "fd5a:33b4:1701:2::1", "fd5a:33b4:1701:1::2", 5683, 49152);
    assert(service_route(THREAD, pkt, 48, 1280) == OTHER);
    lab_auto_routes(lab_generation(), NULL, NULL);
    assert(!lab_pair_arm(lab_generation(), lan, mesh));
    lab_auto_routes(lab_generation(), lan, mesh);
    assert(!lab_pair_arm(lab_generation(), mesh, lan));
    assert(lab_pair_arm(lab_generation(), lan, mesh));
    assert(!lab_reverse_enabled() && lab_pair_enabled());
    assert(service_route(THREAD, pkt, 48, 1280) == OTHER);
    build_port(pkt, SERVICE_UDP, "fd5a:33b4:1701:1::2", "fd5a:33b4:1701:2::1", 49152, 5683);
    assert(service_route(ETHERNET, pkt, 48, 1280) == OTHER);
    build_echo(pkt, 128, "fd5a:33b4:1701:2::1", "fd5a:33b4:1701:1::2");
    check_reverse_packet(THREAD, ETHERNET, pkt);
    build_echo(pkt, 129, "fd5a:33b4:1701:1::2", "fd5a:33b4:1701:2::1");
    check_reverse_packet(ETHERNET, THREAD, pkt);
    lab_auto_routes(lab_generation(), lan, mesh);
    assert(lab_pair_enabled());
    lan[7]++;
    lab_auto_routes(lab_generation(), lan, mesh);
    assert(!lab_pair_enabled());
    lab_auto_routes(lab_generation(), NULL, NULL);
    puts("PASS  automatic reverse echo requires a pair and never enables service forwarding");
}

static void check_matter_stats(uint64_t now, unsigned grants, unsigned remaining, unsigned peers)
{
    struct lab_matter_stats stats = lab_matter_stats(now);
    assert(stats.grants == grants);
    assert(stats.remaining_ms == remaining);
    assert(stats.peers == peers);
    assert(lab_matter_enabled(now) == (remaining != 0));
}

static void test_auto_matter_policy(void)
{
    uint8_t host[16], peer[16], pkt[48];
    address(host, "2001:db8:1::2");
    address(peer, "fd00:42::1234");
    unsigned session = lab_generation();
    uint64_t start = UINT32_MAX - 10u;
    assert(!lab_matter_arm(session, host, 5550, peer, start)); // routes withdrawn
    lab_auto_routes(session, host, peer);
    assert(!lab_matter_arm(session, host, 0, peer, start));
    assert(!lab_matter_arm(session, peer, 5550, host, start));
    check_matter_stats(start, 0, 0, 0);
    assert(lab_matter_arm(session, host, 5550, peer, start));
    check_matter_stats(start - 1, 1, 300000, 1);
    check_matter_stats(start + 299999, 1, 1, 1);
    check_matter_stats(start + 300000, 1, 0, 0);
    assert(!lab_service_enabled(NULL, NULL) && !lab_pair_enabled());
    build_port(pkt, SERVICE_UDP, "2001:db8:1::2", "fd00:42::1234", 5550, 5540);
    set_service_length(pkt, 1280);
    assert(matter_route(ETHERNET, pkt, 1280, start + 299999) == THREAD);
    assert(matter_route(ETHERNET, pkt, 1280, start + 300000) == OTHER);
    assert(matter_route(THREAD, pkt, 1280, start) == OTHER);
    assert(matter_route(ETHERNET, pkt, 1279, start) == OTHER);
    set_service_length(pkt, 1281);
    assert(matter_route(ETHERNET, pkt, 1281, start) == OTHER);
    set_service_length(pkt, 1280);
    pkt[6] = 44;
    assert(matter_route(ETHERNET, pkt, 1280, start) == OTHER);
    pkt[6] = SERVICE_UDP;
    pkt[47] = 0;
    assert(matter_route(ETHERNET, pkt, 1280, start) == OTHER);
    lab_link_down();
    assert(!lab_matter_enabled(start));
    check_matter_stats(start, 1, 0, 0);
    session = lab_generation();
    lab_auto_routes(session, host, peer);
    assert(!lab_matter_enabled(start));

    const char *invalid[] = {"fd00:1::", "fe80::1", "ff35::1", "::1"};
    for (unsigned i = 0; i < sizeof(invalid) / sizeof(invalid[0]); ++i) {
        address(host, invalid[i]);
        lab_auto_routes(session, host, peer);
        assert(!lab_matter_arm(session, host, 5550, peer, start));
    }
    lab_auto_routes(session, NULL, NULL);
    puts("PASS  Matter scope, packet limits, long uptime, absolute expiry and link revocation");
}

static void test_matter_peers(void)
{
    const char *host = "2001:db8:1::2";
    const char *peers[] = {"fd00:42::3", "fd00:42::4", "fd00:42::5"};
    uint8_t req[3][48], rep[3][48];
    for (unsigned i = 0; i < 3; i++) {
        build_port(req[i], SERVICE_UDP, host, peers[i], 5550, 5540);
        build_port(rep[i], SERVICE_UDP, peers[i], host, 5540, 5550);
    }
    const uint8_t *wired = req[0] + 8, *a = rep[0] + 8, *b = rep[1] + 8, *c = rep[2] + 8;
    unsigned session = lab_generation();
    uint64_t now = 100;
    unsigned grants = lab_matter_stats(now).grants;
    lab_auto_routes(session, wired, a);
    assert(lab_matter_arm_peers(session, wired, 5550, a, b, now));
    check_matter_stats(now, ++grants, 300000, 2);
    lab_auto_routes(session, wired, a);
    check_matter_stats(now + 250, grants, 299750, 2);
    for (unsigned i = 0; i < 3; i++) {
        // Replies may arrive first on an asymmetric path.
        assert(matter_route(THREAD, rep[i], 48, now) == (i < 2 ? ETHERNET : OTHER));
        assert(matter_route(ETHERNET, req[i], 48, now + 299999) == (i < 2 ? THREAD : OTHER));
        assert(matter_route(THREAD, rep[i], 48, now + 300000) == OTHER);
        assert(matter_route(ETHERNET, req[i], 48, now + 300000) == OTHER);
    }

    now += 300000;
    assert(lab_matter_arm_peers(session, wired, 5550, b, c, now));
    check_matter_stats(now, ++grants, 300000, 2);
    assert(matter_route(ETHERNET, req[0], 48, now) == OTHER);
    assert(matter_route(THREAD, rep[2], 48, now) == ETHERNET);
    uint8_t wrong[48];
    build_port(wrong, SERVICE_UDP, peers[2], host, 5540, 5551);
    assert(matter_route(THREAD, wrong, 48, now) == OTHER);
    build_port(wrong, SERVICE_UDP, "2001:db8:1::3", peers[2], 5550, 5540);
    assert(matter_route(ETHERNET, wrong, 48, now) == OTHER);
    build_port(wrong, SERVICE_UDP, host, peers[2], 5550, 5541);
    assert(matter_route(ETHERNET, wrong, 48, now) == OTHER);
    assert(lab_matter_arm(session, wired, 5550, a, now));
    check_matter_stats(now, ++grants, 300000, 1);
    assert(matter_route(THREAD, rep[0], 48, now) == ETHERNET);
    assert(matter_route(ETHERNET, req[1], 48, now) == OTHER);
    assert(matter_route(THREAD, rep[2], 48, now) == OTHER);

    // A failed replacement revokes the entire old grant, even if peer A is valid.
    uint8_t anycast[16], off_mesh[16];
    address(anycast, "fd00:42::");
    address(off_mesh, "fd00:43::3");
    const uint8_t *bad[] = {a, wired, anycast, off_mesh};
    for (unsigned i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        assert(lab_matter_arm_peers(session, wired, 5550, a, b, now));
        assert(!lab_matter_arm_peers(session, wired, 5550, a, bad[i], now));
        check_matter_stats(now, ++grants, 0, 0);
        assert(!lab_matter_enabled(now));
        assert(matter_route(ETHERNET, req[0], 48, now) == OTHER);
        assert(matter_route(THREAD, rep[1], 48, now) == OTHER);
    }
    assert(!lab_matter_arm_peers(session, wired, 5550, NULL, b, now));
    assert(!lab_matter_arm_peers(session, NULL, 5550, a, b, now));
    assert(!lab_matter_arm_peers(session, wired, 0, a, b, now));
    assert(!lab_matter_arm_peers(session, wired, 5550, a, b, UINT64_MAX));
    assert(!lab_matter_enabled(0));
    assert(lab_matter_arm_peers(session, wired, 5550, a, b, now));
    lab_auto_routes(session, wired, off_mesh);
    lab_auto_routes(session, wired, a);
    check_matter_stats(now, ++grants, 0, 0);
    assert(!lab_matter_enabled(now));
    assert(lab_matter_arm_peers(session, wired, 5550, a, b, now));
    lab_link_down();
    lab_auto_routes(lab_generation(), wired, a);
    assert(!lab_matter_enabled(now));
    assert(!lab_matter_arm_peers(session, wired, 5550, a, b, now));
    check_matter_stats(now, ++grants, 0, 0);
    session = lab_generation();
    assert(lab_matter_arm(session, wired, 5551, a, now));
    lab_service_off();
    check_matter_stats(now, ++grants, 0, 0);
    assert(lab_matter_arm(session, wired, 5551, a, now));
    lab_invalidate_if_current(session); // generation only, no service epoch change
    check_matter_stats(now, ++grants, 0, 0);
    lab_auto_routes(lab_generation(), NULL, NULL);
    puts("PASS  Matter peers share one controller, deadline and revocation with atomic replacement");
}

int main(void)
{
    assert(lab_role_allowed(OT_DEVICE_ROLE_LEADER, false));
    assert(lab_role_allowed(OT_DEVICE_ROLE_LEADER, true));
    assert(!lab_role_allowed(OT_DEVICE_ROLE_ROUTER, false));
    assert(lab_role_allowed(OT_DEVICE_ROLE_ROUTER, true));
    for (int mode = 0; mode <= 1; mode++) {
        assert(!lab_role_allowed(OT_DEVICE_ROLE_DISABLED, mode));
        assert(!lab_role_allowed(OT_DEVICE_ROLE_DETACHED, mode));
        assert(!lab_role_allowed(OT_DEVICE_ROLE_CHILD, mode));
    }
    assert(lab_transition(OT_CHANGED_THREAD_ROLE, OT_DEVICE_ROLE_DETACHED, true) == LAB_PAUSE);
    assert(lab_transition(OT_CHANGED_THREAD_ROLE, OT_DEVICE_ROLE_CHILD, true) == LAB_PAUSE);
    assert(lab_transition(OT_CHANGED_THREAD_ROLE, OT_DEVICE_ROLE_ROUTER, true) == LAB_RESUME);
    assert(lab_transition(OT_CHANGED_THREAD_ROLE, OT_DEVICE_ROLE_LEADER, true) == LAB_RESUME);
    assert(lab_transition(OT_CHANGED_THREAD_ROLE, OT_DEVICE_ROLE_DISABLED, true) == LAB_CANCEL);
    assert(lab_transition(OT_CHANGED_THREAD_ROLE, OT_DEVICE_ROLE_ROUTER, false) == LAB_CANCEL);
    assert(lab_transition(OT_CHANGED_THREAD_ROLE, OT_DEVICE_ROLE_LEADER, false) == LAB_KEEP);
    assert(lab_transition(OT_CHANGED_THREAD_ROLE | OT_CHANGED_ACTIVE_DATASET,
                          OT_DEVICE_ROLE_LEADER, true) == LAB_CANCEL);
    assert(lab_transition(OT_CHANGED_THREAD_PARTITION_ID, OT_DEVICE_ROLE_LEADER, true) == LAB_KEEP);
    assert(lab_transition(OT_CHANGED_THREAD_NETWORK_NAME, OT_DEVICE_ROLE_LEADER, true) == LAB_CANCEL);
    assert(lab_transition(OT_CHANGED_THREAD_EXT_PANID, OT_DEVICE_ROLE_ROUTER, true) == LAB_CANCEL);
    assert(lab_transition(OT_CHANGED_ACTIVE_DATASET, OT_DEVICE_ROLE_LEADER, false) == LAB_CANCEL);
    assert(lab_transition(OT_CHANGED_THREAD_ROLE, OT_DEVICE_ROLE_CHILD, false) == LAB_CANCEL);
    assert(lab_transition(OT_CHANGED_THREAD_ROLE, OT_DEVICE_ROLE_DETACHED, false) == LAB_CANCEL);
    otOperationalDatasetTlvs original = { .mLength = 3, .mTlvs = {1, 1, 10} };
    otOperationalDatasetTlvs restored = original;
    assert(lab_same_dataset(&original, &restored));
    restored.mTlvs[2]++;
    assert(!lab_same_dataset(&original, &restored));
    restored.mLength = 2;
    assert(!lab_same_dataset(&original, &restored));
    const uint8_t a[] = {1,2,3,4,5,6,7,8}, b[] = {1,2,3,4,5,6,7,9};
    const uint8_t prefix[] = {0xfd,1,2,3,4,5,7,8};
    assert(lab_local_prefix_matches(prefix, a));
    assert(!lab_local_prefix_matches(prefix, b));
    assert(!lab_local_prefix_matches((uint8_t[]){0xfc,1,2,3,4,5,7,8}, a));
    struct lab_partition partition = {0};
    assert(!lab_partition_ready(&partition, 1, false, 0));
    assert(!lab_partition_ready(&partition, 1, true, 5000));
    assert(!lab_partition_ready(&partition, 1, true, 7999));
    assert(lab_partition_ready(&partition, 1, true, 8000));
    assert(!lab_partition_ready(&partition, 2, true, 9000));
    assert(!lab_partition_ready(&partition, 2, false, 12000));
    assert(!lab_partition_ready(&partition, 2, true, 15000));
    assert(lab_partition_ready(&partition, 2, true, 18000));
    assert(!lab_takeover(&partition, 3, 18001));
    partition.qualified_router = true;
    assert(!lab_takeover(&partition, 2, 18001));
    assert(lab_takeover(&partition, 3, 18001));
    struct lab_partition isolated = partition;
    assert(!lab_takeover(&isolated, 4, 18100));
    assert(lab_partition_ready(&isolated, 3, false, 23000));
    assert(!lab_partition_ready(&isolated, 3, false, 23001));
    assert(!lab_partition_ready(&isolated, 3, true, 23002));
    assert(lab_partition_ready(&partition, 3, false, 18002));
    assert(lab_partition_ready(&partition, 3, true, 19000));
    assert(lab_partition_ready(&partition, 3, false, 19001));
    assert(lab_partition_ready(&partition, 3, true, 19501));
    assert(lab_partition_ready(&partition, 3, false, 20000));
    assert(lab_partition_ready(&partition, 3, false, 21499));
    assert(!lab_partition_ready(&partition, 3, false, 21500));
    // Exact grace-period expiry and re-qualification after withdrawal.
    struct lab_partition timed = {.tracking = true, .id = 10, .since_ms = 0, .qualified_router = true};
    assert(lab_takeover(&timed, 11, 1000));
    assert(lab_partition_ready(&timed, 11, false, 5999));
    assert(!lab_partition_ready(&timed, 11, false, 6000));
    assert(!lab_retry_due(&timed, 6000));
    assert(!lab_partition_ready(&timed, 11, true, 6001));
    assert(!lab_partition_ready(&timed, 11, true, 9000));
    assert(lab_partition_ready(&timed, 11, true, 9001));
    // No intervening sample between the grace period and a late neighbor.
    struct lab_partition late_neighbor = {.tracking = true, .id = 10, .qualified_router = true};
    assert(lab_takeover(&late_neighbor, 11, 1000));
    assert(lab_partition_ready(&late_neighbor, 11, false, 5999));
    assert(!lab_partition_ready(&late_neighbor, 11, true, 6000));
    assert(!late_neighbor.election_until_ms && !late_neighbor.retry_until_ms);
    assert(lab_partition_ready(&late_neighbor, 11, true, 9000));
    // Neighbor returning on the final ms of grace stays ready across the boundary.
    struct lab_partition buzzer = {.tracking = true, .id = 10, .since_ms = 0, .qualified_router = true};
    assert(lab_takeover(&buzzer, 12, 1000));
    assert(lab_partition_ready(&buzzer, 12, true, 5999));
    assert(buzzer.election_until_ms == 0);
    assert(lab_partition_ready(&buzzer, 12, true, 6000));
    assert(lab_partition_ready(&buzzer, 12, false, 6001));
    // Partition change during grace period immediately withdraws and clears retry state.
    struct lab_partition split = {.tracking = true, .id = 10, .since_ms = 0, .qualified_router = true};
    assert(lab_takeover(&split, 13, 1000));
    assert(lab_retry_due(&split, 2000));
    assert(!lab_partition_ready(&split, 14, true, 2000));
    assert(!lab_retry_due(&split, 2000));
    assert(!lab_partition_ready(&split, 14, true, 4999));
    assert(lab_partition_ready(&split, 14, true, 5000));
    // Failed takeover must not disturb active retry/election fields.
    struct lab_partition untouched = {.tracking = true, .id = 20, .since_ms = 0, .qualified_router = true};
    assert(lab_takeover(&untouched, 21, 500));
    lab_retried(&untouched, 600);
    assert(!lab_takeover(&untouched, 22, 700));
    assert(untouched.id == 21 && untouched.election_until_ms == 5500 &&
           untouched.retry_until_ms == 5500 && untouched.next_query_ms == 1350 &&
           untouched.restarts == 1);
    untouched.qualified_router = true;
    assert(!lab_takeover(&untouched, 21, 700));
    assert(untouched.restarts == 1 && untouched.retry_until_ms == 5500);
    puts("PASS  bounded leader promotion, neighbor recovery and isolation timeout");
    otCacheEntryInfo entry = {.mState = OT_CACHE_ENTRY_STATE_RETRY_QUERY, .mTimeout = 15};
    memcpy(entry.mTarget.mFields.m8, prefix, 8);
    memset(entry.mTarget.mFields.m8 + 8, 0xaa, 8);
    assert(lab_election_query(&entry, prefix) == QUERY_RESTART);
    entry.mRampDown = true;
    assert(lab_election_query(&entry, prefix) == QUERY_BLOCK);
    entry.mRampDown = false;
    entry.mState = OT_CACHE_ENTRY_STATE_QUERY;
    assert(lab_election_query(&entry, prefix) == QUERY_RESTART);
    entry.mRampDown = true;
    assert(lab_election_query(&entry, prefix) == QUERY_BLOCK);
    entry.mRampDown = false;
    assert(lab_election_query(&entry, b) == QUERY_BLOCK);
    // Every byte of the 8-byte OMR prefix must match for both pending states.
    for (unsigned byte = 0; byte < 8; byte++) {
        otCacheEntryInfo mismatch = entry;
        mismatch.mTarget.mFields.m8[byte] ^= 0x01;
        mismatch.mState = OT_CACHE_ENTRY_STATE_QUERY;
        assert(lab_election_query(&mismatch, prefix) == QUERY_BLOCK);
        mismatch.mState = OT_CACHE_ENTRY_STATE_RETRY_QUERY;
        assert(lab_election_query(&mismatch, prefix) == QUERY_BLOCK);
    }
    entry.mTimeout = 0;
    assert(lab_election_query(&entry, prefix) == QUERY_BLOCK);
    entry.mState = OT_CACHE_ENTRY_STATE_RETRY_QUERY;
    assert(lab_election_query(&entry, prefix) == QUERY_BLOCK);
    entry.mState = (otCacheEntryState)99;
    entry.mTimeout = 10;
    assert(lab_election_query(&entry, prefix) == QUERY_BLOCK);
    // Completed entries are skipped regardless of prefix, timeout or ramp-down.
    entry.mState = OT_CACHE_ENTRY_STATE_CACHED;
    entry.mTimeout = 0;
    entry.mRampDown = true;
    memcpy(entry.mTarget.mFields.m8, b, 8);
    assert(lab_election_query(&entry, prefix) == QUERY_SKIP);
    entry.mState = OT_CACHE_ENTRY_STATE_SNOOPED;
    assert(lab_election_query(&entry, prefix) == QUERY_SKIP);
    // Multi-entry batch check: completed other-prefix entries never block OMR queries,
    // while any unrelated pending entry blocks the whole batch.
    otCacheEntryInfo batch[4] = {
        {.mState = OT_CACHE_ENTRY_STATE_CACHED, .mTimeout = 0},
        {.mState = OT_CACHE_ENTRY_STATE_SNOOPED, .mTimeout = 0},
        {.mState = OT_CACHE_ENTRY_STATE_QUERY, .mTimeout = 3},
        {.mState = OT_CACHE_ENTRY_STATE_RETRY_QUERY, .mTimeout = 15},
    };
    memcpy(batch[0].mTarget.mFields.m8, b, 8);
    memcpy(batch[1].mTarget.mFields.m8, b, 8);
    memcpy(batch[2].mTarget.mFields.m8, prefix, 8);
    memcpy(batch[3].mTarget.mFields.m8, prefix, 8);
    unsigned restarts = 0;
    bool blocked = false;
    for (unsigned i = 0; i < 4; i++) {
        enum query_action act = lab_election_query(&batch[i], prefix);
        if (act == QUERY_BLOCK) blocked = true;
        else if (act == QUERY_RESTART) restarts++;
    }
    assert(!blocked && restarts == 2);
    memcpy(batch[3].mTarget.mFields.m8, b, 8);
    blocked = false;
    for (unsigned i = 0; i < 4; i++)
        if (lab_election_query(&batch[i], prefix) == QUERY_BLOCK) blocked = true;
    assert(blocked);

    struct lab_partition fresh = {0};
    assert(!lab_retry_due(&fresh, 0));
    assert(!lab_retry_due(&fresh, 1000));
    assert(!lab_retry_due(&partition, 20000));
    struct lab_partition promoted = {.tracking = true, .qualified_router = true};
    assert(lab_takeover(&promoted, 1, 100));
    assert(!lab_retry_due(&promoted, 99));
    assert(lab_retry_due(&promoted, 100));
    assert(lab_retry_due(&promoted, 5099));
    assert(!lab_retry_due(&promoted, 5100));
    // Neighbor recovery clears election_until_ms but preserves the retry window.
    assert(lab_partition_ready(&promoted, 1, true, 150));
    assert(promoted.election_until_ms == 0);
    assert(lab_retry_due(&promoted, 150));
    lab_retried(&promoted, 200);
    assert(!lab_retry_due(&promoted, 949));
    assert(lab_retry_due(&promoted, 950));
    lab_retried(&promoted, 950);
    assert(!lab_retry_due(&promoted, 2000));
    // Late first retry: spacing cannot push a second retry past retry_until_ms.
    struct lab_partition late = {.tracking = true, .qualified_router = true};
    assert(lab_takeover(&late, 1, 100));
    lab_retried(&late, 4350);
    assert(!lab_retry_due(&late, 5099));
    assert(!lab_retry_due(&late, 5100));
    struct lab_partition edge = {.tracking = true, .qualified_router = true};
    assert(lab_takeover(&edge, 1, 100));
    lab_retried(&edge, 4349);
    assert(!lab_retry_due(&edge, 5098));
    assert(lab_retry_due(&edge, 5099));
    assert(!lab_retry_due(&edge, 5100));
    // A subsequent valid takeover after re-qualifying resets the retry budget.
    edge.qualified_router = true;
    assert(lab_takeover(&edge, 2, 10000));
    assert(edge.restarts == 0 && lab_retry_due(&edge, 10000));
    puts("PASS  bounded OMR query restart preserves successful mappings");
    unsigned withdrawal = lab_link_epoch(), snapshot = lab_generation();
    lab_invalidate();
    assert(snapshot != lab_generation() && withdrawal == lab_link_epoch());
    unsigned current = lab_generation();
    assert(!lab_invalidate_if_current(snapshot));
    assert(lab_generation() == current);
    assert(lab_invalidate_if_current(current));
    assert(lab_generation() != current && withdrawal == lab_link_epoch());
    lab_link_down();
    assert(withdrawal != lab_link_epoch());
    puts("PASS  isolated leader, partition changes, withdrawal and disconnect epochs");
    puts("PASS  automatic and manual role gates, stale local prefix rejection");
    uint8_t p[48] = { 0x60, 0, 0, 0, 0, 8, 58, 64, [40] = 128 };
    address(p + 8, "fd5a:33b4:1701:1::2");
    address(p + 24, "fd5a:33b4:1701:2:1234:5678:ab00:cdef");
    assert(lab_route(p + 8) == ETHERNET);
    assert(lab_route(p + 24) == THREAD);
    assert(echo_route(ETHERNET, p, 48) == THREAD);
    assert(echo_route(ETHERNET, p, 60) == THREAD); // padding
    assert(echo_route(THREAD, p, 48) == OTHER);
    assert(echo_route(OTHER, p, 48) == OTHER);
    assert(echo_route(ETHERNET, p, 47) == OTHER);
    for (unsigned i = 0; i < 48; i++) {
        if ((i >= 8 && i < 32) || i == 0 || i == 4 || i == 5 ||
            i == 6 || i == 7 || i == 40 || i == 41) {
            uint8_t copy[48];
            memcpy(copy, p, 48);
            copy[i] = i == 7 ? 1 : copy[i] ^ 0xff;
            assert(echo_route(ETHERNET, copy, 48) == OTHER);
        }
    }
    p[4] = 4; p[5] = 216; // 1240 byte payload
    assert(echo_route(ETHERNET, p, 1280) == THREAD);
    assert(echo_route(ETHERNET, p, 1279) == OTHER);
    p[5]++;
    assert(echo_route(ETHERNET, p, 1281) == OTHER);
    p[4] = 0; p[5] = 8;
    address(p + 8, "fd5a:33b4:1701:2:1234:5678:ab00:cdef");
    address(p + 24, "fd5a:33b4:1701:1::2");
    assert(echo_route(THREAD, p, 48) == OTHER);
    p[40] = 129;
    assert(echo_route(THREAD, p, 48) == ETHERNET);
    assert(echo_route(ETHERNET, p, 48) == OTHER);
    p[39] = 3;
    assert(echo_route(THREAD, p, 48) == OTHER);
    address(p + 24, "ff02::1");
    assert(lab_route(p + 24) == OTHER);
    assert(echo_route(THREAD, p, 48) == OTHER);
    test_manual_reverse();
    address(p + 8, "fd5a:33b4:1701:2::3");
    assert(!lab_matter_arm(lab_generation(), ethernet_host, 5550, p + 8, 0));
    test_manual_service();
    address(p + 8, "fd00:42::1234");
    address(p + 24, "fd00:55::abcd");
    lab_begin_auto();
    assert(!lab_reverse_enabled());
    lab_auto_routes(lab_generation(), p + 24, p + 8);
    assert(echo_route(THREAD, p, 48) == ETHERNET);
    assert(lab_route(ethernet_router) == OTHER);
    lab_auto_routes(lab_generation(), p + 8, p + 8);
    assert(echo_route(THREAD, p, 48) == OTHER);
    lab_auto_routes(lab_generation(), NULL, NULL);
    assert(lab_route(p + 24) == OTHER);
    test_auto_reverse_policy();
    test_auto_matter_policy();
    test_matter_peers();
    puts("PASS  automatic prefix replacement, overlap and withdrawal");
    puts("PASS  lab prefixes, echo directions, malformed and out-of-scope traffic");
}
