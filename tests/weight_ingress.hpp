#pragma once
// Only requests actually emitted by the lwIP Thread interface enter Nexus.
struct WeightIngress
{
    bool holding = false;
    unsigned submitted = 0, sent = 0, firstAt = 0, queued = 0, waited = 0;

    void Ping(Node &gateway, const Ip6::Address &dst, const Ip6::Address &src, unsigned id, unsigned now)
    {
        VerifyOrQuit(id == sent + 1);
        sent = id;
        if (holding && sent == submitted + 1) firstAt = now;
        unsigned count = weight_wire_ping(id, now);
        VerifyOrQuit(count == (holding ? 0u : 1u));
        if (!holding) Submit(gateway, dst, src, 0, id);
    }

    void Submit(Node &gateway, const Ip6::Address &dst, const Ip6::Address &src, unsigned index, unsigned id)
    {
        const auto *frame = weight_wire_packet(index);
        VerifyOrQuit(id == submitted + 1);
        VerifyOrQuit(!memcmp(frame + 8, &src, 16) && !memcmp(frame + 24, &dst, 16));
        VerifyOrQuit(frame[7] == 63 && frame[40] == 128 && (frame[44] * 256u + frame[45]) == id);
        auto *instance = &gateway.GetInstance();
        otMessageSettings settings{true, OT_MESSAGE_PRIORITY_NORMAL};
        auto *message = otIp6NewMessage(instance, &settings);
        VerifyOrQuit(message);
        SuccessOrQuit(otMessageAppend(message, frame, 48));
        SuccessOrQuit(otIp6Send(instance, message));
        submitted = id;
    }

    void Hold(unsigned now)
    {
        VerifyOrQuit(!holding && submitted == sent);
        weight_wire_hold(now);
        holding = true;
    }

    void Release(Node &gateway, const Ip6::Address &dst, const Ip6::Address &src, unsigned now)
    {
        VerifyOrQuit(holding && sent > submitted && now >= firstAt);
        queued = sent - submitted;
        waited = now - firstAt;
        VerifyOrQuit(weight_wire_release(now) == queued);
        printf("weighted lwip release_ms=%u first_id=%u last_id=%u wait_ms=%u\n",
               now, submitted + 1, sent, waited);
        for (unsigned i = 0; i < queued; ++i) Submit(gateway, dst, src, i, submitted + 1);
        holding = false;
    }
};
