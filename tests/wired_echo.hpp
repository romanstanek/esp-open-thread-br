// Keep the two border routers independent of the peer's lwIP responder.
#include "esp_echo_queue.h"
#include "fragment_fault.hpp"
#include "../main/echo_queue.h"

extern "C" void wired_peer_start(const uint8_t *, const uint8_t *);
extern "C" void wired_peer_finish(unsigned, unsigned);
extern "C" int wired_peer_echo(const uint8_t *, bool, bool, int (*)(const uint8_t *, bool, unsigned));
extern "C" int64_t esp_timer_get_time(void) { return Core::Get().GetNowMicro64(); }

struct WiredHost
{
    uint8_t packet[1280];
    unsigned mask = 0;

    static void Receive(otMessage *msg, void *context)
    {
        auto &h = *static_cast<WiredHost *>(context);
        if (otMessageGetLength(msg) == sizeof(h.packet))
        {
            VerifyOrQuit(otMessageRead(msg, 0, h.packet, sizeof(h.packet)) == sizeof(h.packet));
            VerifyOrQuit(otMessageGetOrigin(msg) == OT_MESSAGE_ORIGIN_THREAD_NETIF &&
                         h.packet[6] == 58 && h.packet[40] == 128 && h.packet[46] == 0 &&
                         (h.packet[47] == 1 || h.packet[47] == 2));
            VerifyOrQuit(!(h.mask & h.packet[47]));
            h.mask |= h.packet[47];
        }
        otMessageFree(msg);
    }
};

static int WiredEcho(Core &sim, Trial::Path &path, const Ip6::Address &other)
{
    auto &t = path.trial;
    auto *peer = &t.peer.GetInstance(), *gateway = &path.node.GetInstance();
    const char *mode = getenv("WIRED_ECHO");
    VerifyOrQuit(mode);
    const bool reject = !strcmp(mode, "reject"), stall = !strcmp(mode, "stall");
    const bool defer = !strcmp(mode, "defer"), held = stall || defer;
    const bool delay = !strcmp(mode, "delay");
    const bool discard = !strcmp(mode, "discard"), partial = delay || discard;
    VerifyOrQuit(reject || held || partial || !strcmp(mode, "clean"));
    otIp6SetReceiveCallback(gateway, Trial::Reply, &path);
    t.seq = 0;
    t.bytes = 56;
    VerifyOrQuit(t.Send(path));
    sim.AdvanceTime(1000);
    VerifyOrQuit(t.delivered && t.returned == otThreadGetRloc16(gateway));

    lab_admit_trace admit{};
    lab_return_trace back{};
    admit.start = back.start = true;
    memcpy(admit.host, &t.host, 16);
    memcpy(admit.peer[0], &t.dst, 16);
    memcpy(admit.peer[1], &other, 16);
    memcpy(back.host, &t.host, 16);
    memcpy(back.peer, &t.dst, 16);
    path.api.admit_control(&admit, Now());
    path.api.return_control(&back);
    VerifyOrQuit(admit.ok && back.ok);

    WiredHost host{};
    otIp6SetReceiveCallback(peer, WiredHost::Receive, &host);
    otIp6SetReceiveFilterEnabled(peer, true);
    otIcmp6SetEchoMode(peer, OT_ICMP6_ECHO_HANDLER_RLOC_ALOC_ONLY);
    echo_queue_start(peer);
    wired_peer_start(t.host.mFields.m8, t.dst.mFields.m8);
    const auto before = *otThreadGetIp6Counters(peer), router = *otThreadGetIp6Counters(gateway);
    VerifyOrQuit(!Partial(peer));
    const unsigned security = otLinkGetCounters(peer)->mRxErrSec;
    FragmentFault fault{path.node.GetId(), t.peer.GetId(), delay ? "delay" : "clean"};
    fragmentTrace.sender = gateway;
    fragmentTrace.receiver = peer;
    fragmentTrace.discard = discard;
    sim.SetRadioImpairmentHook(FragmentFault::Apply, &fault);
    std::vector<Trial> history;
    t.history = &history;
    t.bytes = sizeof(host.packet);
    for (unsigned seq : {1u, 2u})
    {
        t.seq = seq;
        VerifyOrQuit(t.Send(path));
        if (partial && seq == 1)
        {
            sim.AdvanceTime(1000);
            VerifyOrQuit(Partial(peer) == 1 && !host.mask && !t.reached && !t.delivered);
            VerifyOrQuit(!echo_queue_depth() && !echo_queue_wakes());
            history.push_back(t);
            continue;
        }
        // Service the host outside the OT callback at the first millisecond tick.
        unsigned elapsed = 0;
        while (!(host.mask & seq) && elapsed < 500)
        {
            sim.AdvanceTime(1);
            ++elapsed;
        }
        VerifyOrQuit((host.mask & seq) && t.reached && !t.delivered && t.selected == otThreadGetRloc16(gateway));
        bool refuse = reject && seq == 1, missed = stall && seq == 1;
        int size = wired_peer_echo(host.packet, refuse, missed, echo_queue_push_sized);
        VerifyOrQuit(size == (refuse || missed ? 0 : 1280));
        VerifyOrQuit(echo_queue_depth() == (refuse ? 0u : held && seq == 2 ? 2u : 1u));
        VerifyOrQuit(echo_queue_wakes() == unsigned(!refuse && !missed) + unsigned(defer && seq == 2));
        if (held)
            printf("wired_queue seq=%u output=%d depth=%u wakes=%u at_us=%llu\n", seq, size,
                   echo_queue_depth(), echo_queue_wakes(),
                   static_cast<unsigned long long>(sim.GetNowMicro64() - t.sentUs));
        // A successful first wake stays pending in the deferred-service arm.
        // The second wake triggers the same drain as in the failed-wake arm.
        if (!(defer && seq == 1)) echo_queue_drain();
        VerifyOrQuit(echo_queue_depth() == unsigned(held && seq == 1) &&
                     echo_queue_wakes() == unsigned(defer && seq == 1));
        sim.AdvanceTime(1000 - elapsed);
        VerifyOrQuit(t.delivered == (!refuse && !(held && seq == 1)));
        if (seq == 1) history.push_back(t);
    }
    sim.SetRadioImpairmentHook(nullptr);
    VerifyOrQuit(fragmentTrace.selected && !fragmentTrace.armed && fragmentTrace.tag &&
                 fragmentTrace.offset == 112 && fragmentTrace.fragments == 2 && fragmentTrace.txError == 0 &&
                 fault.attempts == 1 && fault.affected == unsigned(delay) && fragmentTrace.discarded == unsigned(discard));
    VerifyOrQuit(Partial(peer) == unsigned(partial) && otThreadGetIp6Counters(peer)->mRxFailure == before.mRxFailure);
    sim.AdvanceTime(2000);
    VerifyOrQuit(!Partial(peer) && otLinkGetCounters(peer)->mRxErrSec - security == unsigned(delay));
    const auto &first = history.front();
    VerifyOrQuit(fragmentTrace.expired == unsigned(partial));
    if (partial) VerifyOrQuit(fragmentTrace.expiredOffset == fragmentTrace.offset &&
                              fragmentTrace.expiredAt - first.sentAt > 2000 &&
                              fragmentTrace.expiredAt - first.sentAt <= 4000);
    VerifyOrQuit(host.mask == (partial ? 2u : 3u) && t.sentUs - first.sentUs == 1000000);
    VerifyOrQuit(first.delivered == !(reject || partial) && (!first.delivered || first.returned == first.selected));
    VerifyOrQuit(t.delivered && t.returned == t.selected && t.replyUs > t.sentUs && t.replyUs - t.sentUs <= 1000000);
    if (first.delivered) VerifyOrQuit(first.replyUs > first.sentUs && first.replyUs < t.replyUs &&
                              (first.replyUs > t.sentUs) == held);
    auto check = [](otInstance *node, const otIpCounters &prior, unsigned errors) {
        auto &after = *otThreadGetIp6Counters(node);
        VerifyOrQuit(after.mRxFailure - prior.mRxFailure == errors && after.mTxFailure == prior.mTxFailure);
    };
    check(peer, before, partial);
    check(gateway, router, 0);
    wired_peer_finish(partial ? 4 : 6, reject || stall ? 2 : 0);
    admit = {};
    back = {};
    path.api.admit_control(&admit, Now());
    path.api.return_control(&back);
    // Unlike the host callback mask, firmware trace bits use the on-wire
    // sequence number directly. The short warmup used sequence zero.
    const unsigned replies = first.delivered ? 6 : 4;
    VerifyOrQuit(admit.ok && !admit.conflict && admit.elapsed_us == 4000000 &&
                 admit.identifier[0] == 123 && admit.payload[0] == 1232 &&
                 admit.admitted[0] == 6 && !admit.admitted[1]);
    VerifyOrQuit(back.ok && !back.conflict && back.elapsed_us == 4000000 &&
                 back.identifier == 123 && back.payload == 1232 && back.seen == replies &&
                 back.admitted == replies && back.accepted == replies && !back.failed);
    printf("wired_echo mode=%s peer_mask=%u rx_errors=%u first_us=%llu second_us=%llu\n", mode, host.mask,
           unsigned(otThreadGetIp6Counters(peer)->mRxFailure - before.mRxFailure),
           static_cast<unsigned long long>(first.delivered ? first.replyUs - first.sentUs : 0),
           static_cast<unsigned long long>(t.replyUs - t.sentUs));
    lab_echo_queue_print();
    return 0;
}
