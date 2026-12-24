// Cut only the direct edge after A's request reaches B. X and Y stay
// in range of both endpoints. No wired traffic or gateway shutdown.
#include "thread/router_table.hpp"
#include "../main/router_events.h"

struct EchoEdge
{
    Node &a, &b;
    bool forward, reverse;
    unsigned calls = 0;
    uint16_t returnHop = 0;

    static void AtA(void *ctx, otMessage *, const otMessageInfo *, const otIcmp6Header *header)
    {
        auto &edge = *static_cast<EchoEdge *>(ctx);
        if (header->mType == OT_ICMP6_TYPE_ECHO_REQUEST)
            edge.returnHop = edge.a.Get<RouterTable>().GetNextHop(otThreadGetRloc16(&edge.b.GetInstance()));
    }

    static void Request(void *ctx, otMessage *, const otMessageInfo *, const otIcmp6Header *header)
    {
        auto &edge = *static_cast<EchoEdge *>(ctx);
        if (header->mType != OT_ICMP6_TYPE_ECHO_REQUEST || ++edge.calls != 2) return;
        if (edge.forward) edge.a.SetRadioRange(6);
        if (edge.reverse) edge.b.SetRadioRange(6);
    }
};

static int EdgeTrial(const char *mode, bool restore, unsigned spacingMs = 0)
{
    lab_echo_metrics left{}, right{};
    otIcmp6Handler handler{}, atA{};
    Core sim;
    sim.GetRadioModel().SetParams(RadioModel::Params::FromPreset(RadioModel::kIdeal));
    Node &b = sim.CreateNode(), &a = sim.CreateNode(), &x = sim.CreateNode(), &y = sim.CreateNode();
    sim.AdvanceTime(0);
    b.SetPosition(0, 0);
    a.SetPosition(10, 0);
    x.SetPosition(5, 2);
    y.SetPosition(5, -2);
    for (Node *n : {&b, &a, &x, &y}) {
        n->SetRadioRange(12);
#if OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE
        otTrelSetEnabled(&n->GetInstance(), false);
#endif
    }
    b.Form();
    sim.AdvanceTime(13000);
    for (Node *n : {&a, &x, &y}) n->Join(b);
    sim.AdvanceTime(200000);
    auto id = [](Node &n) { return otThreadGetRloc16(&n.GetInstance()); };
    const auto ra = id(a), rb = id(b), rx = id(x), ry = id(y);
    auto check = [&]() {
        VerifyOrQuit(id(a) == ra && id(b) == rb && id(x) == rx && id(y) == ry);
        for (Node *n : {&b, &a, &x, &y}) {
            auto role = otThreadGetDeviceRole(&n->GetInstance());
            VerifyOrQuit(role == OT_DEVICE_ROLE_ROUTER || role == OT_DEVICE_ROLE_LEADER);
            VerifyOrQuit(otThreadGetPartitionId(&n->GetInstance()) == otThreadGetPartitionId(&b.GetInstance()));
        }
    };
    check();
    auto hop = [&](Node &src, Node &dst) {
        auto via = src.Get<RouterTable>().GetNextHop(id(dst));
        return via == id(dst) ? 'D' : via == rx ? 'X' : via == ry ? 'Y' : '-';
    };
    auto linked = [&](Node &src, Node &dst) {
        otRouterInfo info{};
        SuccessOrQuit(otThreadGetRouterInfo(&src.GetInstance(), id(dst), &info));
        return unsigned(info.mLinkEstablished);
    };
    const bool both = !strcmp(mode, "both");
    EchoEdge edge{a, b, both || !strcmp(mode, "forward"), both || !strcmp(mode, "reverse")};
    VerifyOrQuit(edge.forward || edge.reverse || !strcmp(mode, "control"));
    handler.mContext = &edge;
    handler.mReceiveCallback = EchoEdge::Request;
    SuccessOrQuit(otIcmp6RegisterHandler(&b.GetInstance(), &handler));
    if (spacingMs) {
        atA.mContext = &edge;
        atA.mReceiveCallback = EchoEdge::AtA;
        SuccessOrQuit(otIcmp6RegisterHandler(&a.GetInstance(), &atA));
    }
    SuccessOrQuit(lab_echo_register(&a.GetInstance(), &left));
    SuccessOrQuit(lab_echo_register(&b.GetInstance(), &right));
    // No callback context argument. Each instance owns a separate ring.
    static lab_router_events eventsA, eventsB;
    eventsA = eventsB = {};
    otThreadRegisterNeighborTableCallback(&a.GetInstance(), [](otNeighborTableEvent event,
                                                               const otNeighborTableEntryInfo *entry) {
        lab_router_record(&eventsA, event, entry);
    });
    otThreadRegisterNeighborTableCallback(&b.GetInstance(), [](otNeighborTableEvent event,
                                                               const otNeighborTableEntryInfo *entry) {
        lab_router_record(&eventsB, event, entry);
    });
    auto expiry = [](Node &n) { return otLinkGetCounters(&n.GetInstance())->mTxDirectMaxRetryExpiry; };
    const uint32_t origin = otPlatAlarmMilliGetNow();
    for (unsigned round = 0; round < 15; ++round) {
        const unsigned spacing = round == 8 && spacingMs ? spacingMs : 1500;
        if (restore && round == 8) {
            a.SetRadioRange(12);
            b.SetRadioRange(12);
        }
        for (bool reverse : {false, true}) {
            Node &src = reverse ? b : a, &dst = reverse ? a : b;
            auto &from = reverse ? right : left, &to = reverse ? left : right;
            const auto req = to.requests, rep = from.replies;
            const auto sent = expiry(src), returned = expiry(dst);
            const auto *mac = otLinkGetCounters(&src.GetInstance());
            const auto unknown = mac->mRxErrUnknownNeighbor, sec = mac->mRxErrSec;
            const auto start = otPlatAlarmMilliGetNow();
            VerifyOrQuit(start - origin == round * 30000 + (reverse ? spacing : 0));
            const auto seq = src.Get<Ip6::Icmp>().GetEchoSequence();
            const char out = hop(src, dst), back = hop(dst, src);
            const auto srcLink = linked(src, dst), dstLink = linked(dst, src);
            edge.returnHop = OT_RADIO_INVALID_SHORT_ADDR;
            PingResult result{};
            auto config = PingConfig(dst, result);
            SuccessOrQuit(otPingSenderPing(&src.GetInstance(), &config));
            sim.AdvanceTime(reverse ? 1500 : spacing);
            check();
            VerifyOrQuit(result.completed == 1 && result.received == result.callbacks && result.received <= 1);
            VerifyOrQuit(to.requests - req <= 1 && from.replies - rep <= to.requests - req);
            VerifyOrQuit(from.replies - rep >= result.received);
            const auto i = req % LAB_ECHO_DEPTH, j = rep % LAB_ECHO_DEPTH;
            if (to.requests != req) VerifyOrQuit(to.history.req[i] == seq);
            if (from.replies != rep) VerifyOrQuit(from.history.reply[j] == seq);
            if (result.received) VerifyOrQuit(result.seq == seq && result.rtt == from.history.reply_ms[j] - start);
            if (round == 1 && !reverse) VerifyOrQuit(edge.calls == 2);
            mac = otLinkGetCounters(&src.GetInstance());
            printf("edge round=%u from=%c out=%c back=%c req=%d rep=%d credit=%u src_exp=%u dst_exp=%u "
                   "unknown=%u sec=%u src_link=%u dst_link=%u\n",
                   round, reverse ? 'B' : 'A', out, back,
                   to.requests == req ? -1 : int(to.history.req_ms[i] - start),
                   from.replies == rep ? -1 : int(from.history.reply_ms[j] - start),
                   result.received, expiry(src) - sent, expiry(dst) - returned,
                   mac->mRxErrUnknownNeighbor - unknown, mac->mRxErrSec - sec, srcLink, dstLink);
            if (spacingMs && round == 8 && reverse) {
                const auto via = edge.returnHop;
                printf("dispatch start=%u seq=%u at_request=%c", unsigned(start), unsigned(seq),
                       via == rb ? 'D' : via == rx ? 'X' : via == ry ? 'Y' : '-');
                for (unsigned i = 0; i < eventsB.count; ++i) {
                    VerifyOrQuit(i < LAB_ROUTER_DEPTH);
                    if ((eventsB.tag[i] & 0x3f) == (ra >> 10))
                        printf(" %s=%u", eventsB.tag[i] & 0x80 ? "add" : "remove", unsigned(eventsB.ms[i]));
                }
                puts("");
            } else if (restore && !strcmp(mode, "forward") && round == 8 && reverse && !result.received) {
                // B removed A before the probe and added A 43 ms after dispatch.
                VerifyOrQuit(!srcLink && dstLink && !eventsA.count && eventsB.count == 2);
                VerifyOrQuit(eventsB.tag[0] == (ra >> 10) && eventsB.tag[1] == (0x80 | (ra >> 10)));
                VerifyOrQuit(start - eventsB.ms[0] == 44784 && eventsB.ms[1] - start == 43);
            }
        }
        sim.AdvanceTime(28500 - spacing);
    }
    otThreadRegisterNeighborTableCallback(&a.GetInstance(), nullptr);
    otThreadRegisterNeighborTableCallback(&b.GetInstance(), nullptr);
    return 0;
}
