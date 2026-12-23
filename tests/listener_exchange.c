#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#include "listener_exchange.h"

enum { CAP = LISTENER_SNAPSHOT_MAX_LEN, FRAMES = 8192, BATCH = 64 };

// Alternate full and partial tables with role-loss markers. Vary both
// the lengths and the bytes throughout the frame with the sequence.
static size_t encode(uint8_t *frame, uint64_t seq)
{
    struct thread_listeners_entry entries[LISTENER_SNAPSHOT_MAX_ENTRIES] = {0};
    size_t count = seq % 16 == 1 ? LISTENER_SNAPSHOT_MAX_ENTRIES : seq % 16;
    for (size_t i = 0; i < count; i++) {
        entries[i].group[0] = 0xff;
        entries[i].group[1] = 5;
        entries[i].group[14] = (uint8_t)seq;
        entries[i].group[15] = (uint8_t)(i + 1);
        entries[i].ttl_ms = (uint32_t)(1000 + seq + i);
    }
    size_t len;
    assert(listener_snapshot_encode(frame, CAP, seq, seq * 100, count ? LISTENER_SNAPSHOT_FLAG_AUTHORITATIVE : 0,
                                    entries, count, &len) == LISTENER_SNAPSHOT_OK);
    return len;
}

static void contention(void)
{
    struct listener_exchange exchange = LISTENER_EXCHANGE_INIT;
    uint8_t first[CAP], marker[CAP], out[CAP];
    size_t full = encode(first, 1), short_len = encode(marker, 16);
    assert(full == CAP);
    assert(!listener_exchange_post(NULL, first, full, 1));
    assert(!listener_exchange_take(NULL, out, CAP, NULL));
    assert(!listener_exchange_take(&exchange, out, CAP, NULL));
    assert(listener_exchange_post(&exchange, first, full, 1));

    memset(out, 0xaa, CAP);
    assert(!atomic_flag_test_and_set(&exchange.busy));
    assert(!listener_exchange_post(&exchange, marker, short_len, 1));
    assert(!listener_exchange_take(&exchange, out, CAP, NULL));
    atomic_flag_clear(&exchange.busy);
    assert(!listener_exchange_post(&exchange, NULL, full, 1));
    assert(!listener_exchange_take(&exchange, NULL, CAP, NULL));
    assert(!listener_exchange_take(&exchange, out, CAP - 1, NULL));
    for (size_t i = 0; i < CAP; i++) assert(out[i] == 0xaa);
    assert(listener_exchange_take(&exchange, out, CAP, NULL) == full);
    assert(!memcmp(first, out, full));
    assert(!listener_exchange_post(&exchange, first, full, 1)); // replay after take

    assert(listener_exchange_post(&exchange, first, encode(first, 2), 1));
    assert(listener_exchange_post(&exchange, marker, short_len, 1));
    assert(!listener_exchange_post(&exchange, first, encode(first, 3), 1));
    first[0] ^= 1;
    assert(!listener_exchange_post(&exchange, first, listener_snapshot_size(3), 1));
    assert(listener_exchange_take(&exchange, out, CAP, NULL) == short_len);
    assert(!memcmp(marker, out, short_len));
    assert(!listener_exchange_take(&exchange, out, CAP, NULL));
}

static struct listener_exchange channel = LISTENER_EXCHANGE_INIT;
static atomic_uint observed;
static unsigned taken;

static void *produce(void *unused)
{
    (void)unused;
    uint8_t frame[CAP];
    for (unsigned seq = 1; seq <= FRAMES; seq++) {
        size_t len = encode(frame, seq);
        while (!listener_exchange_post(&channel, frame, len, seq)) sched_yield();
        memset(frame, 0xa5, CAP);
        // Require both a role-loss marker and a full table in each batch.
        if (seq % BATCH <= 1) {
            while (atomic_load(&observed) != seq) sched_yield();
        }
    }
    return NULL;
}

static void *consume(void *unused)
{
    (void)unused;
    uint8_t frame[CAP], expected[CAP];
    uint64_t last = 0;
    while (last < FRAMES) {
        unsigned session = 0;
        size_t len = listener_exchange_take(&channel, frame, CAP, &session);
        if (!len) {
            sched_yield();
            continue;
        }
        assert(len >= listener_snapshot_size(0));
        uint64_t seq = 0;
        for (size_t i = 8; i < 16; i++) seq = (seq << 8) | frame[i];
        assert(seq > last && seq <= FRAMES && session == seq);
        assert(encode(expected, seq) == len && !memcmp(frame, expected, len));
        last = seq;
        taken++;
        atomic_store(&observed, (unsigned)seq);
    }
    return NULL;
}

int main(void)
{
    alarm(30);
    contention();
    pthread_t writer, reader;
    assert(!pthread_create(&reader, NULL, consume, NULL));
    assert(!pthread_create(&writer, NULL, produce, NULL));
    assert(!pthread_join(writer, NULL));
    assert(!pthread_join(reader, NULL));
    struct listener_snapshot_mailbox_stats stats = listener_snapshot_mailbox_get_stats(&channel.slot);
    assert(!channel.slot.pending && stats.posted == FRAMES && !stats.rejected);
    assert(stats.taken == taken && taken >= 2 * FRAMES / BATCH);
    assert(stats.taken + stats.superseded == stats.posted);
    puts("PASS  concurrent listener handoff, contention, supersession and full frame integrity");
    return 0;
}
