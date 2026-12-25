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

static int FragmentLoss(Core &sim, Trial::Path &path)
{
    auto &t = path.trial;
    const char *mode = getenv("FRAGMENT_MODE");
    const char *direction = getenv("FRAGMENT_REPLY");
    VerifyOrQuit(mode && direction && (!strcmp(direction, "0") || !strcmp(direction, "1")));
    const bool reply = !strcmp(direction, "1");
    Node &tx = reply ? t.peer : path.node, &rx = reply ? path.node : t.peer;
    auto *source = &tx.GetInstance(), *target = &rx.GetInstance();
    FragmentFault fault{tx.GetId(), rx.GetId(), mode};
    otIp6SetReceiveCallback(&path.node.GetInstance(), Trial::Reply, &path);
    // Resolve the destination before testing radio loss.
    t.seq = 0;
    t.bytes = 56;
    VerifyOrQuit(t.Send(path));
    sim.AdvanceTime(1000);
    VerifyOrQuit(t.delivered && t.returned == otThreadGetRloc16(&path.node.GetInstance()));
    std::vector<Trial> history;
    t.history = &history;
    t.bytes = 1280;
    t.seq = 1;
    fragmentTrace.discard = !strcmp(mode, "discard");
    fragmentTrace.reply = reply;
    fragmentTrace.sender = source;
    fragmentTrace.receiver = target;
    fragmentTrace.first = !strcmp(mode, "first");
    auto errors = [](otInstance *ot) { return otThreadGetIp6Counters(ot)->mRxFailure; };
    auto exhausted = [&]() { return otLinkGetCounters(source)->mTxDirectMaxRetryExpiry; };
    auto txErrors = [](otInstance *ot) { return otThreadGetIp6Counters(ot)->mTxFailure; };
    const auto txBefore = txErrors(source), reverseBefore = txErrors(target);
    const auto security = otLinkGetCounters(target)->mRxErrSec;
    const auto prev = errors(target), other = errors(source), retries = exhausted();
    VerifyOrQuit(!Partial(target));
    sim.SetRadioImpairmentHook(FragmentFault::Apply, &fault);
    VerifyOrQuit(t.Send(path));
    sim.AdvanceTime(1000);
    sim.SetRadioImpairmentHook(nullptr);
    VerifyOrQuit(fragmentTrace.selected && !fragmentTrace.armed &&
                 fragmentTrace.fragments == (fragmentTrace.first ? 1u : 2u));
    const unsigned pending = Partial(target);
    history.push_back(t);
    t.seq = 2;
    VerifyOrQuit(t.Send(path));
    VerifyOrQuit(t.sentUs - history.front().sentUs == 1000000);
    sim.AdvanceTime(1000);
    VerifyOrQuit(t.delivered && t.reached && t.selected == t.returned &&
                 t.returned == otThreadGetRloc16(&path.node.GetInstance()));
    const unsigned after = Partial(target);
    sim.AdvanceTime(2000);
    const unsigned expiry = fragmentTrace.expired ? fragmentTrace.expiredAt - history.front().sentAt : 0;
    if (fragmentTrace.expired) VerifyOrQuit(fragmentTrace.expiredOffset == fragmentTrace.offset);
    auto &first = history.front();
    VerifyOrQuit(!first.delivered || (first.replyUs > first.sentUs && first.replyUs - first.sentUs <= 1000000 &&
                                      first.returned == otThreadGetRloc16(&path.node.GetInstance())));
    printf("fragment mode=%s reply=%d tag=%u offset=%u attempts=%u affected=%u tx=%d exhausted=%u "
           "peer=%d delivered=%d pending=%u next=%d next_us=%llu after=%u expired=%u expiry=%u "
           "final=%u errors=%u other=%u tx_errors=%u reverse_errors=%u security=%u discarded=%u\n",
           mode, reply, fragmentTrace.tag, fragmentTrace.offset,
           fault.attempts, fault.affected, fragmentTrace.txError, exhausted() - retries, first.reached,
           first.delivered, pending, t.delivered, static_cast<unsigned long long>(t.replyUs - t.sentUs),
           after, fragmentTrace.expired, expiry, Partial(target), errors(target) - prev, errors(source) - other,
           txErrors(source) - txBefore, txErrors(target) - reverseBefore, otLinkGetCounters(target)->mRxErrSec - security,
           fragmentTrace.discarded);
    return 0;
}
