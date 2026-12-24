// Keep the survivor running. Apply the firmware qualification gates and
// manager shutdown order to the isolated gateway every 500 ms.
enum class RelayLoad { Off, Quiet, Active, Healthy };

struct RelayNeighbor
{
    lab_partition partition{};
    lab_route_repair repair{};
    uint32_t retained[32]{};
    uint32_t initialId, expiries;
    uint16_t locator;
    Ip6::Prefix link, omr;
    bool running = true;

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

    bool SamePrefixes(otInstance *ot) const
    {
        Ip6::Prefix current;
        otRoutePreference pref;
        return otBorderRoutingGetFavoredOnLinkPrefix(ot, &current) == OT_ERROR_NONE && current == link &&
               otBorderRoutingGetFavoredOmrPrefix(ot, &current, &pref) == OT_ERROR_NONE && current == omr;
    }

    bool Poll(Node &node, unsigned ms)
    {
        auto *ot = &node.GetInstance();
        VerifyOrQuit(otThreadGetDeviceRole(ot) == OT_DEVICE_ROLE_ROUTER &&
                     otThreadGetPartitionId(ot) == initialId && otThreadGetRloc16(ot) == locator);
        bool adjacent = lab_neighbor_ready(ot, false, ms, retained, &partition);
        bool ready = lab_partition_ready(&partition, initialId, adjacent, ms);
        if (ready != running)
        {
            SuccessOrQuit(otBorderRoutingSetEnabled(ot, ready));
            SuccessOrQuit(otPlatInfraIfStateChanged(ot, 1, ready));
            running = ready;
        }
        VerifyOrQuit(otBorderRoutingGetState(ot) == (running ? OT_BORDER_ROUTING_STATE_RUNNING :
                                                             OT_BORDER_ROUTING_STATE_DISABLED));
        printf("neighbor ms=%u adjacent=%u ready=%u expires=%u\n", ms, adjacent, ready,
               otLinkGetCounters(ot)->mTxDirectMaxRetryExpiry - expiries);
        if (!adjacent || !ready || !SamePrefixes(ot))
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
            if (partition.missing_until_ms || !SamePrefixes(ot) ||
                otBorderRouterGetNextRoute(ot, &it, &local) != OT_ERROR_NONE ||
                !lab_repair_ula(&local) || local.mPreference != OT_ROUTE_PREFERENCE_MED ||
                otBorderRouterGetNextRoute(ot, &it, &local) != OT_ERROR_NOT_FOUND) return false;
            return true;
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
