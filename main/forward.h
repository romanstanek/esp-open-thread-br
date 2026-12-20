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
