// Keep both routing managers running. The cut-only harness assumes a
// single promotion, so stop its callbacks and polling during remerges.
static void Isolation(Core &sim, Node &a, Node &b, Node &peer, Gateway &leader, Gateway &live,
                      unsigned seconds, const char *custom)
{
    otRemoveStateChangeCallback(leader.ot, Gateway::Changed, &leader);
    otRemoveStateChangeCallback(live.ot, Gateway::Changed, &live);
    otInstance *p = &peer.GetInstance();
    otOperationalDatasetTlvs original{}, current{};
    SuccessOrQuit(otDatasetGetActiveTlvs(p, &original));
    const auto age = b.Get<RouterTable>().GetLeaderAge();
    const auto initial = otThreadGetPartitionId(leader.ot);
    VerifyOrQuit(!sim.GetRadioModel().IsTimedMode());
    for (auto *node : {&a, &b, &peer})
    {
        VerifyOrQuit(node->GetPositionX() == 0 && node->GetPositionY() == 0 && node->GetPositionZ() == 0 &&
                     node->GetRadioRange() == 0);
        if (seconds) node->SetRadioRange(5);
        VerifyOrQuit(otThreadGetPartitionId(&node->GetInstance()) == initial);
    }
    const unsigned restore = seconds * 1000;
    if (restore) a.SetPosition(10, 0);
    unsigned attach = 0, promoted = 0, overlap = 0, lastOverlap = 0, stable = 0;
    // A wall-clock timeout cannot distinguish a slow host from an endless
    // NetData feedback loop. Bound notifications per node per simulated ms.
    struct Guard
    {
        unsigned tick = 0, count = 0;
        char node;
        Node *survivor = nullptr;
        Ip6::Prefix local;
        static void Changed(otChangedFlags flags, void *context)
        {
            if (!(flags & OT_CHANGED_THREAD_NETDATA)) return;
            auto &guard = *static_cast<Guard *>(context);
            if (guard.tick != Now())
            {
                guard.tick = Now();
                guard.count = 0;
            }
            ++guard.count;
            if (guard.survivor && guard.count >= 16 && guard.count <= 23)
            {
                auto *ot = &guard.survivor->GetInstance();
                Ip6::Prefix favored;
                otRoutePreference pref;
                int choice = otBorderRoutingGetFavoredOmrPrefix(ot, &favored, &pref) == OT_ERROR_NONE
                                 ? int(favored == guard.local) : -1;
                printf("burst tick_ms=%u count=%u version=%u role=%u partition=%u local_favored=%d local_published=%d\n",
                       guard.tick, guard.count, unsigned(otNetDataGetVersion(ot)), unsigned(otThreadGetDeviceRole(ot)),
                       unsigned(otThreadGetPartitionId(ot)), choice,
                       Published(*guard.survivor, otThreadGetRloc16(ot), guard.local));
            }
            if (guard.count == 1024)
            {
                printf("stall node=%c tick_ms=%u netdata=%u\n", guard.node, guard.tick, guard.count);
                exit(3);
            }
        }
    } guards[3];
    unsigned index = 0;
    for (auto *ot : {leader.ot, live.ot, p})
    {
        guards[index].node = "ABP"[index];
        if (ot == live.ot)
        {
            guards[index].survivor = &b;
            SuccessOrQuit(otBorderRoutingGetOmrPrefix(ot, &guards[index].local));
        }
        SuccessOrQuit(otSetStateChangedCallback(ot, Guard::Changed, &guards[index]));
        ++index;
    }
    printf("start gap_s=%u timeout_s=%u age_s=%u tick_ms=%u\n", seconds,
           unsigned(otThreadGetNetworkIdTimeout(live.ot)), unsigned(age), Now());
    for (unsigned ms = 1; ms <= restore + 240000; ++ms)
    {
        sim.AdvanceTime(1);
        if (ms == 5000) otBorderRoutingClearRoutePreference(live.ot);
        if (ms == restore)
        {
            if (custom)
            {
                Ip6::Prefix own;
                SuccessOrQuit(otBorderRoutingGetOmrPrefix(leader.ot, &own));
                VerifyOrQuit(!(own == live.omr));
                const auto &prefix = !strcmp(custom, "shared") ? live.omr : own;
                SuccessOrQuit(otBorderRoutingSetOmrConfig(leader.ot, OT_BORDER_ROUTING_OMR_CONFIG_CUSTOM,
                                                           &prefix, OT_ROUTE_PREFERENCE_LOW));
                printf("leader_omr=%s\n", custom);
            }
            a.SetPosition(0, 0);
            for (auto *node : {&a, &b, &peer}) node->SetRadioRange(0);
        }
        if (!attach && b.Get<Mle::Mle>().IsAttaching()) attach = ms;
        const bool la = a.Get<Mle::Mle>().IsLeader(), lb = b.Get<Mle::Mle>().IsLeader();
        const bool lp = peer.Get<Mle::Mle>().IsLeader();
        if (lb && !promoted)
        {
            promoted = ms;
            printf("promotion ms=%u original=%d\n", ms, la);
        }
        const auto id = otThreadGetPartitionId(leader.ot);
        const auto router = otThreadGetLeaderRouterId(leader.ot);
        const bool shared = id == otThreadGetPartitionId(live.ot) && id == otThreadGetPartitionId(p) &&
                            router == otThreadGetLeaderRouterId(live.ot) && router == otThreadGetLeaderRouterId(p);
        if (la + lb + lp > 1)
        {
            ++overlap;
            lastOverlap = ms;
        }
        if (ms <= restore) VerifyOrQuit(la && id == initial);
        if (ms <= restore || !shared || la + lb + lp != 1 ||
            !a.Get<Mle::Mle>().IsAttached() || !b.Get<Mle::Mle>().IsAttached() || !peer.Get<Mle::Mle>().IsAttached())
            stable = 0;
        else
            ++stable;
    }
    index = 0;
    for (auto *ot : {leader.ot, live.ot, p})
        otRemoveStateChangeCallback(ot, Guard::Changed, &guards[index++]);
    leader.CheckIdentity();
    live.CheckIdentity();
    SuccessOrQuit(otDatasetGetActiveTlvs(p, &current));
    VerifyOrQuit(lab_same_dataset(&current, &original));
    printf("isolation gap_s=%u timeout_s=%u age_s=%u attach_ms=%u promoted_ms=%u overlap_ms=%u "
           "last_overlap_ms=%u stable_ms=%u original=%d\n", seconds, unsigned(otThreadGetNetworkIdTimeout(live.ot)),
           unsigned(age), attach, promoted, overlap, lastOverlap, stable, a.Get<Mle::Mle>().IsLeader());
}
