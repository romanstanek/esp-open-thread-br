// Exercise the real --check-wired parser and predicates with synthetic
// ifaddrs and ioctl results. Do not enumerate interfaces or open sockets.
#include <assert.h>
#include <stdlib.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>
#include <dns_sd.h>
static int fake_ioctl(unsigned long op, void *arg);
#define socket(domain, type, protocol) 42
#define close(fd) ((void)(fd))
#define ioctl(fd, op, arg) fake_ioctl(op, arg)
#include "../tools/publisher_scope.h"
#undef ioctl
#undef close
#undef socket

static bool fault(const char *name)
{
    return getenv("SCOPE_FAULT") && !strcmp(getenv("SCOPE_FAULT"), name);
}

static int fake_ioctl(unsigned long op, void *arg)
{
    if (op == SIOCGIFMEDIA) {
        struct ifmediareq *media = arg;
        assert(!strcmp(media->ifm_name, "test0"));
        media->ifm_status = (fault("unknown") ? 0 : IFM_AVALID) | (fault("unplug") ? 0 : IFM_ACTIVE);
        return fault("media") ? -1 : 0;
    }
    assert(op == SIOCGIFAFLAG_IN6);
    struct in6_ifreq *addr = arg;
    assert(!strcmp(addr->ifr_name, "test0") && addr->ifr_addr.sin6_family == AF_INET6);
    addr->ifr_ifru.ifru_flags6 = fault("tentative") ? IN6_IFF_TENTATIVE :
                                 fault("duplicate") ? IN6_IFF_DUPLICATED : 0;
    return fault("flags") ? -1 : 0;
}

static unsigned fake_scope(const char *name, const char *label, const struct in6_addr *ip)
{
    struct sockaddr_dl link = {.sdl_len = sizeof(link), .sdl_family = AF_LINK, .sdl_index = 5,
                               .sdl_nlen = 5, .sdl_alen = 6};
    memcpy(link.sdl_data, "test0\x02\x11\x22\x33\x44\x5a", 11);
    struct sockaddr_in6 addr = {.sin6_family = AF_INET6};
    assert(inet_pton(AF_INET6, "fd11::2", &addr.sin6_addr) == 1);
    struct ifaddrs second = {.ifa_name = "test1", .ifa_addr = (struct sockaddr *)&addr};
    struct ifaddrs first = {.ifa_name = "test0", .ifa_addr = (struct sockaddr *)&addr,
                            .ifa_flags = fault("down") ? 0 : IFF_UP,
                            .ifa_next = fault("shared") ? &second : NULL};
    struct ifaddrs list = {.ifa_name = "test0", .ifa_addr = (struct sockaddr *)&link, .ifa_next = &first};
    unsigned index = fault("changed") ? 6 : 5;
    return controller_owner(&list, name, index, label, ip) && controller_active(name, ip) ? index : 0;
}

#define controller_scope fake_scope
#define DNSServiceCreateConnection(connection) (abort(), -1)
#include "../tools/matter_publisher.c"
