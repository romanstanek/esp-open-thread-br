// Exercise the reassembly timeout filter and ring without a live OT instance.
#include <assert.h>
#include <stdint.h>
#include "../main/frag_timeouts.c"

static int64_t tick;
int64_t esp_timer_get_time(void) { return tick * 1000; }

static uint8_t header[48] = {
    [0] = 0x6a, [4] = 4, [5] = 0xd8, [6] = 58, [7] = 64,
    [8] = 0xfd, [24] = 0xfe, [40] = 128, [44] = 0xab, [45] = 0xcd,
};

static void invalid_byte(unsigned index, uint8_t value)
{
    const uint8_t saved = header[index];
    header[index] = value;
    lab_frag_timeout_record(header, 123, 48);
    header[index] = saved;
}

static void record(unsigned i)
{
    const uint16_t seq = (uint16_t)(0xfffa + i);
    const uint16_t offset = i % 2 ? 1272 : 48;
    tick = (int64_t)UINT32_MAX - 5 + i;
    header[40] = i % 2 ? 129 : 128;
    header[46] = seq >> 8;
    header[47] = (uint8_t)seq;
    lab_frag_timeout_record(header, 0x1234 + i, offset);
    const struct event *entry = &history.entries[i % 8];
    assert(entry->type == (i % 2 ? 'p' : 'r') && entry->ms == (uint32_t)(i - 6));
    assert(entry->identifier == 0xabcd && entry->seq == seq);
    assert(entry->tag == 0x1234 + i && entry->offset == offset);
}

int main(void)
{
    lab_frag_timeout_record(NULL, 123, 48);
    invalid_byte(0, 0x40);
    invalid_byte(4, 0);
    invalid_byte(5, 0xd9);
    invalid_byte(6, 17);
    invalid_byte(8, 0xff);
    invalid_byte(24, 0xff);
    invalid_byte(8, 0);
    invalid_byte(24, 0);
    invalid_byte(40, 130);
    invalid_byte(41, 1);
    const uint16_t invalid[] = {0, 40, 47, 49, 1279, 1280, 1288, UINT16_MAX};
    for (unsigned i = 0; i < sizeof(invalid) / sizeof(invalid[0]); ++i)
        lab_frag_timeout_record(header, 123, invalid[i]);
    assert(!history.count && !history.total && !history.next);
    lab_frag_timeout_print();

    for (unsigned i = 0; i < 10; ++i) record(i);
    assert(history.count == 8 && history.next == 2 && history.total == 10);
    lab_frag_timeout_print();
    history.total = UINT32_MAX - 1;
    record(10);
    record(11);
    assert(history.count == 8 && history.next == 4 && history.total == UINT32_MAX);
    lab_frag_timeout_print();
    return 0;
}
