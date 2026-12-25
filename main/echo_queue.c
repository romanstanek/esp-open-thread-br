#include "echo_queue.h"

#include <inttypes.h>
#include <stdio.h>

#ifdef ESP_PLATFORM
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
static portMUX_TYPE queue_lock = portMUX_INITIALIZER_UNLOCKED;
#define QUEUE_ENTER() portENTER_CRITICAL(&queue_lock)
#define QUEUE_EXIT() portEXIT_CRITICAL(&queue_lock)
#else
// Single-threaded host replay supplies the simulated clock.
extern int64_t esp_timer_get_time(void);
#define QUEUE_ENTER() ((void)0)
#define QUEUE_EXIT() ((void)0)
#endif

enum { DEPTH = 32, ENTRY_CHARS = 13 };

struct event {
    uint32_t ms;
    uint16_t seq;
    char stage;
};

static struct queue_history {
    struct event entries[DEPTH];
    uint32_t total;
    unsigned next, count;
} history;

void lab_echo_queue_record(uint16_t seq, char stage)
{
    switch (stage) {
    case 'e': case 'w': case 'f': case 'a': case 'p':
    case 'u': case 'q': case 'd': case 'x':
        break;
    default:
        return;
    }

    QUEUE_ENTER();
    const uint32_t ms = (uint32_t)(esp_timer_get_time() / 1000);
    history.entries[history.next] = (struct event){ms, seq, stage};
    history.next = (history.next + 1) % DEPTH;
    if (history.count < DEPTH) ++history.count;
    if (history.total < UINT32_MAX) ++history.total;
    QUEUE_EXIT();
}

void lab_echo_queue_print(void)
{
    struct queue_history snapshot;
    QUEUE_ENTER();
    snapshot = history;
    QUEUE_EXIT();

    char entries[DEPTH * ENTRY_CHARS + 1] = "-";
    unsigned slot = (snapshot.next + DEPTH - snapshot.count) % DEPTH;
    for (unsigned i = 0; i < snapshot.count; ++i) {
        const struct event *event = &snapshot.entries[slot];
        snprintf(entries + i * ENTRY_CHARS, ENTRY_CHARS + 1, "%04x%08" PRIx32 "%c",
                 (unsigned)event->seq, event->ms, event->stage);
        slot = (slot + 1) % DEPTH;
    }
    printf("echo_queue total=%" PRIu32 " entries=%s\n", snapshot.total, entries);
}
