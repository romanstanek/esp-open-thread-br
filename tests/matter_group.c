// One simulated primary and a continuously registered Thread listener.
// Stop at the production Ethernet-to-Thread queue boundary.
#include <arpa/inet.h>
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "forward.h"
#include "group.h"
#include "group_tx.h"
#include "policy.h"
#include "lwip/ethip6.h"
#include "lwip/init.h"
#include "lwip/ip6.h"

static struct netif lan, mesh;
static uint32_t clock_ms;
static uint8_t group[16], wire[MCAST_MAX_PACKET_LEN];
static size_t captured;
static uint8_t hops = 64;

uint32_t sys_now(void) { return clock_ms; }
unsigned lwip_port_rand(void) { return 42; }
unsigned lab_btmf_primary(void) { return 1; }
unsigned lab_btmf_standby(void) { return 0; }
unsigned lab_group_sent(void) { return 0; }
unsigned lab_group_dropped(void) { return 0; }

bool lab_group_enqueue(unsigned token, const uint8_t *bytes, size_t len, uint64_t now)
{
    assert(token && token == lab_group_token() && now == clock_ms);
    assert(!captured && len <= sizeof(wire));
    memcpy(wire, bytes, len);
    captured = len;
    return true;
}

static err_t output(struct netif *n, struct pbuf *p)
{
    (void)n;
    // Local MLD reports are expected. No UDP should return to the LAN.
    assert(pbuf_get_at(p, 20) != SERVICE_UDP);
    return ERR_OK;
}

static err_t setup(struct netif *n)
{
    n->name[0] = 'e';
    n->name[1] = 'n';
    n->hwaddr_len = 6;
    n->mtu = 1280;
    n->output_ip6 = ethip6_output;
    n->linkoutput = output;
    n->flags |= NETIF_FLAG_MLD6;
    return ERR_OK;
}

static void listener(void)
{
    static unsigned seq;
    struct thread_listeners_entry entry = {.ttl_ms = 30000};
    memcpy(entry.group, group, 16);
    uint8_t frame[LISTENER_SNAPSHOT_MAX_LEN];
    size_t len;
    assert(listener_snapshot_encode(frame, sizeof(frame), ++seq, clock_ms,
                                    LISTENER_SNAPSHOT_FLAG_AUTHORITATIVE, &entry, 1, &len) == LISTENER_SNAPSHOT_OK);
    assert(lab_mld_post(lab_mld_session(), frame, len));
}

static bool initialize(void)
{
    lwip_init();
    for (unsigned i = 0; i < 2; ++i) {
        struct netif *n = i ? &mesh : &lan;
        assert(netif_add_noaddr(n, NULL, setup, ip6_input) == n);
        ip6_addr_t ll;
        assert(ip6addr_aton(i ? "fe80::b" : "fe80::a", &ll));
        ip6_addr_assign_zone(&ll, IP6_UNICAST, n);
        netif_ip6_addr_set(n, 0, &ll);
        netif_ip6_addr_set_state(n, 0, IP6_ADDR_PREFERRED);
        netif_set_up(n);
        netif_set_link_up(n);
    }
    lab_bind(&lan, &mesh);
    lab_begin_auto();
    lab_auto_routes(lab_generation(), ethernet_host, thread_prefix);
    lab_enable();
    struct lab_mld_snapshot monitor = {.action = LAB_MLD_START};
    lab_mld_control(&monitor);
    assert(monitor.active);
    listener();
    return true;
}

static bool authorize(void)
{
    struct lab_group_request grant = {.action = GROUP_ON, .port = 5540, .automatic = true};
    memcpy(grant.address, group, 16);
    memcpy(grant.host, ethernet_host, 16);
    lab_group_control(&grant);
    return grant.active && grant.automatic && grant.joined;
}

static bool number(const char *s, unsigned limit, unsigned *out)
{
    if (!*s || s[strspn(s, "0123456789")]) return false;
    unsigned long long value = strtoull(s, NULL, 10);
    if (value > limit) return false;
    *out = value;
    return true;
}

static bool transit(char *line)
{
    const char *sep = " \t\r\n";
    char *time = strtok(line, sep);
    char *src = strtok(NULL, sep);
    char *sport = strtok(NULL, sep);
    char *dst = strtok(NULL, sep);
    char *dport = strtok(NULL, sep);
    char *hex = strtok(NULL, sep);
    unsigned ms, source, port;
    // The fixture represents one controller socket. The production grant
    // checks the source address and destination port, not a fixed source port.
    if (!hex || strtok(NULL, sep) || !number(time, UINT32_MAX, &ms) || ms < clock_ms ||
        !number(sport, UINT16_MAX, &source) || source != 5550 || !number(dport, UINT16_MAX, &port))
        return false;
    size_t digits = strlen(hex);
    if (digits % 2 || digits > 2 * (sizeof(wire) - 48) ||
        strspn(hex, "0123456789abcdefABCDEF") != digits) return false;
    size_t len = 48 + digits / 2, udp = len - 40;
    uint8_t packet[sizeof(wire)] = {0x60, [4] = udp >> 8, udp, SERVICE_UDP, hops,
                                   [40] = source >> 8, source, port >> 8, port, udp >> 8, udp};
    if (inet_pton(AF_INET6, src, packet + 8) != 1 || inet_pton(AF_INET6, dst, packet + 24) != 1)
        return false;
    for (size_t i = 0; i < digits; i += 2) {
        char pair[] = {hex[i], hex[i + 1], 0};
        packet[48 + i / 2] = strtoul(pair, NULL, 16);
    }
    uint16_t sum = mcast_ipv6_checksum(packet + 8, packet + 24, SERVICE_UDP, packet + 40, udp);
    if (!sum) sum = 0xffff;
    packet[46] = sum >> 8;
    packet[47] = sum;
    clock_ms = ms;
    listener();
    lab_mld_service(NULL);
    captured = 0;
    struct pbuf *p = pbuf_alloc(PBUF_LINK, len, PBUF_RAM);
    assert(p && pbuf_take(p, packet, len) == ERR_OK);
    assert(ip6_input(p, &lan) == ERR_OK);
    packet[7]--;
    if (!captured) return false;
    assert(captured == len && !memcmp(packet, wire, len));
    printf("PASS %s %s %s %s %s\n", src, sport, dst, dport, hex);
    return true;
}

int main(int argc, char **argv)
{
    if (argc == 3 && !strcmp(argv[2], "--hops-8")) hops = 8;
    else if (argc != 2) return 2;
    if (inet_pton(AF_INET6, argv[1], group) != 1 || group[1] != 0x35 ||
        mcast_validate_group(group, MCAST_SCOPE_SITE_LOCAL) != MCAST_OK) return 2;
    if (!initialize() || !authorize()) return 1;
    char line[2700];
    while (fgets(line, sizeof(line), stdin)) {
        if (!strchr(line, '\n') && !feof(stdin)) {
            int c;
            do c = getchar(); while (c != EOF && c != '\n');
            puts("DROP");
        } else if (!strcmp(line, "RENUMBER\n")) {
            // Same Ethernet source, primary and listener, new Thread /64.
            // The old grant must become unusable before the next poll.
            uint8_t replacement[8];
            memcpy(replacement, thread_prefix, sizeof(replacement));
            assert(replacement[7] == 2 && lab_group_token());
            replacement[7] = 3;
            unsigned epoch = lab_discovery_epoch();
            lab_auto_routes(lab_generation(), ethernet_host, replacement);
            assert(lab_auto_ready() && lab_discovery_epoch() == epoch + 1 && !lab_group_token());
            puts("RENUMBER");
        } else if (!strcmp(line, "OFF\n")) {
            struct lab_group_request stop = {.action = GROUP_OFF};
            lab_group_control(&stop);
            assert(!stop.active && !stop.joined && !lab_group_token());
            puts("OFF");
        } else if (!strcmp(line, "ON\n")) {
            assert(authorize());
            puts("ON");
        } else if (!transit(line)) puts("DROP");
        fflush(stdout);
    }
    struct lab_mld_snapshot monitor = {.action = LAB_MLD_STOP};
    lab_mld_control(&monitor);
    lab_disable();
    netif_remove(&mesh);
    netif_remove(&lan);
    return ferror(stdin) || ferror(stdout);
}
