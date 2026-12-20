#pragma once
struct netif;

void lab_bind(struct netif *eth, struct netif *thread);
void lab_enable(void);
void lab_stats(void);
