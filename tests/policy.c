#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <arpa/inet.h>
#include "policy.h"

static void address(uint8_t *out, const char *ip)
{
    assert(inet_pton(AF_INET6, ip, out) == 1);
}

int main(void)
{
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
    address(p + 8, "fd00:42::1234");
    address(p + 24, "fd00:55::abcd");
    lab_begin_auto();
    lab_auto_routes(p + 24, p + 8);
    assert(echo_route(THREAD, p, 48) == ETHERNET);
    assert(lab_route(ethernet_router) == OTHER);
    lab_auto_routes(p + 8, p + 8);
    assert(echo_route(THREAD, p, 48) == OTHER);
    lab_auto_routes(NULL, NULL);
    assert(lab_route(p + 24) == OTHER);
    puts("PASS  automatic prefix replacement, overlap and withdrawal");
    puts("PASS  lab prefixes, echo directions, malformed and out-of-scope traffic");
}
