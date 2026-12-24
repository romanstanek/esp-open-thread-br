#include <assert.h>
#include <stdio.h>
#include "weight_wire.h"
#include "../main/forward.h"

static unsigned id(unsigned index)
{
    const uint8_t *p = weight_wire_packet(index);
    return (p[44] << 8) | p[45];
}

int main(void)
{
    enum { WINDOW_MS = 5000 };
    weight_wire_start();
    weight_wire_hold(0, WINDOW_MS);
    assert(!weight_wire_release(0));
    assert(!lab_hold_stats().enqueued && !lab_hold_stats().max_wait_ms);
    weight_wire_hold(0, WINDOW_MS);
    assert(!weight_wire_ping(1, 0));
    assert(!weight_wire_ping(2, 1));
    // Only the second packet is younger than 3000 ms.
    assert(weight_wire_release(3000) == 1 && id(0) == 2);
    struct lab_hold_stats stats = lab_hold_stats();
    assert(stats.enqueued == 2 && stats.reinjected == 1 && stats.expired == 1 && stats.max_wait_ms == 2999);
    for (unsigned round = 0; round < 2; ++round) {
        uint32_t start = 4000 + round * 5000;
        weight_wire_hold(start, WINDOW_MS);
        for (unsigned i = 1; i <= 4; ++i) assert(!weight_wire_ping(i, start + i));
        uint32_t last = start + (round ? 3001 : 5);
        assert(!weight_wire_ping(5, last));
        assert(weight_wire_release(last) == 4);
        // A full queue drops the newest packet unless the oldest expired.
        for (unsigned i = 0; i < 4; ++i) assert(id(i) == i + 1 + round);
    }
    weight_wire_hold(13000, WINDOW_MS);
    assert(!weight_wire_ping(6, 13000));
    assert(!weight_wire_release(16000));
    assert(weight_wire_ping(7, 16000) == 1 && id(0) == 7);
    stats = lab_hold_stats();
    assert(stats.enqueued == 12 && stats.reinjected == 9 && stats.expired == 3);
    assert(stats.full == 1 && !stats.no_memory && !stats.cancelled && stats.max_wait_ms == 2999);
    puts("PASS  per-packet hold expiry, capacity and ordered slot reuse");

    // These requests are still younger than 3 s at release. Only the
    // original promotion deadline can prevent their reinjection.
    for (unsigned i = 0; i < 3; ++i) {
        uint32_t start = 17000 + i * 6000;
        weight_wire_hold(start, WINDOW_MS);
        assert(!weight_wire_ping(8, start + 4000));
        assert(!weight_wire_ping(9, start + 4500));
        uint32_t release = start + WINDOW_MS - 1 + i;
        assert(weight_wire_release(release) == (i ? 0 : 2));
        if (!i) assert(id(0) == 8 && id(1) == 9);
        assert(!weight_wire_release(release));
        assert(weight_wire_ping(10, release) == 1 && id(0) == 10);
        stats = lab_hold_stats();
        assert(stats.cancelled == 2 * i && stats.reinjected == 11 && stats.expired == 3);
    }
    puts("PASS  weighted ingress cancels young requests at the promotion deadline");

    // Two packets from one burst age out together. The next arrival must
    // reclaim both slots, preserving the younger pair in FIFO order.
    const struct lab_hold_stats before = lab_hold_stats();
    weight_wire_hold(35000, WINDOW_MS);
    for (unsigned i = 0; i < 4; ++i) assert(!weight_wire_ping(11 + i, 35000 + i / 2));
    assert(!weight_wire_ping(15, 37999)); // all four still live
    assert(lab_hold_stats().full == before.full + 1 && lab_hold_stats().expired == before.expired);
    assert(!weight_wire_ping(16, 38000));
    assert(lab_hold_stats().expired == before.expired + 2);
    assert(!weight_wire_ping(17, 38000));
    assert(!weight_wire_ping(18, 38000)); // full again
    assert(weight_wire_release(38000) == 4);
    assert(id(0) == 13 && id(1) == 14 && id(2) == 16 && id(3) == 17);
    stats = lab_hold_stats();
    assert(stats.enqueued == before.enqueued + 6 && stats.reinjected == before.reinjected + 4);
    assert(stats.full == before.full + 2 && stats.expired == before.expired + 2);
    assert(stats.cancelled == before.cancelled && !stats.no_memory);
    puts("PASS  simultaneous hold expiry frees both slots without dropping younger requests");
}
