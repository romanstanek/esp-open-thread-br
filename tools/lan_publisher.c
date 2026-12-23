// Scoped macOS DNS-SD fixture. No application socket or payload traffic.
#include <SystemConfiguration/SystemConfiguration.h>
#include <arpa/inet.h>
#include <dns_sd.h>
#include <errno.h>
#include <ifaddrs.h>
#include <net/if.h>
#include <poll.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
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

struct publisher {
    DNSServiceRef connection, service;
    DNSRecordRef record;
    uint32_t scope;
    char host[32], instance[32];
    bool host_ready, service_ready, lamp;
    DNSServiceErrorType error;
};

static void registered_host(DNSServiceRef ref, DNSRecordRef record, DNSServiceFlags flags,
                            DNSServiceErrorType error, void *context)
{
    (void)ref; (void)record; (void)flags;
    struct publisher *p = context;
    if (error) p->error = error;
    else p->host_ready = true;
}

static void registered_service(DNSServiceRef ref, DNSServiceFlags flags, DNSServiceErrorType error,
                               const char *name, const char *type, const char *domain, void *context)
{
    (void)ref; (void)type; (void)domain;
    struct publisher *p = context;
    if (error) p->error = error;
    else if (!(flags & kDNSServiceFlagsAdd) || strcmp(name, p->instance))
        p->error = kDNSServiceErr_NameConflict;
    else p->service_ready = true;
}

static DNSServiceErrorType publish(struct publisher *p, const char *token)
{
    if (p->service) DNSServiceRefDeallocate(p->service);
    p->service_ready = false;
    snprintf(p->instance, sizeof(p->instance), "%s-%s", p->lamp ? "lamp" : "desk", token);
    DNSServiceRef service = p->connection;
    DNSServiceErrorType err = DNSServiceRegister(&service,
        kDNSServiceFlagsShareConnection | kDNSServiceFlagsNoAutoRename, p->scope,
        p->instance, "_obrbench._udp", "local.", p->host, htons(p->lamp ? 12346 : 12345),
        4, p->lamp ? "\003v=2" : "\003v=1", registered_service, p);
    p->service = err ? NULL : service;
    return err;
}

static int run(struct publisher *p, const char *token, const struct in6_addr *ip)
{
    snprintf(p->host, sizeof(p->host), "obr-%s.local.", token);
    DNSServiceErrorType err = DNSServiceRegisterRecord(p->connection, &p->record,
        kDNSServiceFlagsUnique, p->scope, p->host, kDNSServiceType_AAAA, kDNSServiceClass_IN,
        sizeof(*ip), ip, 0, registered_host, p);
    if (err) return err;
    int fd = DNSServiceRefSockFD(p->connection);
    if (fd < 0) return 1;
    bool ready = false;
    char command[16];
    size_t len = 0;
    for (;;) {
        // Consume one byte at a time so stdio cannot hide a second queued command.
        struct pollfd fds[] = {{fd, POLLIN, 0}, {ready ? STDIN_FILENO : -1, POLLIN, 0}};
        if (poll(fds, 2, ready ? -1 : 10000) < 0) {
            if (errno == EINTR) continue;
            return 1;
        }
        if (fds[0].revents & POLLIN) {
            if ((err = DNSServiceProcessResult(p->connection))) return err;
            if (p->error) return p->error;
            if (p->host_ready && !p->service && (err = publish(p, token))) return err;
            if (!ready && p->service_ready) {
                ready = true;
                if (puts(p->lamp ? "READY lamp" : "READY desk") < 0 || fflush(stdout)) return 1;
            }
        } else if (fds[0].revents || !fds[1].revents) return 1;
        if (!fds[1].revents) continue;
        char c;
        ssize_t n = read(STDIN_FILENO, &c, 1);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return n == 0 ? 0 : 1;
        if (c != '\n') {
            if (!c || len == sizeof(command) - 1) return 1;
            command[len++] = c;
            continue;
        }
        command[len] = 0;
        len = 0;
        if (!strcmp(command, "quit")) return 0;
        if (!p->service) return 1;
        if (!strcmp(command, "rename") && !p->lamp) {
            p->lamp = true;
            ready = false;
            if ((err = publish(p, token))) return err;
        } else if (!strcmp(command, "remove")) {
            DNSServiceRefDeallocate(p->service);
            p->service = NULL;
            p->host_ready = false;
            if ((err = DNSServiceRemoveRecord(p->connection, p->record, 0))) return err;
            if (puts("REMOVED") < 0 || fflush(stdout)) return 1;
        } else return 1;
    }
}

int main(int argc, char **argv)
{
    bool local = argc == 4 && !strcmp(argv[1], "--local-only");
    if (!local && !(argc == 5 && !strcmp(argv[1], "--interface"))) return 2;
    const char *token = argv[argc - 2];
    const char *address = argv[argc - 1];
    struct in6_addr ip;
    // Darwin inet_pton accepts a zone suffix. Only the CLI may choose scope.
    if (strlen(token) != 8 || strspn(token, "0123456789abcdef") != 8 ||
        address[strspn(address, "0123456789abcdefABCDEF:.")] ||
        inet_pton(AF_INET6, address, &ip) != 1 || ip.s6_addr[0] != 0xfd ||
        !memcmp(ip.s6_addr + 8, (uint8_t[8]){0}, 8)) return 2;
    struct publisher p = {.scope = local ? kDNSServiceInterfaceIndexLocalOnly : scope_for(argv[2], &ip)};
    if (!p.scope) return 2;
    int err = DNSServiceCreateConnection(&p.connection);
    if (!err) {
        err = run(&p, token, &ip);
        // Closing the shared connection also withdraws any remaining records on EOF.
        DNSServiceRefDeallocate(p.connection);
    }
    if (err) fprintf(stderr, "Publisher failed (%d)\n", err);
    return err ? 1 : 0;
}
