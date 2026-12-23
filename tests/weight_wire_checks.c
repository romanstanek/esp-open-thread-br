#include <assert.h>
#include <stdio.h>
#include "weight_wire.h"

static unsigned id(unsigned index)
{
    const uint8_t *p = weight_wire_packet(index);
    return (p[44] << 8) | p[45];
}

int main(void)
{
    weight_wire_start();
    weight_wire_hold(0);
    assert(!weight_wire_ping(1, 0));
    assert(!weight_wire_ping(2, 1));
    // Only the second packet is younger than 3000 ms.
    assert(weight_wire_release(3000) == 1 && id(0) == 2);
    for (unsigned round = 0; round < 2; ++round) {
        uint32_t start = 4000 + round * 5000;
        weight_wire_hold(start);
        for (unsigned i = 1; i <= 4; ++i) assert(!weight_wire_ping(i, start + i));
        uint32_t last = start + (round ? 3001 : 5);
        assert(!weight_wire_ping(5, last));
        assert(weight_wire_release(last) == 4);
        // A full queue drops the newest packet unless the oldest expired.
        for (unsigned i = 0; i < 4; ++i) assert(id(i) == i + 1 + round);
    }
    puts("PASS  per-packet hold expiry, capacity and ordered slot reuse");
}
