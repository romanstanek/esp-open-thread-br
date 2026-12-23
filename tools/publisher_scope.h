#pragma once
#include <SystemConfiguration/SystemConfiguration.h>
#include <arpa/inet.h>
#include <ifaddrs.h>
#include <net/if.h>
#include <stdbool.h>
#include <string.h>
#include <net/if_dl.h>
#include <net/if_media.h>
#include <netinet6/in6_var.h>
#include <stddef.h>
#include <sys/ioctl.h>
#include <sys/sockio.h>
#include <unistd.h>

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

static inline unsigned scope_for(const char *name, const struct in6_addr *ip)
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

// A controller advertises its actual link-layer identity and must retain
// sole ownership of its wired ULA even if the OS keeps an inactive address.
static inline bool controller_owner(const struct ifaddrs *list, const char *name, unsigned index,
                                    const char *label, const struct in6_addr *ip)
{
    bool address = false, hardware = false;
    for (const struct ifaddrs *it = list; it; it = it->ifa_next) {
        if (!it->ifa_addr) continue;
        if (it->ifa_addr->sa_family == AF_INET6) {
            const struct sockaddr_in6 *a = (const struct sockaddr_in6 *)it->ifa_addr;
            if (!IN6_ARE_ADDR_EQUAL(&a->sin6_addr, ip)) continue;
            if (address || strcmp(it->ifa_name, name) || a->sin6_scope_id ||
                !(it->ifa_flags & IFF_UP) || (it->ifa_flags & (IFF_LOOPBACK | IFF_POINTOPOINT))) return false;
            address = true;
        } else if (it->ifa_addr->sa_family == AF_LINK && !strcmp(it->ifa_name, name)) {
            const struct sockaddr_dl *dl = (const struct sockaddr_dl *)it->ifa_addr;
            if (hardware || dl->sdl_index != index || dl->sdl_alen != 6 ||
                dl->sdl_len < offsetof(struct sockaddr_dl, sdl_data) + dl->sdl_nlen + 6) return false;
            const unsigned char *mac = (const unsigned char *)LLADDR(dl);
            if ((mac[0] & 1) || !memcmp(mac, (unsigned char[6]){0}, 6)) return false;
            const char *hex = "0123456789ABCDEF";
            for (int i = 0; i < 6; ++i) {
                if (label[2 * i] != hex[mac[i] >> 4] || label[2 * i + 1] != hex[mac[i] & 15]) return false;
            }
            hardware = true;
        }
    }
    return hardware && address;
}

static inline bool controller_active(const char *name, const struct in6_addr *ip)
{
    struct ifmediareq media = {0};
    struct in6_ifreq addr = {0};
    if (strlcpy(media.ifm_name, name, sizeof(media.ifm_name)) >= sizeof(media.ifm_name)) return false;
    strlcpy(addr.ifr_name, name, sizeof(addr.ifr_name));
    addr.ifr_addr.sin6_len = sizeof(addr.ifr_addr);
    addr.ifr_addr.sin6_family = AF_INET6;
    addr.ifr_addr.sin6_addr = *ip;
    int fd = socket(AF_INET6, SOCK_DGRAM, 0);
    if (fd < 0) return false;
    const int required = IFM_AVALID | IFM_ACTIVE;
    bool active = ioctl(fd, SIOCGIFMEDIA, &media) == 0 && (media.ifm_status & required) == required &&
                  ioctl(fd, SIOCGIFAFLAG_IN6, &addr) == 0 &&
                  !(addr.ifr_ifru.ifru_flags6 & (IN6_IFF_NOTREADY | IN6_IFF_DETACHED));
    close(fd);
    return active;
}

static inline unsigned controller_scope(const char *name, const char *label, const struct in6_addr *ip)
{
    unsigned index = if_nametoindex(name);
    struct ifaddrs *list;
    if (!index || !wired(name) || getifaddrs(&list)) return 0;
    bool match = controller_owner(list, name, index, label, ip);
    freeifaddrs(list);
    return match && controller_active(name, ip) && if_nametoindex(name) == index ? index : 0;
}
