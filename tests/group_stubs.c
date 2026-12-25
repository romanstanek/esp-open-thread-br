// Unicast transit tests link the forwarding hooks without a Backbone
// Router, so the node never becomes primary and no group packet is queued.
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "btmf.h"
#include "group_tx.h"

unsigned lab_btmf_primary(void) { return 0; }
unsigned lab_btmf_standby(void) { return 0; }
unsigned lab_group_sent(void) { return 0; }
unsigned lab_group_dropped(void) { return 0; }

bool lab_group_enqueue(unsigned token, const uint8_t *packet, size_t len, uint64_t now_ms)
{
    (void)token; (void)packet; (void)len; (void)now_ms;
    return false;
}
