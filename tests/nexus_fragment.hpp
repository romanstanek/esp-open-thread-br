// Shared by the disposable sender/receiver instrumentation and radio hook.
#pragma once
#include <openthread/message.h>

struct FragmentTrace
{
    otInstance *sender = nullptr, *receiver = nullptr;
    unsigned tag = 0, offset = 0, expired = 0, fragments = 0;
    bool first = false, armed = false, selected = false, reply = false;
    unsigned expiredAt = 0, expiredOffset = 0;
    bool discard = false;
    unsigned discarded = 0;

    bool Skip(otInstance *instance, unsigned datagram, unsigned position)
    {
        if (!discard || !selected || instance != receiver || datagram != tag || position != offset) return false;
        ++discarded;
        return true;
    }
    int txError = -1;

    bool Matches(const otMessage *message) const
    {
        uint8_t header[48];
        return otMessageGetLength(message) == 1280 &&
               otMessageRead(message, 0, header, sizeof(header)) == sizeof(header) &&
               header[6] == 58 && header[40] == (reply ? 129 : 128) &&
               header[44] == 0 && header[45] == 123 && header[46] == 0 && header[47] == 1;
    }

    void Prepare(otInstance *instance, const otMessage *message, unsigned position, unsigned datagram)
    {
        if (instance != sender || selected || !Matches(message)) return;
        ++fragments;
        if (first != (position == 0)) return;
        tag = datagram;
        offset = position;
        selected = armed = true;
    }

    void Done(otInstance *instance, int error)
    {
        if (instance != sender || !armed) return;
        txError = error;
        armed = false;
    }

    void Timeout(otInstance *instance, const otMessage *message, unsigned datagram, unsigned position, unsigned now)
    {
        if (!selected || instance != receiver || datagram != tag || !Matches(message)) return;
        ++expired;
        expiredOffset = position;
        expiredAt = now;
    }
};

inline FragmentTrace fragmentTrace;
