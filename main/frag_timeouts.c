#include "frag_timeouts.h"

#include <inttypes.h>
#include <stdbool.h>
#include <stdio.h>

#ifdef ESP_PLATFORM
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
static portMUX_TYPE frag_lock = portMUX_INITIALIZER_UNLOCKED;
#define FRAG_ENTER() portENTER_CRITICAL(&frag_lock)
#define FRAG_EXIT() portEXIT_CRITICAL(&frag_lock)
#else
// Single-threaded host replay supplies the simulated clock.
extern int64_t esp_timer_get_time(void);
#define FRAG_ENTER() ((void)0)
#define FRAG_EXIT() ((void)0)
#endif

enum { DEPTH = 8, ENTRY_CHARS = 25 };

struct event {
    uint32_t ms;
    uint16_t identifier, seq, tag, offset;
    char type;
};

static struct frag_history {
    struct event entries[DEPTH];
    uint32_t total;
    unsigned next, count;
} history;

static uint16_t read_be16(const uint8_t *p)
{
    return (uint16_t)((p[0] << 8) | p[1]);
}

static bool unicast(const uint8_t *address)
{
    if (address[0] == 0xff) return false;
    for (unsigned i = 0; i < 16; ++i)
        if (address[i]) return true;
    return false;
}

void lab_frag_timeout_record(const uint8_t *header, uint16_t tag, uint16_t offset)
{
    // A partial datagram identifies a header, but cannot prove a valid checksum.
    if (!header || offset < 48 || offset >= 1280 || offset % 8 ||
        header[0] >> 4 != 6 || read_be16(header + 4) != 1280 - 40 || header[6] != 58 ||
        !unicast(header + 8) || !unicast(header + 24) ||
        (header[40] != 128 && header[40] != 129) || header[41] != 0)
        return;

    struct event event = {
        .identifier = read_be16(header + 44),
        .seq = read_be16(header + 46),
        .tag = tag,
        .offset = offset,
        .type = header[40] == 128 ? 'r' : 'p',
    };
    FRAG_ENTER();
    event.ms = (uint32_t)(esp_timer_get_time() / 1000);
    history.entries[history.next] = event;
    history.next = (history.next + 1) % DEPTH;
    if (history.count < DEPTH) ++history.count;
    if (history.total < UINT32_MAX) ++history.total;
    FRAG_EXIT();
}

void lab_frag_timeout_print(void)
{
    struct frag_history snapshot;
    FRAG_ENTER();
    snapshot = history;
    FRAG_EXIT();

    char entries[DEPTH * ENTRY_CHARS + 1] = "-";
    unsigned slot = (snapshot.next + DEPTH - snapshot.count) % DEPTH;
    for (unsigned i = 0; i < snapshot.count; ++i) {
        const struct event *event = &snapshot.entries[slot];
        snprintf(entries + i * ENTRY_CHARS, ENTRY_CHARS + 1, "%c%08" PRIx32 "%04x%04x%04x%04x",
                 event->type, event->ms, (unsigned)event->identifier, (unsigned)event->seq,
                 (unsigned)event->tag, (unsigned)event->offset);
        slot = (slot + 1) % DEPTH;
    }
    printf("frag_timeouts total=%" PRIu32 " entries=%s\n", snapshot.total, entries);
}
