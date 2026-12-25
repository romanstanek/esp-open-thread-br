#pragma once
// Only requests actually emitted by the lwIP Thread interface enter Nexus.
struct WeightIngress
{
    // Optional observation for one withdrawal run per Nexus process.
    // The peer may promote while a fragmented packet is still in flight.
    struct TxRecord
    {
        unsigned id;
        bool done;
    };
    static inline TxRecord records[301]{};
    static inline uint64_t originUs = 0;

    static void Transmitted(const otMessage *msg, otError error, void *context)
    {
        auto &record = *static_cast<TxRecord *>(context);
        VerifyOrQuit(record.id && !record.done);
        record.done = true;
        const auto &message = AsCoreType(msg);
        printf("withdraw_tx id=%u us=%llu error=%s dest=%u tag=%u\n", record.id,
               static_cast<unsigned long long>(Core::Get().GetNowMicro64() - originUs),
               otThreadErrorToString(error), unsigned(message.GetMeshDest()), unsigned(message.GetDatagramTag()));
    }

    bool holding = false, released = false;
    unsigned submitted = 0, sent = 0, firstId = 0, queued = 0, expired = 0, cancelled = 0, waited = 0;
    unsigned times[4]{};

    // Independent prediction for a single promotion. The 1 Hz stream
    // cannot overflow the four slots while their lifetime is 3000 ms.
    void Expire(unsigned now)
    {
        while (expired < queued && now - times[expired % 4] >= 3000) ++expired;
    }

    void Ping(Node &gateway, const Ip6::Address &dst, const Ip6::Address &src, unsigned id, unsigned now)
    {
        VerifyOrQuit(id == sent + 1);
        sent = id;
        if (holding)
        {
            Expire(now);
            VerifyOrQuit(queued - expired < 4);
            if (!queued) firstId = id;
            times[queued++ % 4] = now;
        }
        unsigned count = weight_wire_ping(id, now);
        VerifyOrQuit(count == (holding ? 0u : 1u));
        if (!holding) Submit(gateway, dst, src, 0, id);
    }

    void Submit(Node &gateway, const Ip6::Address &dst, const Ip6::Address &src, unsigned index, unsigned id)
    {
        VerifyOrQuit(id == submitted + expired + cancelled + 1);
        SendFrame(gateway, dst, src, index, id);
        ++submitted;
    }

    static void SendFrame(Node &gateway, const Ip6::Address &dst, const Ip6::Address &src, unsigned index, unsigned id)
    {
        const auto *frame = weight_wire_packet(index);
        VerifyOrQuit(!memcmp(frame + 8, &src, 16) && !memcmp(frame + 24, &dst, 16));
        VerifyOrQuit(frame[7] == 63 && frame[40] == 128 && (frame[44] * 256u + frame[45]) == id);
        auto *instance = &gateway.GetInstance();
        otMessageSettings settings{true, OT_MESSAGE_PRIORITY_NORMAL};
        auto *message = otIp6NewMessage(instance, &settings);
        VerifyOrQuit(message);
        const unsigned length = 40u + frame[4] * 256u + frame[5];
        VerifyOrQuit(length == weight_wire_length_for(id));
        if (weight_wire_length_for(1) != weight_wire_length_for(2))
            printf("withdraw_frame id=%u bytes=%u\n", id, length - 48);
        SuccessOrQuit(otMessageAppend(message, frame, length));
        if (originUs)
        {
            VerifyOrQuit(id < sizeof(records) / sizeof(records[0]) && !records[id].id);
            records[id].id = id;
            otMessageRegisterTxCallback(message, Transmitted, &records[id]);
        }
        SuccessOrQuit(otIp6Send(instance, message));
    }

    void Hold(unsigned now, unsigned window = LAB_ELECTION_MS)
    {
        VerifyOrQuit(!holding && !released && submitted == sent);
        weight_wire_hold(now, window);
        holding = true;
    }

    void Cancel(unsigned now)
    {
        VerifyOrQuit(holding && queued == sent - submitted);
        // At the absolute deadline the entire remaining batch is stale,
        // even a packet that also reaches its age limit on this tick.
        cancelled = queued - expired;
        VerifyOrQuit(weight_wire_release(now) == 0);
        holding = false;
        released = true;
    }

    void Release(Node &gateway, const Ip6::Address &dst, const Ip6::Address &src, unsigned now)
    {
        VerifyOrQuit(holding && queued == sent - submitted);
        Expire(now);
        unsigned live = queued - expired;
        waited = live ? now - times[expired % 4] : 0;
        VerifyOrQuit(weight_wire_release(now) == live);
        printf("weighted lwip release_ms=%u first_id=%u last_id=%u wait_ms=%u\n",
               now, live ? firstId + expired : 0, live ? sent : 0, waited);
        for (unsigned i = 0; i < live; ++i) Submit(gateway, dst, src, i, firstId + expired + i);
        holding = false;
        released = true;
    }

    void Check() const
    {
        VerifyOrQuit(released && !holding && submitted + expired == sent);
        weight_wire_check_expiry(queued, expired, waited);
    }
};
