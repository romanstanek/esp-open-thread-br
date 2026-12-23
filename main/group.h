#pragma once
#include "listener_snapshot.h"
struct netif;
struct pbuf;
struct lab_group_request {
    enum { GROUP_STATUS, GROUP_ON, GROUP_OFF } action;
    uint8_t address[16], host[16];
    uint16_t port;
    bool automatic, active, joined;
    unsigned queued, sent, dropped, ethernet, errors, rejected;
};
void lab_group_control(void *arg);
unsigned lab_group_token(void);
void lab_group_revoke(void);

struct group_context {
    struct netif *lan, *mesh;
    struct mcast_tracker *tracker;
    struct listener_snapshot_rx *receiver;
    unsigned primary, monitor, generation;
    uint64_t now;
};
void group_sync(const struct group_context *ctx, struct lab_group_request *request);
void group_close(struct mcast_tracker *tracker, struct netif *lan);
void group_forward(const struct group_context *ctx, struct netif *in, struct pbuf *packet);
