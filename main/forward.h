#pragma once
#include <stdbool.h>
struct netif;
struct pbuf;
void lab_set_nd_receiver(void (*receiver)(struct pbuf *));
bool lab_enabled(void);

void lab_bind(struct netif *eth, struct netif *thread);
void lab_enable(void);
void lab_disable(void);
void lab_stats(void);

// Per-counter snapshots. Reinjection still goes through normal IP checks.
struct lab_hold_stats {
    unsigned enqueued, reinjected, expired, cancelled, full, no_memory, max_wait_ms;
};
struct lab_hold_stats lab_hold_stats(void);

// Announce promotion under the OT lock. Drain only on the lwIP thread.
void lab_hold_transit(void);
unsigned lab_hold_token(void);
void lab_finish_hold(unsigned token, bool deliver);
