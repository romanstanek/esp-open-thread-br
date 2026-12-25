// Exercise the firmware ring across clock, sequence, index and counter boundaries.
#include <assert.h>
#include <stdint.h>
#include "../main/echo_queue.c"

static int64_t tick;
int64_t esp_timer_get_time(void) { return tick * 1000; }

int main(void)
{
    lab_echo_queue_record(123, '?');
    assert(!history.count && !history.total);
    lab_echo_queue_print();
    for (unsigned i = 0; i < 34; ++i) {
        tick = (int64_t)UINT32_MAX - 16 + i;
        lab_echo_queue_record((uint16_t)(65527 + i / 2), i % 2 ? 'q' : 'e');
    }
    assert(history.count == DEPTH && history.next == 2 && history.total == 34);
    lab_echo_queue_print();
    history.total = UINT32_MAX - 1;
    lab_echo_queue_record(42, 'w');
    lab_echo_queue_record(42, 'd');
    assert(history.count == DEPTH && history.next == 4 && history.total == UINT32_MAX);
    lab_echo_queue_print();
    return 0;
}
