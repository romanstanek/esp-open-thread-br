#pragma once
#include "nexus_fragment.hpp"

// The SDK probe arms only one fragment of the first full-sized echo.
// Retransmissions use the same MAC sequence until UpdateSendMessage.
struct FragmentFault
{
    unsigned tx, rx;
    const char *mode;
    unsigned attempts = 0, affected = 0, sequence = 0;

    static void Apply(const RadioPacketInfo &info, std::vector<uint8_t> &frame, PacketAction &action, void *context)
    {
        auto &f = *static_cast<FragmentFault *>(context);
        if (!fragmentTrace.armed || info.mIsAck || info.mTxNodeId != f.tx || info.mRxNodeId != f.rx) return;
        VerifyOrQuit(frame.size() >= 3 && (frame[0] & 0x27) == 0x21 && !(frame[1] & 1));
        if (!f.attempts) f.sequence = frame[2];
        VerifyOrQuit(frame[2] == f.sequence);
        ++f.attempts;
        if (!strcmp(f.mode, "clean") || fragmentTrace.discard || (!strcmp(f.mode, "once") && f.attempts > 1)) return;
        if (!strcmp(f.mode, "delay")) action.mDelayUs = 1200000;
        else action.mDrop = true;
        ++f.affected;
    }
};

static unsigned Partial(otInstance *ot)
{
    otBufferInfo info{};
    otMessageGetBufferInfo(ot, &info);
    return info.m6loReassemblyQueue.mNumMessages;
}
