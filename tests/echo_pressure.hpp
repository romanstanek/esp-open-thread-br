// Hold queue service for twelve slots with zero, one or ten notifications.
static void QueuePressure(Core &sim, Node &a, Node &b, const lab_echo_metrics &left,
                          const lab_echo_metrics &right, const uint8_t *packet,
                          const unsigned &callbacks, unsigned notifications)
{
    auto *ot = &b.GetInstance();
    echo_queue_start(ot);
    uint16_t first = 0;
    PingResult result{};
    for (unsigned i = 0; i < 12; ++i) {
        result = {};
        auto config = PingConfig(b, result);
        config.mSource = a.Get<Mle::Mle>().GetMeshLocalEid();
        SuccessOrQuit(otPingSenderPing(&a.GetInstance(), &config));
        sim.AdvanceTime(250);
        if (!i) first = handling.seq;
        VerifyOrQuit(right.requests == i+1 && callbacks == i+1 && handling.count == i+1 &&
                     handling.instance == ot && handling.outcome == 's' &&
                     handling.seq == uint16_t(first+i) && right.history.req[i] == handling.seq &&
                     (packet[46] << 8 | packet[47]) == handling.seq);
        uint8_t reply[80];
        VerifyOrQuit(host_echo_lwip(packet, reply, false) == 80);
        // After saturation no more notification faults are injected.
        bool fail = i < 10 - notifications;
        int status = echo_queue_push(reply, fail);
        VerifyOrQuit(status == (i >= 10 ? 1 : fail ? 2 : 0));
        const unsigned queued = i >= 10 ? 10 : i+1;
        VerifyOrQuit(echo_queue_depth() == queued &&
                     echo_queue_wakes() == (fail ? 0 : queued - (10 - notifications)));
        sim.AdvanceTime(1050);
        VerifyOrQuit(result.completed == 1 && !result.callbacks && !result.received && !left.replies);
    }
    echo_queue_drain();
    if (!notifications) {
        // Two further sends could not wake the full queue. Inject a signal
        // solely to verify ownership, cleanup and subsequent operation.
        sim.AdvanceTime(1000);
        VerifyOrQuit(echo_queue_depth() == 10 && !echo_queue_wakes() && !left.replies);
        echo_queue_force_wake();
        echo_queue_drain();
    }
    VerifyOrQuit(!echo_queue_depth() && !echo_queue_wakes());
    sim.AdvanceTime(1000);
    VerifyOrQuit(left.replies == 10 && !result.callbacks && !result.received);
    unsigned mask = 0;
    for (unsigned i = 0; i < left.replies; ++i) {
        uint16_t offset = uint16_t(left.history.reply[i] - first);
        VerifyOrQuit(offset < 10);
        mask |= 1u << offset;
    }
    VerifyOrQuit(mask == 0x3ff);
    printf("queue_pressure notifications=%u retained=10 rejected=2 delivered=10 credited=0 forced=%u\n",
           notifications, unsigned(!notifications));
}
