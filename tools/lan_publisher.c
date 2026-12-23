// Scoped macOS DNS-SD fixture. No application socket or payload traffic.
#include "publisher_scope.h"
#include <arpa/inet.h>
#include <dns_sd.h>
#include <errno.h>
#include <poll.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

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

static int run(struct publisher *p, const char *token, const struct in6_addr *ip, const char *iface)
{
    snprintf(p->host, sizeof(p->host), "obr-%s.local.", token);
    DNSServiceErrorType err = DNSServiceRegisterRecord(p->connection, &p->record,
        kDNSServiceFlagsUnique, p->scope, p->host, kDNSServiceType_AAAA, kDNSServiceClass_IN,
        sizeof(*ip), ip, 0, registered_host, p);
    if (err) return err;
    int fd = DNSServiceRefSockFD(p->connection);
    if (fd < 0) return 1;
    bool ready = false, updated = false;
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
        // Revalidate wired publication without blocking withdrawal after link loss.
        if (iface && strcmp(command, "remove") && scope_for(iface, ip) != p->scope) return 1;
        if (!strcmp(command, "update") && !p->lamp && !updated) {
            // NULL selects the existing service's primary TXT record.
            if ((err = DNSServiceUpdateRecord(p->service, NULL, 0, 4, "\003v=3", 0))) return err;
            updated = true;
            if (puts("UPDATED desk") < 0 || fflush(stdout)) return 1;
        } else if (!strcmp(command, "rename") && !p->lamp) {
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
        err = run(&p, token, &ip, local ? NULL : argv[2]);
        // Closing the shared connection also withdraws any remaining records on EOF.
        DNSServiceRefDeallocate(p.connection);
    }
    if (err) fprintf(stderr, "Publisher failed (%d)\n", err);
    return err ? 1 : 0;
}
