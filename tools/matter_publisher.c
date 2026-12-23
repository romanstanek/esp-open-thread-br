// macOS operational discovery for one UDP-only controller. Read the private
// INSTANCE HOSTLABEL ADDRESS PORT line from stdin. Never print identifiers.
#include "publisher_scope.h"
#include <dns_sd.h>
#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <unistd.h>

struct publisher {
    DNSServiceRef connection, service;
    DNSRecordRef record;
    DNSServiceErrorType error;
    const char *interface;
    uint32_t scope;
    struct in6_addr address;
    char host[20], instance[34];
    uint16_t port;
    bool host_ready, service_ready;
};

static bool read_config(struct publisher *p)
{
    // No stdio read-ahead: the same descriptor is polled for quit and EOF.
    char line[128];
    size_t len = 0;
    for (;;) {
        char c;
        ssize_t n = read(STDIN_FILENO, &c, 1);
        if (n < 0 && errno == EINTR) continue;
        if (n != 1) return false;
        if (c == '\n') break;
        if (c < ' ' || c > '~' || len == sizeof(line) - 1) return false;
        line[len++] = c;
    }
    line[len] = 0;
    const char *hex = "0123456789ABCDEF";
    if (len < 48 || strspn(line, hex) != 16 || line[16] != '-' ||
        strspn(line + 17, hex) != 16 || line[33] != ' ' ||
        strspn(line + 34, hex) != 12 || line[46] != ' ') return false;
    memcpy(p->instance, line, 33);
    p->instance[33] = 0;
    snprintf(p->host, sizeof(p->host), "%.12s.local.", line + 34);

    char *ip = line + 47;
    char *digits = strchr(ip, ' ');
    if (!digits) return false;
    *digits++ = 0;
    // Darwin inet_pton accepts a zone suffix. Never accept a caller's scope.
    if (ip[strspn(ip, "0123456789abcdefABCDEF:.")] ||
        inet_pton(AF_INET6, ip, &p->address) != 1 || p->address.s6_addr[0] != 0xfd ||
        !memcmp(p->address.s6_addr + 8, (uint8_t[8]){0}, 8)) return false;
    unsigned port = 0;
    if (*digits == '0' || strlen(digits) > 5) return false;
    for (; *digits; ++digits) {
        if (*digits < '0' || *digits > '9') return false;
        port = port * 10 + (*digits - '0');
    }
    if (port < 1024 || port > 65535 || port == 5353 || port == 5540) return false;
    p->port = htons(port);
    return true;
}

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

static int run(struct publisher *p)
{
    int fd = DNSServiceRefSockFD(p->connection);
    if (fd < 0) return 1;
    if (DNSServiceRegisterRecord(p->connection, &p->record, kDNSServiceFlagsUnique, p->scope,
                                 p->host, kDNSServiceType_AAAA, kDNSServiceClass_IN,
                                 sizeof(p->address), &p->address, 0, registered_host, p)) return 1;
    bool ready = false;
    size_t pos = 0;
    for (;;) {
        struct pollfd fds[] = {{fd, POLLIN, 0}, {ready ? STDIN_FILENO : -1, POLLIN, 0}};
        int n = poll(fds, 2, ready ? (p->interface ? 1000 : -1) : 10000);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 || (!ready && !n)) return 1;
        if (p->interface && scope_for(p->interface, &p->address) != p->scope) return 1;
        if (fds[0].revents & (POLLERR | POLLHUP | POLLNVAL)) return 1;
        if (fds[0].revents & POLLIN) {
            if (DNSServiceProcessResult(p->connection) || p->error) return 1;
            if (p->host_ready && !p->service) {
                char type[40];
                snprintf(type, sizeof(type), "_matter._tcp,_I%.16s", p->instance);
                p->service = p->connection;
                // The pinned operational advertiser omits default MRP options.
                // A null TXT produces the single empty string required by DNS-SD.
                if (DNSServiceRegister(&p->service, kDNSServiceFlagsShareConnection | kDNSServiceFlagsNoAutoRename,
                                       p->scope, p->instance, type, "local.", p->host, p->port,
                                       0, NULL, registered_service, p)) return 1;
            }
            if (!ready && p->service_ready) {
                ready = true;
                if (puts("READY") < 0 || fflush(stdout)) return 1;
            }
        }
        if (fds[1].revents) {
            char c;
            ssize_t count = read(STDIN_FILENO, &c, 1);
            if (count < 0 && errno == EINTR) continue;
            if (!count) return pos ? 1 : 0;
            if (count < 0 || c != "quit\n"[pos++]) return 1;
            if (c == '\n') return 0;
        }
    }
}

int main(int argc, char **argv)
{
    struct publisher p = {0};
    if (argc == 2 && !strcmp(argv[1], "--local-only")) p.scope = kDNSServiceInterfaceIndexLocalOnly;
    else if (argc == 3 && !strcmp(argv[1], "--interface")) p.interface = argv[2];
    else return 2;
    if (!read_config(&p)) return 2;
    if (p.interface) p.scope = scope_for(p.interface, &p.address);
    if (!p.scope) return 2;
    if (DNSServiceCreateConnection(&p.connection)) return 1;
    int result = run(&p);
    // Closing the shared connection withdraws the service and unique AAAA.
    DNSServiceRefDeallocate(p.connection);
    return result;
}
