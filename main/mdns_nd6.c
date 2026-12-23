// Compile the pinned lwIP ND6 implementation unchanged in this translation
// unit. Its public lookup queues an unresolved packet beyond socket close.
// The private lookup starts the same solicitation without taking a packet.
#include "nd6.c"
#include "mdns_nd6.h"

err_t lab_mdns_resolve(struct netif *lan, const ip6_addr_t *dst)
{
    if (!ip6_addr_islinklocal(dst)) return ERR_ARG;
    s8_t index = nd6_get_next_hop_entry(dst, lan);
    if (index < 0) return index;
    const struct nd6_neighbor_cache_entry *entry = &neighbor_cache[index];
    if (entry->netif != lan || !ip6_addr_eq(&entry->next_hop_address, dst)) return ERR_RTE;
    switch (entry->state) {
    case ND6_INCOMPLETE:
        return ERR_INPROGRESS;
#if LWIP_ND6_SUPPORT_STATIC_ENTRIES
    case ND6_STATIC:
#endif
    case ND6_REACHABLE:
    case ND6_STALE:
    case ND6_DELAY:
    case ND6_PROBE:
        return ERR_OK;
    default:
        return ERR_RTE;
    }
}
