#include "nd.h"
#include <stdlib.h>
#include <stdbool.h>
#include <string.h>
#include "lwip/inet_chksum.h"
#include "lwip/ip6.h"
#include "lwip/prot/nd6.h"

// The input hook runs before lwIP checks length, destination or checksum.
// Take a private copy and leave the original packet for lwIP.
struct nd_message *nd_receive(struct netif *lan, struct pbuf *packet)
{
    uint8_t h[42];
    if (pbuf_copy_partial(packet, h, sizeof(h), 0) != sizeof(h) ||
        h[0] >> 4 != 6 || h[6] != 58 || h[7] != 255 || h[41] != 0) return NULL;

#if LAB_FAST_NUD
    // OpenThread fingerprints its RA before we fill in Reachable Time.
    // Never feed a reflected copy back as a different local router.
    if (h[40] == 134 && !memcmp(h + 8, netif_ip6_addr(lan, 0)->addr, 16)) return NULL;
#endif

    // A host still performing DAD may solicit routers from :: without
    // including a source link-layer address option.
    bool unspecified = !memcmp(h + 8, (uint8_t[16]){0}, 16);
    if (unspecified) {
        if (h[40] != 133) return NULL;
    } else if (h[8] != 0xfe || (h[9] & 0xc0) != 0x80) return NULL;

    uint16_t len = ((uint16_t)h[4] << 8) | h[5];
    unsigned min;
    switch (h[40]) {
    case 133: min = 8; break;  // Router solicitation
    case 134: min = 16; break; // Router advertisement
    case 136: min = 24; break; // Neighbor advertisement
    default: return NULL;
    }
    if (len < min || len > 1460 || 40 + len > packet->tot_len) return NULL;
    ip6_addr_t dst = {0};
    memcpy(dst.addr, h + 24, 16);
    if (ip6_addr_ismulticast(&dst)) {
        if (h[40] == 133 ? !ip6_addr_isallrouters_linklocal(&dst)
                         : !ip6_addr_isallnodes_linklocal(&dst)) return NULL;
    } else {
        ip6_addr_assign_zone(&dst, IP6_UNICAST, lan);
        int slot = netif_get_ip6_addr_match(lan, &dst);
        if (slot < 0 || !ip6_addr_isvalid(netif_ip6_addr_state(lan, slot))) return NULL;
    }
    struct nd_message *msg = malloc(sizeof(*msg) + len);
    if (!msg) return NULL;
    ip6_addr_set_zero(&msg->address);
    memcpy(msg->address.addr, h + 8, 16);
    memcpy(msg->rx_destination, dst.addr, 16);
    msg->length = len;
    struct pbuf view = { .payload = msg->data, .len = len, .tot_len = len };
    if (pbuf_copy_partial(packet, msg->data, len, 40) != len ||
        ip6_chksum_pseudo(&view, 58, len, &msg->address, &dst) != 0) {
        free(msg);
        return NULL;
    }
    if (h[40] == 136 && (msg->data[8] != 0xfe || (msg->data[9] & 0xc0) != 0x80)) {
        free(msg);
        return NULL;
    }
    // Option lengths are in units of eight octets, including the header.
    for (unsigned pos = min; pos < len; ) {
        unsigned size = len - pos >= 2 ? 8u * msg->data[pos + 1] : 0;
        if (!size || size > len - pos || (unspecified && msg->data[pos] == 1)) {
            free(msg);
            return NULL;
        }
        pos += size;
    }
    return msg;
}

static err_t send_nd(struct netif *lan, ip6_addr_t dst, const uint8_t *data, uint16_t length)
{
    if (length < 8 || length > 1460) return ERR_VAL;
    if (!netif_is_up(lan) || !netif_is_link_up(lan) ||
        !ip6_addr_isvalid(netif_ip6_addr_state(lan, 0))) return ERR_IF;
    struct pbuf *p = pbuf_alloc(PBUF_IP, length, PBUF_RAM);
    if (!p) return ERR_MEM;
    ip6_addr_assign_zone(&dst, IP6_UNKNOWN, lan);
    const ip6_addr_t *src = netif_ip6_addr(lan, 0);
    memcpy(p->payload, data, length);
    uint8_t *icmp = p->payload;
#if LAB_FAST_NUD
    // RFC 4861 Reachable Time applies to the whole receiving interface.
    // Preserve an explicit value mirrored from a local router.
    if (length >= 16 && icmp[0] == 134 && icmp[1] == 0 &&
        !memcmp(icmp + 8, (uint8_t[4]){0}, 4)) {
        uint32_t ms = lwip_htonl(5000);
        memcpy(icmp + 8, &ms, sizeof(ms));
    }
#endif
    icmp[2] = icmp[3] = 0;
    uint16_t sum = ip6_chksum_pseudo(p, 58, length, src, &dst);
    memcpy(icmp + 2, &sum, 2);
    err_t err = ip6_output_if(p, src, &dst, 255, 0, 58, lan);
    pbuf_free(p);
    return err;
}

err_t nd_send(struct netif *lan, const struct nd_message *msg)
{
    return send_nd(lan, msg->address, msg->data, msg->length);
}

// The pinned ESP lwIP sets Router on normal replies, but omits it for
// DAD. Handle only direct probes for our preferred link-local gateway.
// In particular, lwIP must still detect duplicates of tentative addresses.
bool nd_router_dad(struct netif *lan, struct pbuf *packet, const uint8_t h[48])
{
    const ip6_addr_t *ll = netif_ip6_addr(lan, 0);
    uint8_t target[16];
    if (packet->len < 40 || h[6] != 58 || h[40] != 135 ||
        memcmp(h + 8, (uint8_t[16]){0}, 16) || lan->hwaddr_len != 6 ||
        netif_ip6_addr_state(lan, 0) != IP6_ADDR_PREFERRED || !ip6_addr_islinklocal(ll) ||
        pbuf_copy_partial(packet, target, 16, 48) != 16 || memcmp(target, ll->addr, 16)) return false;

    ip6_addr_t dst = {0}, src = {0};
    ip6_addr_set_solicitednode(&dst, ll->addr[3]);
    unsigned length = ((unsigned)h[4] << 8) | h[5];
    if (h[0] >> 4 != 6 || h[7] != 255 || h[41] || memcmp(h + 24, dst.addr, 16) ||
        length < 24 || length > 1460 || packet->tot_len != length + 40) return true;
    struct pbuf view = *packet;
    view.payload = (uint8_t *)view.payload + 40;
    view.len -= 40;
    view.tot_len -= 40;
    if (ip6_chksum_pseudo(&view, 58, length, &src, &dst)) return true;
    for (unsigned pos = 64; pos < packet->tot_len; ) {
        uint8_t opt[2];
        if (pbuf_copy_partial(packet, opt, 2, pos) != 2 || opt[0] == 1 || !opt[1] ||
            pos + 8u * opt[1] > packet->tot_len) return true;
        pos += 8u * opt[1];
    }
    uint8_t na[32] = {136, [4] = ND6_FLAG_ROUTER | ND6_FLAG_OVERRIDE, [24] = 2, 1};
    memcpy(na + 8, target, 16);
    memcpy(na + 26, lan->hwaddr, 6);
    ip6_addr_set_allnodes_linklocal(&dst);
    // If we could not answer, leave lwIP's original conflict defense intact.
    return send_nd(lan, dst, na, sizeof(na)) == ERR_OK;
}

bool nd_onlink(struct netif *lan, struct nd_address *state, const uint8_t *prefix)
{
    const ip6_addr_t *ll = netif_ip6_addr(lan, 0);
    bool active = prefix && netif_is_up(lan) && netif_is_link_up(lan) &&
                  ip6_addr_isvalid(netif_ip6_addr_state(lan, 0)) && ip6_addr_islinklocal(ll);
    ip6_addr_t next = {0};
    if (active) {
        memcpy(next.addr, prefix, 8);
        memcpy(&next.addr[2], &ll->addr[2], 8);
    }

    return nd_static_address(lan, state, active ? &next : NULL);
}

bool nd_static_address(struct netif *lan, struct nd_address *state, const ip6_addr_t *desired)
{
    state->duplicated = false;
    state->tentative = false;
    int old = state->owned;
    if (old >= 0) {
        bool ours = ip6_addr_cmp(netif_ip6_addr(lan, old), &state->assigned) &&
                    netif_ip6_addr_isstatic(lan, old);
        if (!ours || ip6_addr_isinvalid(netif_ip6_addr_state(lan, old))) {
            state->owned = -1;
        } else if (!desired || !ip6_addr_cmp(desired, &state->assigned)) {
            netif_ip6_addr_set_state(lan, old, IP6_ADDR_INVALID);
            state->owned = -1;
        }
    }
    if (!desired) return false;

    // Never remove an existing address on withdrawal. Only static addresses
    // imply an on-link route for the entire /64 in lwIP.
    s8_t slot = netif_get_ip6_addr_match(lan, desired);
    if (slot < 0) {
        if (netif_add_ip6_address(lan, desired, &slot) != ERR_OK) return false;
#if LWIP_IPV6_ADDRESS_LIFETIMES
        netif_ip6_addr_set_valid_life(lan, slot, IP6_ADDR_LIFE_STATIC);
        netif_ip6_addr_set_pref_life(lan, slot, IP6_ADDR_LIFE_STATIC);
#endif
        state->assigned = *desired;
        state->owned = slot;
    }
    state->duplicated = ip6_addr_isduplicated(netif_ip6_addr_state(lan, slot));
    state->tentative = state->owned == slot && ip6_addr_istentative(netif_ip6_addr_state(lan, slot));
    return netif_ip6_addr_isstatic(lan, slot) && ip6_addr_isvalid(netif_ip6_addr_state(lan, slot));
}
