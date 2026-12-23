// In-memory IPv6/UDP transit for a simulated wired controller and Thread peers.
// One line per datagram: milliseconds source sport destination dport hex.
#include <arpa/inet.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "lwip/init.h"
#include "lwip/ip6.h"
#include "lwip/inet_chksum.h"
#include "forward.h"
#include "policy.h"

static struct netif eth, ot, *sent;
static uint32_t clock_ms;
static uint8_t wire[1280];
static unsigned captured;

uint32_t sys_now(void) { return clock_ms; }
unsigned int lwip_port_rand(void) { return 42; }

static err_t capture(struct netif *out, struct pbuf *p, const ip6_addr_t *dst)
{
    if (sent || p->tot_len < 48 || p->tot_len > sizeof(wire) ||
        pbuf_copy_partial(p, wire, p->tot_len, 0) != p->tot_len ||
        memcmp(dst->addr, wire + 24, 16)) {
        captured = 0;
        return ERR_IF;
    }
    sent = out;
    captured = p->tot_len;
    return ERR_OK;
}

static err_t setup(struct netif *n)
{
    n->name[0] = n == &eth ? 'e' : 'o';
    n->name[1] = 't';
    n->mtu = n == &eth ? 1500 : 1280;
    n->output_ip6 = capture;
    return ERR_OK;
}

static bool number(const char *s, unsigned limit, unsigned *value)
{
    if (!s || !*s || s[strspn(s, "0123456789")]) return false;
    unsigned long long n = strtoull(s, NULL, 10);
    if (n > limit) return false;
    *value = n;
    return true;
}

static bool transit(char *line)
{
    const char *sep = " \t\r\n";
    char *time = strtok(line, sep);
    char *from = strtok(NULL, sep);
    char *sport = strtok(NULL, sep);
    char *to = strtok(NULL, sep);
    char *dport = strtok(NULL, sep);
    char *hex = strtok(NULL, sep);
    unsigned now, src_port, dst_port;
    ip6_addr_t src = {0}, dst = {0};
    if (!hex || strtok(NULL, sep) || !number(time, UINT32_MAX, &now) || now < clock_ms ||
        inet_pton(AF_INET6, from, src.addr) != 1 || inet_pton(AF_INET6, to, dst.addr) != 1 ||
        !number(sport, UINT16_MAX, &src_port) || !number(dport, UINT16_MAX, &dst_port))
        return false;

    size_t digits = strlen(hex);
    if (digits % 2 || digits > 2 * (sizeof(wire) - 48) ||
        strspn(hex, "0123456789abcdefABCDEF") != digits) return false;
    unsigned len = 48 + digits / 2, udp = len - 40;
    uint8_t packet[1280] = {0x60, [4] = udp >> 8, [5] = udp, [6] = SERVICE_UDP, [7] = 64,
        [40] = src_port >> 8, [41] = src_port, [42] = dst_port >> 8, [43] = dst_port,
        [44] = udp >> 8, [45] = udp};
    memcpy(packet + 8, src.addr, 16);
    memcpy(packet + 24, dst.addr, 16);
    for (unsigned i = 48; i < len; ++i, hex += 2) {
        char pair[] = {hex[0], hex[1], 0};
        packet[i] = strtoul(pair, NULL, 16);
    }
    struct pbuf body = {.payload = packet + 40, .len = udp, .tot_len = udp};
    uint16_t sum = ip6_chksum_pseudo(&body, SERVICE_UDP, udp, &src, &dst);
    if (!sum) sum = 0xffff;
    memcpy(packet + 46, &sum, 2);

    struct netif *in = !memcmp(src.addr, ethernet_host, 16) ? &eth : &ot;
    struct pbuf *p = pbuf_alloc(PBUF_LINK, len, PBUF_RAM);
    if (!p) return false;
    if (pbuf_take(p, packet, len) != ERR_OK) {
        pbuf_free(p);
        return false;
    }
    clock_ms = now;
    sent = NULL;
    captured = 0;
    if (ip6_input(p, in) != ERR_OK || sent != (in == &eth ? &ot : &eth) || captured != len)
        return false;
    packet[7]--;
    if (memcmp(packet, wire, len)) return false;

    char a[INET6_ADDRSTRLEN], b[INET6_ADDRSTRLEN];
    if (!inet_ntop(AF_INET6, wire + 8, a, sizeof(a)) ||
        !inet_ntop(AF_INET6, wire + 24, b, sizeof(b))) return false;
    printf("PASS %s %u %s %u ", a, (wire[40] << 8) | wire[41], b, (wire[42] << 8) | wire[43]);
    for (unsigned i = 48; i < captured; ++i) printf("%02x", wire[i]);
    putchar('\n');
    return true;
}

int main(int argc, char **argv)
{
    unsigned port = 5540;
    bool reports = argc == 2 && !strcmp(argv[1], "reports");
    bool dual = argc == 2 && !strcmp(argv[1], "dual");
    bool matter = dual || (argc == 2 && !strcmp(argv[1], "matter"));
    if (argc > 2 || (argc == 2 && !reports && !matter &&
                     (!number(argv[1], UINT16_MAX, &port) || !port))) return 2;
    lwip_init();
    struct netif *nets[] = {&eth, &ot};
    for (unsigned i = 0; i < 2; ++i) {
        struct netif *n = nets[i];
        if (!netif_add_noaddr(n, NULL, setup, ip6_input)) return 1;
        ip6_addr_t addr;
        if (!ip6addr_aton(i ? "fe80::b" : "fe80::a", &addr)) return 1;
        ip6_addr_assign_zone(&addr, IP6_UNICAST, n);
        netif_ip6_addr_set(n, 0, &addr);
        netif_ip6_addr_set_state(n, 0, IP6_ADDR_PREFERRED);
        netif_set_link_up(n);
        netif_set_up(n);
    }
    lab_bind(&eth, &ot);
    if (matter) {
        lab_begin_auto();
        lab_auto_routes(lab_generation(), ethernet_host, thread_prefix);
    }
    lab_enable();
    struct lab_matter pin = {.session = lab_generation(), .discovery = lab_discovery_epoch(),
                             .client_port = 5550};
    if (matter) {
        memcpy(pin.host, ethernet_host, sizeof(pin.host));
        memcpy(pin.peer, thread_prefix, sizeof(thread_prefix));
        pin.peer[15] = 3;
        if (dual) {
            pin.dual = true;
            memcpy(pin.second, pin.peer, sizeof(pin.second));
            pin.second[15] = 4;
        }
        lab_matter_control(&pin);
        if (!pin.accepted) return 1;
    } else if (reports) lab_service_arm_reports(lab_generation());
    else lab_service_arm(lab_generation(), SERVICE_UDP, port);
    const struct lab_matter original = pin;
    char line[2700];
    while (fgets(line, sizeof(line), stdin)) {
        if (!strchr(line, '\n') && !feof(stdin)) {
            int c;
            do c = getchar(); while (c != EOF && c != '\n');
            puts("DROP");
        } else if (dual && !strcmp(line, "OFF\n")) {
            lab_service_off();
            puts("OFF");
        } else if (dual && !strncmp(line, "STATS ", 6)) {
            unsigned now;
            line[strcspn(line, "\n")] = 0;
            if (!number(line + 6, UINT32_MAX, &now) || now < clock_ms) return 2;
            clock_ms = now;
            lab_stats();
            puts("END");
        } else if (dual && !strcmp(line, "DOWN\n")) {
            if (!netif_is_link_up(&eth)) return 2;
            netif_set_link_down(&eth);
            lab_link_down();
            if (lab_auto_ready()) return 1;
            puts("DOWN");
        } else if (dual && !strcmp(line, "UP\n")) {
            if (netif_is_link_up(&eth)) return 2;
            netif_set_link_up(&eth);
            lab_auto_routes(lab_generation(), ethernet_host, pin.peer);
            if (!lab_auto_ready()) return 1;
            // A pending request from the prior session must not reopen the grant.
            lab_matter_control(&pin);
            if (pin.accepted) return 1;
            pin.session = lab_generation();
            pin.discovery = lab_discovery_epoch();
            puts("UP");
        } else if (dual && !strcmp(line, "RENUMBER\n")) {
            // Direct OMR replacement on the same Ethernet link. The real
            // route install must revoke both peers without an explicit OFF.
            if (!netif_is_link_up(&eth) || pin.peer[7] != 2) return 2;
            unsigned epoch = lab_discovery_epoch();
            pin.peer[7] = pin.second[7] = 3;
            lab_auto_routes(pin.session, ethernet_host, pin.peer);
            if (!lab_auto_ready() || lab_generation() != pin.session ||
                lab_discovery_epoch() != epoch + 1 || lab_matter_enabled(clock_ms)) return 1;
            pin.discovery = lab_discovery_epoch();
            puts("RENUMBER");
        } else if (dual && !strcmp(line, "RETURN\n")) {
            // A queued two-peer request now has the right addresses and
            // routing session again. Only the discovery epoch is stale.
            if (!netif_is_link_up(&eth) || pin.peer[7] != 3 || pin.session != original.session) return 2;
            unsigned epoch = lab_discovery_epoch();
            pin = original;
            lab_auto_routes(pin.session, ethernet_host, pin.peer);
            if (!lab_auto_ready() || lab_generation() != pin.session ||
                lab_discovery_epoch() != epoch + 1 || lab_matter_enabled(clock_ms)) return 1;
            lab_matter_control(&pin);
            if (pin.accepted || lab_matter_enabled(clock_ms)) return 1;
            pin.discovery = lab_discovery_epoch();
            puts("RETURN");
        } else if (dual && !strncmp(line, "GRANT ", 6)) {
            // Host harness only. Keep both the routing session and policy clock.
            unsigned now, client = pin.client_port;
            line[strcspn(line, "\n")] = 0;
            char *port_arg = strchr(line + 6, ' ');
            if (port_arg) {
                *port_arg++ = 0;
                if (!number(port_arg, UINT16_MAX, &client) || !client) return 2;
            }
            if (!number(line + 6, UINT32_MAX, &now) || now < clock_ms) return 2;
            clock_ms = now;
            pin.client_port = client;
            lab_matter_control(&pin);
            puts(pin.accepted ? "GRANTED" : "DENIED");
        } else if (!transit(line)) puts("DROP");
        fflush(stdout);
    }
    lab_disable();
    netif_remove(&ot);
    netif_remove(&eth);
    return ferror(stdin) || ferror(stdout);
}
