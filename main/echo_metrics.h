#pragma once

#include <openthread/icmp6.h>
#include <openthread/platform/alarm-milli.h>
#include "echo_history.h"

// Owned by the OT instance. Registration, callback and reads all run under
// its lock. Count local receive callbacks only, without copying any payload.
struct lab_echo_metrics {
    otIcmp6Handler handler;
    uint32_t requests, replies;
    struct lab_echo_history history;
};

static inline void lab_echo_received(void *context, otMessage *msg, const otMessageInfo *info,
                                     const otIcmp6Header *header)
{
    struct lab_echo_metrics *counts = (struct lab_echo_metrics *)context;
    if (header->mCode || info->mSockAddr.mFields.m8[0] == 0xff ||
        (header->mType != OT_ICMP6_TYPE_ECHO_REQUEST && header->mType != OT_ICMP6_TYPE_ECHO_REPLY))
        return;
    // The pinned OT dispatcher has advanced the offset past the ICMP header.
    if (otMessageGetLength(msg) - otMessageGetOffset(msg) != 32) return;
    const uint16_t seq = ((uint16_t)header->mData.m8[2] << 8) | header->mData.m8[3];
    const uint32_t now = otPlatAlarmMilliGetNow();
    if (header->mType == OT_ICMP6_TYPE_ECHO_REQUEST) {
        unsigned slot = counts->requests++ % LAB_ECHO_DEPTH;
        counts->history.req[slot] = seq;
        counts->history.req_ms[slot] = now;
    } else {
        unsigned slot = counts->replies++ % LAB_ECHO_DEPTH;
        counts->history.reply[slot] = seq;
        counts->history.reply_ms[slot] = now;
    }
}

// Call once with zero-initialized storage that outlives the OT instance.
static inline otError lab_echo_register(otInstance *instance, struct lab_echo_metrics *counts)
{
    counts->handler.mReceiveCallback = lab_echo_received;
    counts->handler.mContext = counts;
    return otIcmp6RegisterHandler(instance, &counts->handler);
}
