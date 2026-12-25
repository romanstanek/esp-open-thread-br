#pragma once
#include "listener_snapshot.h"
struct netif;
struct pbuf;
struct lab_group_request {
    enum { GROUP_STATUS, GROUP_ON, GROUP_OFF, GROUP_STANDBY } action;
    uint8_t address[16], host[16];
    uint16_t port;
    bool automatic, active, joined, pending;
    unsigned expected_primary; // standby preflight under the OpenThread lock
    unsigned queued, sent, dropped, ethernet, errors, rejected;
};
void lab_group_control(void *arg);
unsigned lab_group_token(void);
uint64_t lab_group_now(void);
void lab_group_revoke(void);
// TCP/IP thread only. Cancel active or pending grants when the wired host becomes local.
void lab_group_local_address(const uint8_t address[16]);
// TCP/IP thread only. Forget a lost join before queued traffic drains.
void lab_group_check_membership(struct netif *lan);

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
