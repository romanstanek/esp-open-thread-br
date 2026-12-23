#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "thread_listeners.h"

// Offline, serialized handoff of the Thread multicast listener table toward
// the tracker owned by the Ethernet side (Milestone 4). Not wired into
// firmware. Pure C with no platform, lwIP, OpenThread, heap, lock, or
// wall-clock dependencies.
//
// The producer (the context holding the OpenThread lock) encodes a complete
// table snapshot into a self-contained byte frame. Any transport may carry
// the frame by value. The consumer (the context owning the tracker, for
// example the TCP/IP thread) validates and applies it through the existing
// thread_listeners adapter. The producer never touches the tracker and the
// consumer never touches OpenThread.
//
// Both sides read the same monotonic millisecond clock. The consumer never
// enables forwarding, never transmits, and never touches MCAST_LINK_ETHERNET
// entries or the duplicate suppression cache.
//
// Fail closed: the Thread view is live only after a complete, authoritative,
// fresh snapshot was applied. A role-loss or overflow marker, a damaged
// frame, a frame older than max_age_ms, a clock disagreement, tracker
// capacity loss, or silence longer than max_age_ms each drop every
// MCAST_LINK_THREAD entry. A replayed or reordered frame changes nothing.
//
// Frame layout, big-endian:
//   0  u32 magic        4  u8 version     5  u8 flags      6  u16 count
//   8  u64 seq         16  u64 captured_ms
//  24  count * { u8 group[16], u32 remaining_ttl_ms }
//   .  u32 CRC-32 (IEEE, reflected) over every preceding byte

enum {
    LISTENER_SNAPSHOT_MAGIC = 0x544c5348u, // "TLSH"
    LISTENER_SNAPSHOT_VERSION = 1u,
    LISTENER_SNAPSHOT_MAX_ENTRIES = THREAD_LISTENERS_MAX_SNAPSHOT,
    LISTENER_SNAPSHOT_HEADER_LEN = 24u,
    LISTENER_SNAPSHOT_ENTRY_LEN = 20u,
    LISTENER_SNAPSHOT_TRAILER_LEN = 4u,
    LISTENER_SNAPSHOT_MAX_LEN = LISTENER_SNAPSHOT_HEADER_LEN +
                                LISTENER_SNAPSHOT_MAX_ENTRIES * LISTENER_SNAPSHOT_ENTRY_LEN +
                                LISTENER_SNAPSHOT_TRAILER_LEN,
    // The producer must send at least this often, changed or not.
    LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS = 5000u,
};

enum {
    // Producer is attached and Primary Backbone Router. Without this flag
    // the frame is a role-loss marker and must carry no entries.
    LISTENER_SNAPSHOT_FLAG_AUTHORITATIVE = 0x01u,
    // The table did not fit or could not be read completely. Must carry no
    // entries: a partial table is never handed over.
    LISTENER_SNAPSHOT_FLAG_OVERFLOW = 0x02u,
};

// LISTENER_SNAPSHOT_OK from apply means the Thread view is live and complete.
// Every other status leaves it either unchanged (INVALID_ARG, REPLAY while
// still fresh) or cleared.
enum listener_snapshot_status {
    LISTENER_SNAPSHOT_OK = 0,
    LISTENER_SNAPSHOT_ERR_INVALID_ARG,
    LISTENER_SNAPSHOT_ERR_NO_SPACE,  // encode: buffer too small
    LISTENER_SNAPSHOT_ERR_MALFORMED, // framing, version, flags, CRC, zero seq or TTL
    LISTENER_SNAPSHOT_ERR_OVERFLOW,  // too many entries, or an overflow marker
    LISTENER_SNAPSHOT_ERR_REPLAY,    // seq not newer than the last accepted frame
    LISTENER_SNAPSHOT_ERR_STALE,     // captured more than max_age_ms ago
    LISTENER_SNAPSHOT_ERR_CLOCK,     // captured in the future, or time went backwards
    LISTENER_SNAPSHOT_ERR_FULL,      // tracker could not hold the whole snapshot
    LISTENER_SNAPSHOT_ROLE_LOST,     // valid role-loss marker applied
};

struct listener_snapshot_config {
    uint32_t max_age_ms; // > 0; oldest capture that may be applied or stay live
};

struct listener_snapshot_stats {
    uint32_t applied;
    uint32_t replayed;
    uint32_t malformed;
    uint32_t overflow;
    uint32_t stale;           // rejected on arrival as too old
    uint32_t clock;
    uint32_t role_lost;
    uint32_t tracker_full;
    uint32_t aged_out;        // live view dropped after producer silence
    uint32_t transit_expired; // entries whose lifetime ended before apply
};

struct listener_snapshot_result {
    struct thread_listeners_result table;
    uint16_t transit_expired;
};

// One-slot, latest-wins transport between the producer and the consumer.
// A frame is a complete table, so a newer frame replaces an undelivered one
// and nothing is queued. The mailbox has no lock of its own: the caller
// serializes post, take and init (for example with one short mutex), and
// applies the taken copy outside that lock.
struct listener_snapshot_mailbox_stats {
    uint32_t posted;
    uint32_t superseded; // undelivered frames replaced by a newer one
    uint32_t taken;
    uint32_t rejected;   // posts refused; the slot kept its previous content
};

struct listener_snapshot_mailbox {
    bool pending;
    uint16_t len;
    uint64_t last_seq; // newest sequence ever accepted, 0 before the first
    struct listener_snapshot_mailbox_stats stats;
    uint8_t frame[LISTENER_SNAPSHOT_MAX_LEN];
};

struct listener_snapshot_rx {
    bool initialized;
    bool live;
    struct listener_snapshot_config cfg;
    struct thread_listeners source;
    uint64_t last_seq;    // 0 before the first accepted frame
    uint64_t captured_ms; // latest valid capture time, including markers
    struct listener_snapshot_stats stats;
    struct thread_listeners_entry entries[LISTENER_SNAPSHOT_MAX_ENTRIES]; // decode scratch
};

// Frame length for count entries. Returns 0 when count exceeds the maximum.
size_t listener_snapshot_size(size_t count);

// Producer side. seq must be non-zero and strictly increase for the lifetime
// of the consumer, including role-loss and overflow markers. captured_ms is
// the shared monotonic clock at the moment the table was read. Entries carry
// the lifetime remaining at captured_ms, and a zero lifetime is rejected:
// drop such entries before encoding so they never gain a default lease.
// Marker frames (not AUTHORITATIVE, or OVERFLOW) require count == 0.
// On any error *len is 0 and buf is untouched. More than
// LISTENER_SNAPSHOT_MAX_ENTRIES entries returns ERR_OVERFLOW: send an
// overflow marker instead.
enum listener_snapshot_status listener_snapshot_encode(uint8_t *buf, size_t cap, uint64_t seq,
                                                       uint64_t captured_ms, uint8_t flags,
                                                       const struct thread_listeners_entry *entries,
                                                       size_t count, size_t *len);

struct listener_snapshot_config listener_snapshot_config_default(void);

// Initialize the consumer with cfg (or defaults when cfg == NULL). Starts
// without a live view. On failure, leaves *rx zeroed and uninitialized.
// Reinitialize when the producer restarts its sequence or the tracker is
// replaced or reset.
enum listener_snapshot_status listener_snapshot_rx_init(struct listener_snapshot_rx *rx,
                                                        const struct listener_snapshot_config *cfg);

// Consumer side. Validate one frame and make the tracker's Thread entries
// match it. Lifetimes are reduced by the time spent in transit, and entries
// that ran out are left out. out may be NULL.
enum listener_snapshot_status listener_snapshot_apply(struct listener_snapshot_rx *rx,
                                                      struct mcast_tracker *tracker,
                                                      const uint8_t *frame, size_t len,
                                                      uint64_t now_ms,
                                                      struct listener_snapshot_result *out);

// Expire due entries and drop the Thread view when the live snapshot is
// older than max_age_ms or time went backwards. Call at least once per
// max_age_ms. Returns whether the view is still live.
bool listener_snapshot_poll(struct listener_snapshot_rx *rx, struct mcast_tracker *tracker,
                            uint64_t now_ms);

// Drop the Thread view (for example before releasing the tracker). Later
// frames still need a newer seq. Returns the number of entries cleared.
size_t listener_snapshot_stop(struct listener_snapshot_rx *rx, struct mcast_tracker *tracker,
                              uint64_t now_ms);

// Empty the mailbox and forget its sequence. Do this together with
// listener_snapshot_rx_init when the producer restarts its sequence.
void listener_snapshot_mailbox_init(struct listener_snapshot_mailbox *mb);

// Producer side. Store a copy of an encoded frame, replacing any frame the
// consumer has not taken yet. Validate the frame before trusting its
// sequence. The consumer checks the copy again after transfer. A frame whose
// sequence is not newer than every frame accepted before returns ERR_REPLAY,
// so a late table can never displace a newer role-loss marker. Any error
// leaves the slot unchanged: the consumer then fails closed through ageing.
enum listener_snapshot_status listener_snapshot_post(struct listener_snapshot_mailbox *mb,
                                                     const uint8_t *frame, size_t len);

// Consumer side. Move the pending frame into buf and return its length, or
// 0 when nothing is pending. A buffer smaller than the pending frame also
// returns 0 and keeps the frame: use LISTENER_SNAPSHOT_MAX_LEN bytes.
size_t listener_snapshot_take(struct listener_snapshot_mailbox *mb, uint8_t *buf, size_t cap);

struct listener_snapshot_mailbox_stats
listener_snapshot_mailbox_get_stats(const struct listener_snapshot_mailbox *mb);

// Consumer step for the result of listener_snapshot_take. Applies the frame
// when len > 0, otherwise polls, so every call also enforces max_age_ms.
// Call at least once per max_age_ms. *status (may be NULL) receives the
// apply status and is left untouched when len == 0. Returns whether the
// Thread view is live.
bool listener_snapshot_service(struct listener_snapshot_rx *rx, struct mcast_tracker *tracker,
                               const uint8_t *frame, size_t len, uint64_t now_ms,
                               enum listener_snapshot_status *status);

bool listener_snapshot_is_live(const struct listener_snapshot_rx *rx);
struct listener_snapshot_stats listener_snapshot_get_stats(const struct listener_snapshot_rx *rx);
const char *listener_snapshot_status_str(enum listener_snapshot_status status);

// Host experiment only. Prepare a writable IPv6 datagram for the opposite
// link. Require a fresh primary BBR view in both directions, including when
// the Ethernet listener survives a demotion. On success strip padding from
// *len and decrement Hop Limit once. Denials leave the datagram untouched.
// The caller owns serialization and must not pass the result to another
// forwarding path that decrements Hop Limit again. No packet is transmitted.
struct mcast_decision listener_snapshot_prepare(struct listener_snapshot_rx *rx,
                                                struct mcast_tracker *tracker,
                                                enum mcast_link ingress, uint8_t *packet,
                                                size_t *len, uint64_t now_ms);
