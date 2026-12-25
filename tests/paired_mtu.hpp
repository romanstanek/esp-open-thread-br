// Two independent three-ping streams with matched stop, rollback and equal
// cases. Keep phase boundaries fixed even when the two trains run serially.
static int PairedMtu(const char *order, const char *offset, const char *mode)
{
    const bool stop = !strcmp(mode, "stop");
    const bool equal = !strcmp(mode, "equal");
    VerifyOrQuit(stop || equal || !strcmp(mode, "rollback"));
    const bool xFirst = !strcmp(order, "x-first");
    VerifyOrQuit(xFirst || !strcmp(order, "y-first"));
    char *end = nullptr;
    long delay = std::strtol(offset, &end, 10);
    VerifyOrQuit(end != offset && !*end && ((delay >= 0 && delay <= 500) || delay == 3000));
    const unsigned skew = static_cast<unsigned>(delay);

    Core sim;
    auto params = RadioModel::Params::FromPreset(RadioModel::kMutualInterference);
    params.mShadowFadingSigmaDb = params.mTimeFadingSigmaMaxDb = 0;
    sim.GetRadioModel().SetParams(params);
    VerifyOrQuit(sim.GetRadioModel().IsTimedMode() && !OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE);
    Node &b = sim.CreateNode(), &a = sim.CreateNode(), &x = sim.CreateNode(), &y = sim.CreateNode();
    Node &lan = sim.CreateNode();
    sim.AdvanceTime(0);
    b.SetPosition(0, 0);
    a.SetPosition(20, 0);
    x.SetPosition(0, 20);
    y.SetPosition(20, 20);
    b.Form();
    sim.AdvanceTime(13000);
    for (auto *node : {&a, &x, &y}) node->Join(b);
    sim.AdvanceTime(200000);

    Trial first(a, b, xFirst ? x : y, lan), second(a, b, xFirst ? y : x, lan);
    SuccessOrQuit(first.omr.FromString("fd11:1234::/64"));
    sim.SetInfraIfImpairmentHook(Trial::Observe, &first);
    auto *old = &a.GetInstance(), *live = &b.GetInstance();
    for (auto *ot : {old, live})
    {
        SuccessOrQuit(otBorderRoutingInit(ot, 1, true));
        SuccessOrQuit(otBorderRoutingSetOmrConfig(ot, OT_BORDER_ROUTING_OMR_CONFIG_CUSTOM, &first.omr,
                                                 OT_ROUTE_PREFERENCE_LOW));
        SuccessOrQuit(otBorderRoutingSetEnabled(ot, true));
        sim.AdvanceTime(60000);
    }
    const uint16_t prior = otThreadGetRloc16(old), next = otThreadGetRloc16(live);
    Ip6::Prefix link;
    SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(live, &link));
    auto *host = lan.mInfraIf.FindAddress(link);
    VerifyOrQuit(host);
    // Route both gateways' replies by globally unique sequence number.
    std::vector<Trial> probes;
    probes.reserve(36);
    for (auto *t : {&first, &second})
    {
        t->host = *host;
        t->bytes = 1280;
        t->history = &probes;
        unsigned count = 0;
        for (auto *ip = otIp6GetUnicastAddresses(&t->peer.GetInstance()); ip; ip = ip->mNext)
        {
            if (!AsCoreType(&ip->mAddress).MatchesPrefix(first.omr) || !ip->mPreferred || !ip->mValid) continue;
            t->dst = AsCoreType(&ip->mAddress);
            ++count;
        }
        VerifyOrQuit(count == 1 && t->Hop() == prior);
    }
    VerifyOrQuit(first.dst != second.dst);
    Trial::Path departing{first, a, discovered_a}, survivor{first, b, discovered_b};
    for (auto *path : {&departing, &survivor})
    {
        path->api.init(first.host.mFields.m8, first.dst.mFields.m8, Now());
        path->api.off();
        otIp6SetReceiveCallback(&path->node.GetInstance(), Trial::Reply, path);
    }
    Ip6::Icmp::Handler h1(Trial::Request, &first), h2(Trial::Request, &second);
    SuccessOrQuit(first.peer.Get<Ip6::Icmp>().RegisterHandler(h1));
    SuccessOrQuit(second.peer.Get<Ip6::Icmp>().RegisterHandler(h2));

    auto phase = [&](const char *name, Trial::Path &ingress, uint16_t egress) {
        uint64_t start = sim.GetNowMicro64();
        Trial *pair[3][2];
        uint16_t expected[3][2];
        auto send = [&](unsigned seq, unsigned index) {
            auto &t = probes.emplace_back(index ? second : first);
            pair[seq][index] = &t;
            t.seq = probes.size();
            auto hop = expected[seq][index] = t.Hop();
            VerifyOrQuit((egress == 0xffff ? hop == prior || hop == next : hop == egress));
            VerifyOrQuit(t.Send(ingress));
            VerifyOrQuit(t.sentUs == start + (seq * 1000 + index * skew) * 1000);
        };
        for (unsigned i = 0; i < 6; ++i)
        {
            if (skew == 3000) send(i % 3, i / 3);
            else if (i < 3)
            {
                send(i, 0);
                if (skew) sim.AdvanceTime(skew);
                send(i, 1);
            }
            sim.AdvanceTime(i < 3 && skew != 3000 ? 1000 - skew : 1000);
        }
        for (unsigned seq = 0; seq < 3; ++seq)
        {
            auto &u = *pair[seq][0], &v = *pair[seq][1];
            for (unsigned i = 0; i < 2; ++i)
            {
                auto *t = pair[seq][i];
                VerifyOrQuit(t->reached && t->delivered && t->selected == expected[seq][i] &&
                             t->returned == t->selected && t->sentUs < t->peerUs && t->peerUs < t->replyUs &&
                             t->replyUs - t->sentUs < 1000000);
            }
            auto last = Min(u.replyUs, v.replyUs);
            printf("mtu phase=%s seq=%u first_us=%u second_us=%u overlap_us=%u returns=%c%c\n", name, seq,
                   unsigned(u.replyUs - u.sentUs), unsigned(v.replyUs - v.sentUs),
                   last > v.sentUs ? unsigned(last - v.sentUs) : 0u,
                   u.returned == prior ? 'A' : 'B', v.returned == prior ? 'A' : 'B');
        }
        VerifyOrQuit(b.Get<Mle::Mle>().IsLeader() && a.Get<Mle::Mle>().IsRouter() &&
                     x.Get<Mle::Mle>().IsRouter() && y.Get<Mle::Mle>().IsRouter());
    };
    auto equalRoutes = [&]() {
        for (auto *t : {&first, &second})
        {
            t->CheckPreference(prior, OT_ROUTE_PREFERENCE_MED);
            t->CheckPreference(next, OT_ROUTE_PREFERENCE_MED);
        }
    };
    equalRoutes();
    phase("baseline", departing, prior);
    phase("split", survivor, prior);
    if (equal)
    {
        sim.AdvanceTime(10000);
        equalRoutes();
        phase("equal", survivor, prior);
    }
    else
    {
        first.lowRio = 0;
        otBorderRoutingSetRoutePreference(old, OT_ROUTE_PREFERENCE_LOW);
        otBorderRoutingSetRouteInfoOptionPreference(old, OT_ROUTE_PREFERENCE_LOW);
        sim.AdvanceTime(10000);
        VerifyOrQuit(first.lowRio);
        for (auto *t : {&first, &second})
        {
            t->CheckPreference(prior, OT_ROUTE_PREFERENCE_LOW);
            t->CheckPreference(next, OT_ROUTE_PREFERENCE_MED);
        }
        phase("steered", survivor, next);
    }
    if (stop)
    {
        first.stopped = Now();
        first.stoppedUs = sim.GetNowMicro64();
        departing.api.stop(Now());
        SuccessOrQuit(otBorderRoutingSetEnabled(old, false));
        SuccessOrQuit(otPlatInfraIfStateChanged(old, 1, false));
    }
    sim.AdvanceTime(100);
    if (stop) VerifyOrQuit(first.withdrawal >= first.stopped);
    phase(stop ? "stopped" : "held", survivor, equal ? prior : next);

    // Restore the original preferences. Confirm a fresh positive RIO and
    // both peers' return selection before testing the former ingress again.
    first.stopped = first.mediumRio = 0;
    if (!equal)
    {
        otBorderRoutingClearRoutePreference(old);
        otBorderRoutingClearRouteInfoOptionPreference(old);
    }
    if (stop)
    {
        SuccessOrQuit(otPlatInfraIfStateChanged(old, 1, true));
        SuccessOrQuit(otBorderRoutingSetEnabled(old, true));
    }
    sim.AdvanceTime(60000);
    if (!equal) VerifyOrQuit(first.mediumRio > first.withdrawal);
    equalRoutes();
    if (stop) departing.api.resume(first.host.mFields.m8, first.dst.mFields.m8, Now());
    phase("restored", departing, 0xffff);

    // Equal preferences need not move either return path back to A.
    otBorderRoutingSetRoutePreference(live, OT_ROUTE_PREFERENCE_LOW);
    sim.AdvanceTime(10000);
    for (auto *t : {&first, &second})
    {
        t->CheckPreference(prior, OT_ROUTE_PREFERENCE_MED);
        t->CheckPreference(next, OT_ROUTE_PREFERENCE_LOW);
    }
    phase("reverse", departing, prior);
    otBorderRoutingClearRoutePreference(live);
    sim.AdvanceTime(10000);
    equalRoutes();
    SuccessOrQuit(first.peer.Get<Ip6::Icmp>().UnregisterHandler(h1));
    SuccessOrQuit(second.peer.Get<Ip6::Icmp>().UnregisterHandler(h2));
    puts("PASS  paired MTU probes through staged handoff");
    return 0;
}
