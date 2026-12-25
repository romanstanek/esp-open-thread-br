// Four attached Thread nodes. Use Trial's two independent lwIP gateways
// and a simulated LAN host with an explicitly chosen first hop.
#include <openthread/ping_sender.h>
#include <openthread/link.h>
#include "../main/echo_metrics.h"

struct MeshPing
{
    unsigned callbacks = 0, completed = 0, received = 0, rtt = 0;
    otIp6Address target{};

    void Start(Node &from, Node &to) { Start(from, *otThreadGetMeshLocalEid(&to.GetInstance())); }

    void Start(Node &from, const otIp6Address &address)
    {
        otPingSenderConfig config{};
        target = config.mDestination = address;
        config.mSize = 32;
        config.mCount = 1;
        config.mHopLimit = 64;
        config.mTimeout = 1000;
        config.mCallbackContext = this;
        config.mReplyCallback = [](const otPingSenderReply *reply, void *context) {
            auto &ping = *static_cast<MeshPing *>(context);
            VerifyOrQuit(reply->mSize == 32 && otIp6IsAddressEqual(&reply->mSenderAddress, &ping.target));
            ++ping.callbacks;
            ping.rtt = reply->mRoundTripTime;
        };
        config.mStatisticsCallback = [](const otPingSenderStatistics *stats, void *context) {
            auto &ping = *static_cast<MeshPing *>(context);
            VerifyOrQuit(stats->mSentCount == 1);
            ++ping.completed;
            ping.received = stats->mReceivedCount;
        };
        SuccessOrQuit(otPingSenderPing(&from.GetInstance(), &config));
    }

    void Check() const { VerifyOrQuit(completed == 1 && received == 1 && callbacks == 1 && rtt <= 1000); }
};

#include "mesh_cut.hpp"
#ifdef OPENBR_WIRED_ECHO
#include "wired_echo.hpp"
#endif

static int MeshLoad(const char *path, const char *mode, const char *order)
{
    const bool staggered = !strncmp(path, "stagger-", 8);
    const bool gated = !strncmp(path, "gated-", 6);
    if (staggered) path += 8;
    if (gated) path += 6;
    const bool latePhase = !strncmp(path, "late-", 5);
    const bool singlePeer = !strncmp(path, "single-", 7);
    const bool oneHz = latePhase || singlePeer || !strncmp(path, "early-host-", 11);
    if (oneHz)
    {
        path += latePhase ? 5 : singlePeer ? 7 : 6;
        VerifyOrQuit(!strncmp(path, "host-", 5));
    }
    unsigned gapSeq = 0;
    bool keepGap = false;
    if (!strncmp(path, "host-gap10-", 11) || !strncmp(path, "host-gap11-", 11))
    {
        VerifyOrQuit(oneHz && !singlePeer && !staggered && !gated);
        gapSeq = path[9] == '0' ? 10 : 11;
        keepGap = !strcmp(path + 11, "keep");
        VerifyOrQuit(keepGap || !strcmp(path + 11, "reset"));
        path = "host-three";
    }
    const bool pastSix = !strcmp(path, "host-six-plus");
    if (pastSix) path = "host-six";
    const bool quiet = !strcmp(path, "cut-quiet");
    const bool restore = !strcmp(path, "eager") || !strcmp(path, "verified") || !strcmp(path, "receipts");
    const char *fault = restore ? mode : nullptr;
    if (restore) mode = "combined";
    auto schedule = PeerSchedule::For(path);
    if (gated)
    {
        VerifyOrQuit(oneHz && schedule.active);
        schedule.gated = true;
    }
    if (staggered)
    {
        VerifyOrQuit(oneHz && schedule.active);
        schedule.phase = 250;
    }
    const bool mirror = schedule.active && !strcmp(mode, "detect-y");
    if (mirror) mode = "detect";
    const bool healthy = !strcmp(mode, "healthy-loss") || !strcmp(mode, "healthy-clear") ||
                         !strcmp(mode, "healthy-outage") || !strcmp(mode, "healthy-stop");
    if (healthy) VerifyOrQuit(gapSeq == 11 && !latePhase);
    if (schedule.active) VerifyOrQuit(!strcmp(mode, "detect") || healthy);
    const bool checked = restore || schedule.active || !strcmp(path, "checked");
    const bool witness = checked || !strcmp(path, "witness");
    const bool monitor = witness || !strcmp(path, "monitor");
    const bool cut = monitor || quiet || !strcmp(path, "cut");
    const bool aFirst = !strcmp(order, cut ? "x-first" : "a-first");
    VerifyOrQuit(aFirst || !strcmp(order, cut ? "y-first" : "b-first"));
    const bool handoff = !strcmp(path, "handoff");
    const bool split = !strcmp(path, "split");
    const char *loadMode = mode;
    const bool reversePayloads = !cut && !strncmp(mode, "reverse-", 8);
    if (reversePayloads) mode += 8;
    const bool idle = !strcmp(mode, "idle"), overlap = !strcmp(mode, "overlap");
    const bool after = !strcmp(mode, "after");
    VerifyOrQuit(!reversePayloads || !idle);
    if (witness) VerifyOrQuit(healthy || !strcmp(mode, "detect") || !strcmp(mode, "burst") || !strcmp(mode, "partial") ||
                              !strcmp(mode, "silent") || !strcmp(mode, "forward") || !strcmp(mode, "combined") ||
                              !strcmp(mode, "ingress"));
    else if (monitor) VerifyOrQuit(!strcmp(mode, "observe") || !strcmp(mode, "detect") || !strcmp(mode, "healthy") ||
                              !strcmp(mode, "isolated") || !strcmp(mode, "burst"));
    else if (cut) VerifyOrQuit(!strcmp(mode, "passive") || !strcmp(mode, "medium") || !strcmp(mode, "promote"));
    else VerifyOrQuit((handoff || split || !strcmp(path, "same")) && (idle || overlap || after || !strcmp(mode, "serial")));
    VerifyOrQuit(!OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE);
    lab_echo_metrics aCounts{}, bCounts{};
    Core sim;
    auto params = RadioModel::Params::FromPreset(RadioModel::kMutualInterference);
    params.mShadowFadingSigmaDb = params.mTimeFadingSigmaMaxDb = 0;
    sim.GetRadioModel().SetParams(params);
    VerifyOrQuit(sim.GetRadioModel().IsTimedMode());
    Node &b = sim.CreateNode(), &a = sim.CreateNode(), &x = sim.CreateNode(), &y = sim.CreateNode();
    Node &lan = sim.CreateNode();
    Node &src = aFirst ? a : b, &dst = aFirst ? b : a;
    sim.AdvanceTime(0);
    b.SetPosition(0, 0);
    a.SetPosition(20, 0);
    x.SetPosition(0, 20);
    y.SetPosition(20, 20);
    b.Form();
    sim.AdvanceTime(13000);
    for (Node *node : {&a, &x, &y}) node->Join(b);
    sim.AdvanceTime(200000);
    Trial first(a, b, x, lan), second(a, b, y, lan);
    SuccessOrQuit(first.omr.FromString("fd11:1234::/64"));
    const bool fromHost = !strncmp(path, "host-", 5);
    CutIngress ingress{first, !strcmp(path, "host-sticky") ? 18000000u : pastSix ? 6000001u :
                              !strcmp(path, "host-six") ? 6000000u : !strcmp(path, "host-three") ? 3000000u :
                              !strcmp(path, "host-one") ? 1000000u : 0u,
                       !strcmp(path, "host-delay") ? 100000u : 0u, 0, oneHz, latePhase, singlePeer, gapSeq, keepGap};
    if (healthy) ingress.fallbackUs = 0; // Both gateways stay online; choose B throughout.
    if (fromHost) sim.SetInfraIfImpairmentHook(CutIngress::Observe, &ingress);
    for (Node *node : {&a, &b})
    {
        auto *ot = &node->GetInstance();
        SuccessOrQuit(otBorderRoutingInit(ot, 1, true));
        SuccessOrQuit(otBorderRoutingSetOmrConfig(ot, OT_BORDER_ROUTING_OMR_CONFIG_CUSTOM, &first.omr,
                                                 OT_ROUTE_PREFERENCE_LOW));
        SuccessOrQuit(otBorderRoutingSetEnabled(ot, true));
        sim.AdvanceTime(60000);
    }
    otBorderRoutingSetRoutePreference(&(cut ? b : a).GetInstance(), OT_ROUTE_PREFERENCE_LOW);
    sim.AdvanceTime(30000);
    const uint16_t ra = otThreadGetRloc16(&a.GetInstance()), rb = otThreadGetRloc16(&b.GetInstance());
    uint16_t egress = cut ? ra : rb;
    Ip6::Prefix link;
    SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(&b.GetInstance(), &link));
    auto *host = lan.mInfraIf.FindAddress(link);
    VerifyOrQuit(host);
    for (Trial *t : {&first, &second})
    {
        t->host = *host;
        unsigned count = 0;
        for (auto *ip = otIp6GetUnicastAddresses(&t->peer.GetInstance()); ip; ip = ip->mNext)
        {
            if (!AsCoreType(&ip->mAddress).MatchesPrefix(first.omr) || !ip->mPreferred || !ip->mValid) continue;
            t->dst = AsCoreType(&ip->mAddress);
            ++count;
        }
        VerifyOrQuit(count == 1 && t->Hop() == egress);
    }
    VerifyOrQuit(first.dst != second.dst);
    PeerChecks checks{b, {&x, &y}};
    Ip6::Icmp::Handler replies(PeerChecks::Reply, &checks);
    if (checked) SuccessOrQuit(b.Get<Ip6::Icmp>().RegisterHandler(replies));
    auto handler = checked ? PeerChecks::Request : Trial::Request;
    Ip6::Icmp::Handler hx(handler, &first), hy(handler, &second);
    SuccessOrQuit(x.Get<Ip6::Icmp>().RegisterHandler(hx));
    SuccessOrQuit(y.Get<Ip6::Icmp>().RegisterHandler(hy));
    SuccessOrQuit(lab_echo_register(&a.GetInstance(), &aCounts));
    SuccessOrQuit(lab_echo_register(&b.GetInstance(), &bCounts));
    for (auto *api : {&discovered_a, &discovered_b})
    {
        api->init(first.host.mFields.m8, first.dst.mFields.m8, Now());
        api->off();
    }
    if (cut) return MeshCut(sim, first, second, mode, aFirst, quiet, monitor, witness, checked ? &checks : nullptr,
                            fault, path, schedule, mirror, fromHost ? &ingress : nullptr);
    auto counter = [&](uint32_t otMacCounters::*field) {
        unsigned total = 0;
        for (Node *node : {&a, &b, &x, &y}) total += otLinkGetCounters(&node->GetInstance())->*field;
        return total;
    };
    const unsigned retries = counter(&otMacCounters::mTxRetry);
    const unsigned cca = counter(&otMacCounters::mTxErrCca);
    const unsigned expired = counter(&otMacCounters::mTxDirectMaxRetryExpiry);
    Trial::Path left[] = {{first, a, discovered_a}, {second, a, discovered_a}};
    Trial::Path right[] = {{first, b, discovered_b}, {second, b, discovered_b}};
#ifdef OPENBR_WIRED_ECHO
    return WiredEcho(sim, right[0], second.dst);
#endif
    unsigned wired = 0;
    auto send = [&](unsigned peer, bool viaA, unsigned seq, unsigned bytes) {
        auto &t = left[peer].trial;
        t.seq = seq;
        t.bytes = bytes;
        otIp6SetReceiveCallback(&a.GetInstance(), Trial::Reply, &left[peer]);
        otIp6SetReceiveCallback(&b.GetInstance(), Trial::Reply, &right[peer]);
        VerifyOrQuit(t.Send(viaA ? left[peer] : right[peer]));
    };
    auto check = [&](Trial &t) {
        VerifyOrQuit(t.reached && t.delivered && t.returned == egress && t.selected == egress);
        ++wired;
        otIp6SetReceiveCallback(&a.GetInstance(), nullptr, nullptr);
        otIp6SetReceiveCallback(&b.GetInstance(), nullptr, nullptr);
    };
    for (unsigned round = 0; round < 10; ++round)
    {
        unsigned start = Now();
        // First move wired requests, keeping the old return preference
        // for a complete round. Reverse the handoff four rounds later.
        const bool change = handoff && (round == 3 || round == 7);
        const bool viaA = split || (handoff && round >= 3 && round < 7);
        VerifyOrQuit(first.Hop() == egress && second.Hop() == egress);
        MeshPing forward, reverse;
        // Fixed +4000/+5500 ms except in the additional "after" control,
        // which launches the first probe as soon as the last reply exits.
        if (overlap) sim.AdvanceTime(1000);
        // Swap only the payloads, preserving peer order and handoff timing.
        const unsigned largePeer = (round + reversePayloads) % 2;
        for (unsigned i = 0; i < 4; ++i)
        {
            Trial &t = i < 2 ? first : second;
            if (!idle) send(i / 2, viaA, round * 4 + i, i / 2 == largePeer ? 1280 : 56);
            if (overlap && i == 3) forward.Start(src, dst);
            if (after && i == 3)
            {
                while (!t.delivered && Now() - t.sentAt < 1000) sim.AdvanceTime(1);
                VerifyOrQuit(t.delivered && Now() - t.replyAt <= 1);
                forward.Start(src, dst);
                sim.AdvanceTime(1000 - (Now() - t.sentAt));
            }
            else sim.AdvanceTime(1000);
            if (!idle) check(t);
        }
        if (!overlap && !after) forward.Start(src, dst);
        sim.AdvanceTime(overlap ? 500 : 1500);
        forward.Check();
        reverse.Start(dst, src);
        sim.AdvanceTime(1500);
        reverse.Check();
        VerifyOrQuit(Now() == start + 7000);
        printf("load_round %u %u %u final=%u\n", round, forward.rtt, reverse.rtt,
               idle ? 0u : static_cast<unsigned>(second.bytes - 48));
        if (change)
        {
            auto &promote = (viaA ? a : b).GetInstance();
            auto &demote = (viaA ? b : a).GetInstance();
            otBorderRoutingSetRoutePreference(&promote, OT_ROUTE_PREFERENCE_MED);
            egress = viaA ? ra : rb;
            unsigned settled = 0, different = 0, both = 0;
            const unsigned leading = viaA ? 0 : 1;
            unsigned rtt[2]{};
            for (unsigned ms = 100; ms <= 23000; ms += 100)
            {
                sim.AdvanceTime(100);
                const auto one = first.Hop(), two = second.Hop();
                VerifyOrQuit((one == ra || one == rb) && (two == ra || two == rb));
                if (ms <= 10000)
                {
                    different += one != two;
                    both += one == egress && two == egress;
                }
                if (one != egress || two != egress) settled = 0;
                else if (!settled) settled = ms;
                // Probe both peers at full size, reversing their order
                // on restoration. Preserve 100 ms route observations.
                if (!idle && (ms == 11100 || ms == 12100))
                {
                    unsigned index = ms == 11100 ? 0 : 1;
                    auto &t = left[leading ^ index].trial;
                    check(t);
                    rtt[index] = t.replyAt - t.sentAt;
                }
                if (!idle && (ms == 10100 || ms == 11100))
                {
                    unsigned index = ms == 10100 ? 0 : 1;
                    VerifyOrQuit(one == egress && two == egress);
                    send(leading ^ index, viaA, 100 + round * 2 + index, 1280);
                }
                if (ms == 10000)
                {
                    for (Trial *t : {&first, &second})
                    {
                        t->CheckPreference(ra, OT_ROUTE_PREFERENCE_MED);
                        t->CheckPreference(rb, OT_ROUTE_PREFERENCE_MED);
                    }
                    otBorderRoutingSetRoutePreference(&demote, OT_ROUTE_PREFERENCE_LOW);
                }
            }
            VerifyOrQuit(settled);
            for (Trial *t : {&first, &second})
            {
                t->CheckPreference(egress, OT_ROUTE_PREFERENCE_MED);
                t->CheckPreference(viaA ? rb : ra, OT_ROUTE_PREFERENCE_LOW);
            }
            printf("load_shift %u %u %u %u %u %u\n", round, settled, different, both, rtt[0], rtt[1]);
        }
        else sim.AdvanceTime(23000);
        VerifyOrQuit(Now() == start + 30000);
        VerifyOrQuit(b.Get<Mle::Mle>().IsLeader() && a.Get<Mle::Mle>().IsRouter() &&
                     x.Get<Mle::Mle>().IsRouter() && y.Get<Mle::Mle>().IsRouter());
    }
    VerifyOrQuit(aCounts.requests == 10 && aCounts.replies == 10 && bCounts.requests == 10 && bCounts.replies == 10);
    printf("load_result %s %s %s wired=%u retries=%u cca=%u expired=%u\n", path, loadMode, order, wired,
           counter(&otMacCounters::mTxRetry) - retries, counter(&otMacCounters::mTxErrCca) - cca,
           counter(&otMacCounters::mTxDirectMaxRetryExpiry) - expired);
    return 0;
}
