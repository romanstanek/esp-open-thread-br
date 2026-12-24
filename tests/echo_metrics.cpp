// Exercise the firmware observer with the actual pinned ICMP dispatcher.
#include <openthread/ping_sender.h>
#include <openthread/platform/alarm-milli.h>
#include <openthread/trel.h>
#include "platform/nexus_core.hpp"
#include "platform/nexus_node.hpp"
#include "../main/echo_metrics.h"

using namespace ot;
using namespace ot::Nexus;

enum class Fault { None, Request, Reply, LateRequest, LateReply, Boundary };

struct LinkFault
{
    uint32_t tx, rx;
    bool delay;
    unsigned hits;

    static void Apply(const RadioPacketInfo &info, std::vector<uint8_t> &frame, PacketAction &action, void *context)
    {
        auto &link = *static_cast<LinkFault *>(context);
        // ACK-requested data frames only. Apply the same rule to retries.
        if (info.mIsAck || info.mTxNodeId != link.tx || info.mRxNodeId != link.rx ||
            frame.empty() || (frame[0] & 0x27) != 0x21) return;
        ++link.hits;
        if (link.delay) action.mDelayUs = 1200000;
        else action.mDrop = true;
    }
};

static void Probe(Core &sim, Node &from, Node &to, const lab_echo_metrics &source,
                  const lab_echo_metrics &dest, Fault fault, char sender)
{
    const auto requests = dest.requests, replies = source.replies;
    const uint32_t start = otPlatAlarmMilliGetNow();
    const bool outbound = fault == Fault::Request || fault == Fault::LateRequest;
    LinkFault link{outbound ? from.GetId() : to.GetId(), outbound ? to.GetId() : from.GetId(),
                   fault == Fault::LateRequest || fault == Fault::LateReply || fault == Fault::Boundary, 0};
    struct Result { unsigned callbacks, received, completed, seq, rtt; } result{};
    otPingSenderConfig config{};
    config.mDestination = to.Get<Mle::Mle>().GetMeshLocalEid();
    config.mSize = 32;
    config.mHopLimit = 64;
    config.mCount = 1;
    config.mTimeout = 1000;
    config.mCallbackContext = &result;
    config.mReplyCallback = [](const otPingSenderReply *reply, void *context) {
        VerifyOrQuit(reply->mSize == 32 && reply->mRoundTripTime < 1000);
        static_cast<Result *>(context)->seq = reply->mSequenceNumber;
        static_cast<Result *>(context)->rtt = reply->mRoundTripTime;
        ++static_cast<Result *>(context)->callbacks;
    };
    config.mStatisticsCallback = [](const otPingSenderStatistics *stats, void *context) {
        auto &out = *static_cast<Result *>(context);
        VerifyOrQuit(!out.completed && stats->mSentCount == 1);
        out.received = stats->mReceivedCount;
        ++out.completed;
    };
    if (fault != Fault::None) sim.SetRadioImpairmentHook(LinkFault::Apply, &link);
    SuccessOrQuit(otPingSenderPing(&from.GetInstance(), &config));
    sim.AdvanceTime(950);
    if (fault != Fault::None) VerifyOrQuit(!result.completed && !result.callbacks);
    sim.AdvanceTime(100);
    sim.SetRadioImpairmentHook(nullptr);
    const unsigned success = fault == Fault::None;
    VerifyOrQuit(success || link.hits);
    VerifyOrQuit(result.completed == 1 && result.received == success && result.callbacks == success);
    VerifyOrQuit(dest.requests - requests == unsigned(!outbound) && source.replies - replies == success);
    if (fault == Fault::Boundary) {
        // Sample immediately after timeout, then deliberately start a new
        // command before the queued reply arrives. Suppress its own reply.
        auto &receiver = to.GetInstance();
        const auto mode = otIcmp6GetEchoMode(&receiver);
        otIcmp6SetEchoMode(&receiver, OT_ICMP6_ECHO_HANDLER_DISABLED);
        Result next{};
        config.mCallbackContext = &next;
        SuccessOrQuit(otPingSenderPing(&from.GetInstance(), &config));
        sim.AdvanceTime(450);
        VerifyOrQuit(dest.requests - requests == 2 && source.replies - replies == 1);
        // The late reply belongs to the old request even though the
        // second request has already arrived at the destination.
        const uint16_t old = dest.history.req[requests % LAB_ECHO_DEPTH];
        VerifyOrQuit(source.history.reply[replies % LAB_ECHO_DEPTH] == old &&
                     dest.history.req[(requests + 1) % LAB_ECHO_DEPTH] == static_cast<uint16_t>(old + 1));
        VerifyOrQuit(!next.completed && !next.callbacks);
        sim.AdvanceTime(600);
        VerifyOrQuit(next.completed == 1 && !next.received && !next.callbacks);
        otIcmp6SetEchoMode(&receiver, mode);
    } else {
        sim.AdvanceTime(450);
        VerifyOrQuit(dest.requests - requests == unsigned(fault != Fault::Request));
    }
    VerifyOrQuit(source.replies - replies == unsigned(success || link.delay));
    const auto req = requests % LAB_ECHO_DEPTH, rep = replies % LAB_ECHO_DEPTH;
    const auto next = (requests + 1) % LAB_ECHO_DEPTH;
    const auto reqMs = dest.history.req_ms[req], replyMs = source.history.reply_ms[rep];
    const bool gotReq = dest.requests != requests, gotReply = source.replies != replies;
    const bool boundary = fault == Fault::Boundary;
    // Nexus shares a single millisecond clock across nodes. Compute elapsed
    // times unsigned so a wrap between request and reply remains valid.
    if (gotReq)
    {
        const uint32_t elapsed = reqMs - start;
        VerifyOrQuit(fault == Fault::LateRequest ? elapsed >= 1200 && elapsed <= 1500 : elapsed < 1000);
    }
    if (success || link.delay)
    {
        const uint16_t seq = source.history.reply[replies % LAB_ECHO_DEPTH];
        VerifyOrQuit(seq == dest.history.req[requests % LAB_ECHO_DEPTH]);
        VerifyOrQuit(replyMs - start >= reqMs - start && replyMs - start <= 1500);
        if (success) VerifyOrQuit(seq == result.seq && replyMs - start == result.rtt);
        if (fault == Fault::LateReply || boundary) VerifyOrQuit(replyMs - reqMs >= 1200);
    }
    if (boundary)
    {
        const uint32_t elapsed = dest.history.req_ms[next] - start;
        VerifyOrQuit(elapsed >= 1050 && elapsed < replyMs - start);
    }
    VerifyOrQuit(result.completed == 1 && result.received == success && result.callbacks == success);
    static const char *const names[] = {"ok", "request", "reply", "late_request", "late_reply", "boundary"};
    printf("echo case=%s from=%c start_ms=%u req_seq=%d req_ms=%lld reply_seq=%d reply_ms=%lld "
           "next_seq=%d next_ms=%lld\n",
           names[static_cast<unsigned>(fault)], sender, unsigned(start),
           gotReq ? dest.history.req[req] : -1, gotReq ? reqMs : -1LL,
           gotReply ? source.history.reply[rep] : -1, gotReply ? replyMs : -1LL,
           boundary ? dest.history.req[next] : -1, boundary ? dest.history.req_ms[next] : -1LL);
}

int main(int argc, char **argv)
{
    bool loss = argc == 2 && !strcmp(argv[1], "--loss");
    VerifyOrQuit(argc == 1 || loss);
    lab_echo_metrics left{}, right{};
    Core sim;
    Node &a = sim.CreateNode(), &b = sim.CreateNode();
    sim.AdvanceTime(0);
    SuccessOrQuit(lab_echo_register(&a.GetInstance(), &left));
    SuccessOrQuit(lab_echo_register(&b.GetInstance(), &right));
#if OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE
    if (loss) {
        otTrelSetEnabled(&a.GetInstance(), false);
        otTrelSetEnabled(&b.GetInstance(), false);
    }
#endif
    a.Form();
    sim.AdvanceTime(15000);
    b.Join(a, Node::kAsFtd);
    sim.AdvanceTime(30000);
    VerifyOrQuit(b.Get<Mle::Mle>().IsAttached());
    if (loss) {
        // One five-minute health interval per fault and direction. Keep
        // the reverse probe healthy and check recovery in the same interval.
        for (Fault fault : {Fault::Request, Fault::Reply, Fault::LateRequest, Fault::LateReply}) {
            for (bool reverse : {false, true}) {
                const auto aReq = left.requests, aRep = left.replies;
                const auto bReq = right.requests, bRep = right.replies;
                for (unsigned i = 0; i < 10; ++i) {
                    Probe(sim, a, b, left, right, !reverse && i == 1 ? fault : Fault::None, 'A');
                    Probe(sim, b, a, right, left, reverse && i == 2 ? fault : Fault::None, 'B');
                    sim.AdvanceTime(27000);
                }
                unsigned requests = fault == Fault::Request ? 9 : 10;
                unsigned replies = (fault == Fault::LateRequest || fault == Fault::LateReply) ? 10 : 9;
                VerifyOrQuit(left.requests - aReq == (reverse ? requests : 10) &&
                             right.replies - bRep == (reverse ? replies : 10) &&
                             right.requests - bReq == (reverse ? 10 : requests) &&
                             left.replies - aRep == (reverse ? 10 : replies));
            }
        }
        Probe(sim, a, b, left, right, Fault::Boundary, 'A');
        Probe(sim, a, b, left, right, Fault::None, 'A');
        Probe(sim, b, a, right, left, Fault::Boundary, 'B');
        Probe(sim, b, a, right, left, Fault::None, 'B');
        puts("PASS  both mesh directions distinguish dropped requests, dropped replies and late replies");
        return 0;
    }
    for (unsigned i = 0; i < 10; i++) {
        a.SendEchoRequest(b.Get<Mle::Mle>().GetMeshLocalEid(), 100 + i, 32, 64);
        sim.AdvanceTime(1000);
        b.SendEchoRequest(a.Get<Mle::Mle>().GetMeshLocalEid(), 200 + i, 32, 64);
        sim.AdvanceTime(1000);
    }
    for (unsigned size : {8, 31, 33, 1232}) {
        a.SendEchoRequest(b.Get<Mle::Mle>().GetMeshLocalEid(), 300 + size, size, 64);
        sim.AdvanceTime(2000);
    }
    VerifyOrQuit(left.requests == 10 && left.replies == 10 && right.requests == 10 && right.replies == 10);
    otIcmp6SetEchoMode(&b.GetInstance(), OT_ICMP6_ECHO_HANDLER_DISABLED);
    a.SendEchoRequest(b.Get<Mle::Mle>().GetMeshLocalEid(), 400, 32, 64);
    sim.AdvanceTime(2000);
    VerifyOrQuit(right.requests == 11 && left.replies == 10);
    puts("PASS  local 32-byte echo counters separate receipt from a missing reply");
    return 0;
}
