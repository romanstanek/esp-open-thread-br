#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
// One isolated echo stream at an independent Thread peer. Bit i denotes
// sequence i, never an acknowledgement of radio or end-to-end delivery.
struct lab_peer_trace {
    uint8_t host[16], peer[16];
    uint64_t received, accepted, failed;
    unsigned identifier, payload;
    bool start, ok, conflict;
};
void lab_peer_control(void *arg);
// Departing gateway, TCP/IP thread only. Bit i records a valid echo
// reply rejected by the disabled policy after one intentional stop.
struct lab_drop_trace {
    uint8_t host[16], peer[16];
    uint64_t rejected;
    unsigned identifier, payload, first_seq, first_us;
    bool start, ok, conflict;
};
void lab_drop_control(void *arg);
// Active gateway. Ethernet output acceptance does not imply delivery.
struct lab_return_trace {
    uint8_t host[16], peer[16];
    uint64_t seen, admitted, accepted, failed;
    unsigned identifier, payload, elapsed_us;
    bool start, ok, conflict;
};
void lab_return_control(void *arg);
// Survivor, TCP/IP thread only. Bit i records sequence i after the
// promotion FIFO, before lwIP output. Independent streams per peer.
struct lab_admit_trace {
    uint8_t host[16], peer[2][16];
    uint64_t admitted[2];
    unsigned identifier[2], payload[2], elapsed_us;
    bool start, ok, conflict;
};
void lab_admit_control(void *arg);
// TCP/IP thread only. Admission to lwIP is independent of LAN delivery.
struct lab_report_trace {
    uint8_t host[16], peer[16];
    unsigned seen, admitted, first_us, elapsed_us;
    bool start, ok, conflict;
};
void lab_report_control(void *arg);
void lab_stop_forwarding(void);
struct lab_pair {
    uint8_t host[16], peer[16];
    unsigned session, discovery;
    bool accepted;
};
void lab_pair_control(void *arg);
struct lab_matter {
    uint8_t host[16], peer[16], second[16];
    unsigned session, discovery;
    uint16_t client_port;
    bool dual, accepted;
};
void lab_matter_control(void *arg);
struct netif;
struct pbuf;
void lab_set_nd_receiver(void (*receiver)(struct pbuf *));
#ifdef LAB_USB_RECOVERY
bool lab_usb_available(void);
#endif
bool lab_enabled(void);

void lab_bind(struct netif *eth, struct netif *thread);
void lab_enable(void);
void lab_disable(void);
void lab_stats(void);
#ifdef LAB_MLD
// Called only on the TCP/IP thread. Observation never turns on forwarding.
struct lab_mld_snapshot {
    enum { LAB_MLD_STATUS, LAB_MLD_START, LAB_MLD_STOP } action;
    bool active;
    bool querier, forwarding;
    unsigned listeners, packets, joins, leaves, full, queries, rejected;
#ifdef LAB_BBR
    bool thread_live;
    unsigned thread_groups, applied, role_lost, aged_out, incomplete;
#endif
};
void lab_mld_control(void *arg);
#ifdef LAB_BBR
// The infra task samples this token before acquiring the OpenThread lock.
unsigned lab_mld_session(void);
bool lab_mld_post(unsigned session, const uint8_t *frame, size_t len);
void lab_mld_service(void *arg); // TCP/IP task only
#endif
#endif

// Per-counter snapshots. Reinjection still goes through normal IP checks.
struct lab_hold_stats {
    unsigned enqueued, reinjected, expired, cancelled, full, no_memory, max_wait_ms;
};
struct lab_hold_stats lab_hold_stats(void);

// Announce promotion under the OT lock. Drain only on the lwIP thread.
void lab_hold_transit(void);
unsigned lab_hold_token(void);
// Absolute uptime in milliseconds. Zero cancels the entire batch.
void lab_finish_hold(unsigned token, uint64_t deliver_before_ms);
