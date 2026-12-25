// Follow A's first positive RIO with a fixed LAN stream. Both radios stay
// attached while B stops Ethernet forwarding.
struct RioRetire
{
    Trial::Path &a;
    unsigned injected = 0;
    unsigned received[41]{};

    static void Observe(const InfraIfPacketInfo &info, std::vector<uint8_t> &bytes, PacketAction &action, void *ctx)
    {
        auto &r = *static_cast<RioRetire *>(ctx);
        auto &t = r.a.trial;
        if (bytes.size() < 48 || bytes[6] != 58) return;
        if (bytes[40] == 134 && (info.mSrcNodeId == t.old.GetId() || info.mSrcNodeId == t.live.GetId()))
            t.Tap(info.mSrcNodeId, 0, bytes.data(), bytes.size());
        if (info.mSrcNodeId != t.lan.GetId() || bytes[40] != 128) return;
        action.mDrop = true;
        VerifyOrQuit(bytes.size() == t.bytes && bytes[47] == t.seq && ++r.injected == t.seq);
        VerifyOrQuit(t.Inject(r.a, bytes.data()));
    }

    static void Receive(void *ctx, const Ip6::Address &source, uint16_t id, uint16_t seq)
    {
        auto &r = *static_cast<RioRetire *>(ctx);
        auto &t = r.a.trial;
        VerifyOrQuit(id == 123 && source == t.dst && seq && seq <= t.seq &&
                     t.ForSequence(seq).delivered && !r.received[seq]);
        r.received[seq] = Now();
    }

    static bool Sole(Trial &t, uint16_t owner)
    {
        auto *peer = &t.peer.GetInstance();
        otNetworkDataIterator it = OT_NETWORK_DATA_ITERATOR_INIT;
        otBorderRouterConfig prefix;
        otExternalRouteConfig route;
        otError err;
        unsigned omrs = 0, routes = 0;
        while ((err = otNetDataGetNextOnMeshPrefix(peer, &it, &prefix)) == OT_ERROR_NONE)
        {
            if (!(AsCoreType(&prefix.mPrefix) == t.omr)) continue;
            if (prefix.mRloc16 != owner || !prefix.mSlaac || !prefix.mOnMesh || !prefix.mPreferred) return false;
            ++omrs;
        }
        VerifyOrQuit(err == OT_ERROR_NOT_FOUND);
        it = OT_NETWORK_DATA_ITERATOR_INIT;
        while ((err = otNetDataGetNextRoute(peer, &it, &route)) == OT_ERROR_NONE)
        {
            if (!t.host.MatchesPrefix(AsCoreType(&route.mPrefix))) continue;
            if (route.mRloc16 != owner || route.mPreference != OT_ROUTE_PREFERENCE_MED) return false;
            ++routes;
        }
        VerifyOrQuit(err == OT_ERROR_NOT_FOUND);
        if (omrs != 1 || routes != 1 || t.Hop() != owner) return false;
        for (auto *ip = otIp6GetUnicastAddresses(peer); ip; ip = ip->mNext)
            if (ip->mAddressOrigin == OT_ADDRESS_ORIGIN_SLAAC && ip->mPreferred && ip->mValid &&
                AsCoreType(&ip->mAddress) == t.dst) return true;
        return false;
    }

    void Run(Core &sim, Trial::Path &b, const char *mode, unsigned start, unsigned installed, unsigned advertised)
    {
        auto &t = a.trial;
        auto *old = &a.node.GetInstance(), *live = &b.node.GetInstance();
        const auto ar = otThreadGetRloc16(old), br = otThreadGetRloc16(live);
        const bool keep = !strcmp(mode, "keep");
        const bool both = !strncmp(mode, "low", 3);
        const bool lowerRoute = both || !strncmp(mode, "route", 5);
        const bool lowerRio = both || !strncmp(mode, "rio", 3);
        unsigned stop = 12000;
        if (!keep)
        {
            VerifyOrQuit(lowerRoute || lowerRio || !strncmp(mode, "wait", 4));
            const char *number = mode + (lowerRio ? 3 : lowerRoute ? 5 : 4);
            char *end;
            const long delay = std::strtol(number, &end, 10);
            VerifyOrQuit(end != number && !*end && delay >= 0 && delay <= 5000);
            stop = unsigned(delay);
        }
        const unsigned origin = Now();
        const bool leaderA = a.node.Get<Mle::Mle>().IsLeader();
        VerifyOrQuit(origin == start+advertised+1 && advertised == installed && t.Hop() == br);
        sim.SetInfraIfImpairmentHook(Observe, this);
        t.lan.mInfraIf.SetEchoReplyHandler(Receive, this);
        std::vector<Trial> history;
        history.reserve(40);
        t.history = &history;
        unsigned stable = 0;
        if (lowerRoute) otBorderRoutingSetRoutePreference(live, OT_ROUTE_PREFERENCE_LOW);
        if (lowerRio) otBorderRoutingSetRouteInfoOptionPreference(live, OT_ROUTE_PREFERENCE_LOW);
        for (unsigned ms = 0; ms < 11000; ++ms)
        {
            if (ms == stop)
            {
                t.CheckPreference(ar, OT_ROUTE_PREFERENCE_MED);
                const auto preference = lowerRoute ? OT_ROUTE_PREFERENCE_LOW : OT_ROUTE_PREFERENCE_MED;
                t.CheckPreference(br, preference);
                VerifyOrQuit(otBorderRoutingGetRoutePreference(live) == preference);
                VerifyOrQuit(otBorderRoutingGetRouteInfoOptionPreference(live) ==
                             (lowerRio ? OT_ROUTE_PREFERENCE_LOW : OT_ROUTE_PREFERENCE_MED));
                t.retired = &b.node;
                t.stoppedUs = sim.GetNowMicro64();
                for (auto &prior : history)
                {
                    prior.retired = t.retired;
                    prior.stoppedUs = t.stoppedUs;
                }
                b.api.stop(Now());
                SuccessOrQuit(otBorderRoutingSetEnabled(live, false));
                SuccessOrQuit(otPlatInfraIfStateChanged(live, 1, false));
            }
            if (ms < 10000 && !(ms % 250))
            {
                if (ms) history.push_back(t);
                t.seq = ms/250+1;
                t.peerAt = t.replyAt = 0;
                VerifyOrQuit(t.lan.mInfraIf.HasAddress(t.host) && t.Send(a, true));
            }
            sim.AdvanceTime(1);
            if (ms >= stop) stable = Sole(t, ar) ? stable+1 : 0;
        }
        history.push_back(t);
        VerifyOrQuit(injected == 40 && history.size() == 40 && (keep || stable >= 1000) &&
                     otThreadGetRloc16(old) == ar && otThreadGetRloc16(live) == br &&
                     (leaderA ? a.node : b.node).Get<Mle::Mle>().IsLeader() &&
                     (leaderA ? b.node : a.node).Get<Mle::Mle>().IsRouter() &&
                     otBorderRoutingGetState(old) == OT_BORDER_ROUTING_STATE_RUNNING &&
                     otBorderRoutingGetState(live) == (keep ? OT_BORDER_ROUTING_STATE_RUNNING : OT_BORDER_ROUTING_STATE_DISABLED));
        auto name = [&](uint16_t hop) { VerifyOrQuit(hop == ar || hop == br || hop == 0xffff);
                                        return hop == ar ? 'A' : hop == br ? 'B' : '-'; };
        auto time = [&](unsigned at) { return at ? int(at-origin) : -1; };
        for (const auto &row : history)
        {
            VerifyOrQuit(row.delivered == !!received[row.seq]);
            printf("flow id=%u sent=%d peer=%d choice=%c exit=%c reply=%d received=%d\n",
                   row.seq, time(row.sentAt), time(row.peerAt), name(row.selected), name(row.returned),
                   time(row.replyAt), time(received[row.seq]));
        }
        printf("retire mode=%s installed=%u advertised=%u stable=%u leader=%c\n", mode, installed, advertised, stable, leaderA ? 'A' : 'B');
        t.history = nullptr;
        sim.SetInfraIfImpairmentHook(nullptr);
        t.lan.mInfraIf.SetEchoReplyHandler(nullptr, nullptr);
        for (auto *path : {&a, &b}) otIp6SetReceiveCallback(&path->node.GetInstance(), nullptr, nullptr);
    }
};
