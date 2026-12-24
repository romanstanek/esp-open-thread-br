// Remove the preferred nonleader silently. Ingress switches immediately,
// independent of any Ethernet host's gateway detection time.
#include <openthread/dataset.h>

static int MeshCut(Core &sim, Trial &x, Trial &y, const char *mode, bool xFirst, bool quiet)
{
    Node &a = x.old, &b = x.live;
    auto *live = &b.GetInstance();
    const auto partition = otThreadGetPartitionId(live);
    const auto rb = otThreadGetRloc16(live);
    Trial::Path left[] = {{x, a, discovered_a}, {y, a, discovered_a}};
    Trial::Path right[] = {{x, b, discovered_b}, {y, b, discovered_b}};
    unsigned seq = 0;
    const auto ra = otThreadGetRloc16(&a.GetInstance());
    auto expired = [](Trial &t) { return otLinkGetCounters(&t.peer.GetInstance())->mTxDirectMaxRetryExpiry; };
    auto stable = [&]() {
        VerifyOrQuit(b.Get<Mle::Mle>().IsLeader() && otThreadGetRloc16(live) == rb);
        for (Node *node : {&b, &x.peer, &y.peer})
            VerifyOrQuit(otThreadGetPartitionId(&node->GetInstance()) == partition);
        VerifyOrQuit(x.peer.Get<Mle::Mle>().IsRouter() && y.peer.Get<Mle::Mle>().IsRouter());
    };
    // One outstanding sequence, constant length. Trial rejects late or
    // duplicate responses, including a previous peer's reply in a new slot.
    auto probe = [&](unsigned index, bool down, bool viaA) {
        Trial &t = left[index].trial;
        t.bytes = 1280;
        t.seq = ++seq;
        VerifyOrQuit(seq <= 255);
        if (!down) otIp6SetReceiveCallback(&a.GetInstance(), Trial::Reply, &left[index]);
        otIp6SetReceiveCallback(live, Trial::Reply, &right[index]);
        const unsigned before = expired(t);
        VerifyOrQuit(t.Send(viaA ? left[index] : right[index]));
        sim.AdvanceTime(500);
        stable();
        VerifyOrQuit(down || t.reached);
        if (down)
        {
            VerifyOrQuit(!t.delivered || t.returned == rb);
            VerifyOrQuit(!t.reached || t.selected == ra || t.selected == rb);
            printf("cut_probe %u %u %u %u %u\n", seq, index, t.reached ? unsigned(t.selected == rb) : 2u,
                   expired(t) - before,
                   t.delivered ? t.replyAt - t.sentAt : 0);
        }
        else
        {
            t.CheckPreference(otThreadGetRloc16(&a.GetInstance()), OT_ROUTE_PREFERENCE_MED);
            t.CheckPreference(rb, OT_ROUTE_PREFERENCE_LOW);
            VerifyOrQuit(t.delivered && t.returned == t.selected && t.selected == otThreadGetRloc16(&a.GetInstance()));
        }
    };
    auto baseline = [&]() {
        for (bool viaA : {true, false})
            for (unsigned i : {0u, 1u}) probe(i ^ !xFirst, false, viaA);
    };
    baseline();
    otOperationalDatasetTlvs saved{}, restored{};
    SuccessOrQuit(otDatasetGetActiveTlvs(&a.GetInstance(), &saved));
    discovered_a.routes(nullptr, nullptr);
    a.SetPowered(false);
    if (!strcmp(mode, "promote")) otBorderRoutingSetRoutePreference(live, OT_ROUTE_PREFERENCE_HIGH);
    if (!strcmp(mode, "medium")) otBorderRoutingSetRoutePreference(live, OT_ROUTE_PREFERENCE_MED);
    if (quiet) sim.AdvanceTime(5000);
    for (unsigned i = 0; i < 120; ++i) probe((i % 2) ^ !xFirst, true, false);

    // No request or reply can match the completed slot during reboot.
    x.seq = y.seq = 256;
    const unsigned power = Now();
    a.SetPowered(true);
    auto *ot = &a.GetInstance();
    SuccessOrQuit(otDatasetGetActiveTlvs(ot, &restored));
    VerifyOrQuit(saved.mLength && saved.mLength == restored.mLength &&
                 !memcmp(saved.mTlvs, restored.mTlvs, saved.mLength));
    SuccessOrQuit(otIp6SetEnabled(ot, true));
    SuccessOrQuit(otThreadSetEnabled(ot, true));
    unsigned ready = 0;
    while (!ready || Now() - ready < 3000)
    {
        VerifyOrQuit(Now() - power < 210000);
        sim.AdvanceTime(100);
        stable();
        otRouterInfo neighbor{};
        if (a.Get<Mle::Mle>().IsRouter() && otThreadGetPartitionId(ot) == partition &&
            otThreadGetRouterInfo(ot, rb, &neighbor) == OT_ERROR_NONE && neighbor.mLinkEstablished &&
            neighbor.mLinkQualityIn && neighbor.mLinkQualityOut)
        {
            if (!ready) ready = Now();
        }
        else ready = 0;
    }
    SuccessOrQuit(otBorderRoutingInit(ot, 1, true));
    SuccessOrQuit(otBorderRoutingSetOmrConfig(ot, OT_BORDER_ROUTING_OMR_CONFIG_CUSTOM, &x.omr,
                                             OT_ROUTE_PREFERENCE_LOW));
    SuccessOrQuit(otBorderRoutingSetEnabled(ot, true));
    sim.AdvanceTime(60000);
    Ip6::Prefix link, favored;
    otRoutePreference preference;
    VerifyOrQuit(otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_RUNNING);
    SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(ot, &favored, &preference));
    VerifyOrQuit(favored == x.omr);
    SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(ot, &link));
    auto *host = x.lan.mInfraIf.FindAddress(link);
    VerifyOrQuit(host && *host == x.host);
    discovered_a.routes(x.host.mFields.m8, x.dst.mFields.m8);
    otBorderRoutingSetRoutePreference(live, OT_ROUTE_PREFERENCE_LOW);
    sim.AdvanceTime(30000);
    baseline();
    printf("cut_restored %u %u\n", seq, ready - power);
    return 0;
}
