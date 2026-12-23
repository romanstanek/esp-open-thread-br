#pragma once
#include <SystemConfiguration/SystemConfiguration.h>
#include <arpa/inet.h>
#include <ifaddrs.h>
#include <net/if.h>
#include <stdbool.h>
#include <string.h>

static bool wired(const char *name)
{
    // Wi-Fi interfaces can also have an en* name and Ethernet link-layer type.
    CFArrayRef interfaces = SCNetworkInterfaceCopyAll();
    if (!interfaces) return false;
    bool found = false;
    for (CFIndex i = 0; i < CFArrayGetCount(interfaces); ++i) {
        SCNetworkInterfaceRef iface = CFArrayGetValueAtIndex(interfaces, i);
        CFStringRef bsd = SCNetworkInterfaceGetBSDName(iface);
        char buf[IFNAMSIZ];
        if (bsd && CFStringGetCString(bsd, buf, sizeof(buf), kCFStringEncodingASCII) &&
            !strcmp(buf, name) && CFEqual(SCNetworkInterfaceGetInterfaceType(iface),
                                          kSCNetworkInterfaceTypeEthernet)) {
            found = true;
            break;
        }
    }
    CFRelease(interfaces);
    return found;
}

static unsigned scope_for(const char *name, const struct in6_addr *ip)
{
    unsigned index = if_nametoindex(name);
    struct ifaddrs *list;
    if (!index || !wired(name) || getifaddrs(&list)) return 0;
    bool found = false;
    for (struct ifaddrs *it = list; it; it = it->ifa_next) {
        if (!it->ifa_addr || it->ifa_addr->sa_family != AF_INET6 || strcmp(it->ifa_name, name) ||
            !(it->ifa_flags & IFF_UP) || (it->ifa_flags & (IFF_LOOPBACK | IFF_POINTOPOINT))) continue;
        const struct sockaddr_in6 *a = (const struct sockaddr_in6 *)it->ifa_addr;
        if (!a->sin6_scope_id && IN6_ARE_ADDR_EQUAL(&a->sin6_addr, ip)) found = true;
    }
    freeifaddrs(list);
    return found && if_nametoindex(name) == index ? index : 0;
}
