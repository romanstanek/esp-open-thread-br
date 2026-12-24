// Keep the survivor running. Apply the firmware qualification gates and
// manager shutdown order to the isolated gateway every 500 ms.
enum class RelayLoad { Off, Quiet, Active, Healthy, Restart };

struct RelayNeighbor
{
    lab_partition partition{};
    lab_route_repair repair{};
    uint32_t retained[32]{};
    uint32_t initialId, expiries;
    uint16_t locator;
    Ip6::Prefix link, omr;
    bool running = true;
    bool scheduled = false;

    Node *gateway;
    uint64_t cutUs;

    static void Observe(const InfraIfPacketInfo &info, std::vector<uint8_t> &bytes, PacketAction &, void *ctx)
    {
        auto &t = *static_cast<RelayNeighbor *>(ctx);
        auto &node = *t.gateway;
        if (info.mSrcNodeId != node.GetId() || bytes.size() < 48 || bytes[6] != 58) return;
        auto us = static_cast<unsigned long long>(Core::Get().GetNowMicro64() - t.cutUs);
        if (bytes[40] == Ip6::Icmp6Header::kTypeRouterSolicit)
        {
            printf("solicit us=%llu\n", us);
            return;
        }
        if (bytes[40] != Ip6::Icmp6Header::kTypeRouterAdvert) return;
        Ip6::Nd::Icmp6Packet packet;
        packet.Init(bytes.data() + 40, bytes.size() - 40);
        Ip6::Nd::RouterAdvert::RxMessage ra(packet);
        VerifyOrQuit(ra.IsValid() && bytes[7] == 255);
        for (const auto &option : ra)
        {
            if (option.GetType() != Ip6::Nd::Option::kTypeRouteInfo) continue;
            const auto &rio = static_cast<const Ip6::Nd::RouteInfoOption &>(option);
            VerifyOrQuit(rio.IsValid());
            Ip6::Prefix prefix;
            rio.GetPrefix(prefix);
            if (prefix != t.omr) continue;
            printf("rio us=%llu lifetime=%u discovery=%u link=%s\n", us, rio.GetRouteLifetime(),
                   node.Get<BorderRouter::RxRaTracker>().IsInitialRouterDiscoveryFinished(),
                   Name(t.LinkState(&node.GetInstance())));
        }
    }

    void Capture(Core &sim, Node &node)
    {
        gateway = &node;
        cutUs = sim.GetNowMicro64();
        sim.SetInfraIfImpairmentHook(Observe, this);
    }

    void Start(Node &node)
    {
        auto *ot = &node.GetInstance();
        otRoutePreference pref;
        SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(ot, &link));
        SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(ot, &omr, &pref));
        initialId = otThreadGetPartitionId(ot);
        locator = otThreadGetRloc16(ot);
        expiries = otLinkGetCounters(ot)->mTxDirectMaxRetryExpiry;
        // Both managers have already run for at least 60 seconds.
        partition.id = initialId;
        partition.stable = partition.tracking = true;
        VerifyOrQuit(lab_neighbor_ready(ot, false, 0, retained, &partition));
    }

    enum class Prefix { Error, Empty, Changed, Same };

    static const char *Name(Prefix state)
    {
        static const char *const names[] = {"error", "empty", "changed", "same"};
        return names[static_cast<unsigned>(state)];
    }

    Prefix LinkState(otInstance *ot) const
    {
        Ip6::Prefix current;
        if (otBorderRoutingGetFavoredOnLinkPrefix(ot, &current) != OT_ERROR_NONE) return Prefix::Error;
        if (!current.GetLength()) return Prefix::Empty;
        return current == link ? Prefix::Same : Prefix::Changed;
    }

    Prefix OmrState(otInstance *ot) const
    {
        Ip6::Prefix current;
        otRoutePreference pref;
        if (otBorderRoutingGetFavoredOmrPrefix(ot, &current, &pref) != OT_ERROR_NONE) return Prefix::Error;
        if (!current.GetLength()) return Prefix::Empty;
        return current == omr ? Prefix::Same : Prefix::Changed;
    }

    bool Poll(Node &node, unsigned ms)
    {
        auto *ot = &node.GetInstance();
        VerifyOrQuit(otThreadGetDeviceRole(ot) == OT_DEVICE_ROLE_ROUTER &&
                     otThreadGetPartitionId(ot) == initialId && otThreadGetRloc16(ot) == locator);
        bool adjacent = lab_neighbor_ready(ot, false, ms, retained, &partition);
        bool ready = lab_partition_ready(&partition, initialId, adjacent, ms);
        // In-range control isolates the manager restart from radio failure.
        if (scheduled)
        {
            VerifyOrQuit(adjacent && ready);
            ready = ms < 4500 || ms >= 9000;
        }
        if (ready != running)
        {
            SuccessOrQuit(otBorderRoutingSetEnabled(ot, ready));
            SuccessOrQuit(otPlatInfraIfStateChanged(ot, 1, ready));
            running = ready;
        }
        VerifyOrQuit(otBorderRoutingGetState(ot) == (running ? OT_BORDER_ROUTING_STATE_RUNNING :
                                                             OT_BORDER_ROUTING_STATE_DISABLED));
        Prefix lan = LinkState(ot), mesh = OmrState(ot);
        printf("discovery ms=%u finished=%u link=%s omr=%s\n", ms,
               node.Get<BorderRouter::RxRaTracker>().IsInitialRouterDiscoveryFinished(),
               Name(lan), Name(mesh));
        printf("neighbor ms=%u adjacent=%u ready=%u expires=%u\n", ms, adjacent, ready,
               otLinkGetCounters(ot)->mTxDirectMaxRetryExpiry - expiries);
        if (!adjacent || !ready || lan != Prefix::Same || mesh != Prefix::Same)
        {
            repair = {};
            return false;
        }
        return lab_route_repair_due(&repair, ot, 1, ms);
    }

    void Restore(Core &sim, Node &node, Node **nodes, const Ip6::Prefix &prefix)
    {
        auto *ot = &node.GetInstance();
        otBorderRoutingClearRoutePreference(ot);
        bool retried = false;
        unsigned firstMedium = 0;
        auto restored = [&](unsigned delay) {
            otNetworkDataIterator it = OT_NETWORK_DATA_ITERATOR_INIT;
            otExternalRouteConfig local;
            if (!running || otBorderRoutingGetRoutePreference(ot) != OT_ROUTE_PREFERENCE_MED) return false;
            for (unsigned i = 0; i < 4; ++i)
            {
                VerifyOrQuit(PeerRoute(*nodes[i], nodes[2]->Get<Mle::Mle>().GetRloc16(), prefix) == Route::Medium);
                if (PeerRoute(*nodes[i], locator, prefix) != Route::Medium) return false;
            }
            if (!firstMedium) firstMedium = delay;
            Prefix lan = LinkState(ot), mesh = OmrState(ot);
            bool stable = otBorderRouterGetNextRoute(ot, &it, &local) == OT_ERROR_NONE &&
                          lab_repair_ula(&local) && local.mPreference == OT_ROUTE_PREFERENCE_MED &&
                          otBorderRouterGetNextRoute(ot, &it, &local) == OT_ERROR_NOT_FOUND;
            printf("medium delay=%u local=%u adjacent=%u\n", delay, stable, !partition.missing_until_ms);
            return !partition.missing_until_ms && lan == Prefix::Same && mesh == Prefix::Same && stable;
        };
        for (unsigned delay = 500; delay <= 360000; delay += 500)
        {
            sim.AdvanceTime(500);
            if (Poll(node, 10000 + delay))
            {
                VerifyOrQuit(!retried);
                SuccessOrQuit(otBorderRouterRegister(ot));
                retried = true;
            }
            if (restored(delay))
            {
                printf("recovered delay=%u retried=%u medium=%u\n", delay, retried, firstMedium);
                for (unsigned check = 500; check <= 30000; check += 500)
                {
                    sim.AdvanceTime(500);
                    VerifyOrQuit(!Poll(node, 10000 + delay + check) && restored(delay + check));
                }
                return;
            }
        }
        VerifyOrQuit(false);
    }
};
