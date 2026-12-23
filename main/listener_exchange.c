#include "listener_exchange.h"

bool listener_exchange_post(struct listener_exchange *exchange, const uint8_t *frame, size_t len, unsigned session)
{
    if (!exchange || atomic_flag_test_and_set_explicit(&exchange->busy, memory_order_acquire)) return false;
    bool posted = listener_snapshot_post(&exchange->slot, frame, len) == LISTENER_SNAPSHOT_OK;
    if (posted) exchange->session = session;
    atomic_flag_clear_explicit(&exchange->busy, memory_order_release);
    return posted;
}

size_t listener_exchange_take(struct listener_exchange *exchange, uint8_t *buf, size_t cap, unsigned *session)
{
    if (!exchange || atomic_flag_test_and_set_explicit(&exchange->busy, memory_order_acquire)) return 0;
    size_t len = listener_snapshot_take(&exchange->slot, buf, cap);
    if (len && session) *session = exchange->session;
    atomic_flag_clear_explicit(&exchange->busy, memory_order_release);
    return len;
}
