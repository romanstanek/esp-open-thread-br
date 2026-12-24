// B remains active. A test driver can inspect the peer's Network Data,
// which a LAN host would not normally know.
struct ManagerReturn
{
    bool checked = false, installed = true;
    bool peerControl = false;
    unsigned peerUpgrade = 0;
    unsigned childLocator = 0;
    unsigned router = 0, qualified = 0, ready = 0, published = 0;
    unsigned trial = 0, committed = 0, denied = 0;
    unsigned baseline[3]{};
    char ingress[301]{};
    unsigned delay = 0, parent[16]{};
    bool survivor = false;

    // The host can see a missing reply, but cannot inspect peer state.
    // Keep a separate identifier space so late originals remain visible.
    void Retry(Node &a, Node &b, Node &peer, Echo &echo, unsigned ms)
    {
        const unsigned original = echo.sent;
        if (original <= 120 || ingress[original] != 'A' || echo.arrived[original]) return;
        VerifyOrQuit(installed && qualified && echo.extra < 15 && ms == (original - 1) * 1000 + delay);
        const unsigned id = Echo::kRegular + ++echo.extra;
        parent[echo.extra] = original;
        // Observe the route only after the host's decision to resend.
        auto target = otThreadGetRloc16(&peer.GetInstance());
        otRouterInfo info{};
        auto status = otThreadGetRouterInfo(&a.GetInstance(), target, &info);
        VerifyOrQuit(status == OT_ERROR_NONE || status == OT_ERROR_NOT_FOUND);
        printf("retry_route id=%u peer=%u survivor=%u link=%d hop=%u\n", id, target,
               otThreadGetRloc16(&b.GetInstance()), status == OT_ERROR_NONE ? int(info.mLinkEstablished) : -1,
               a.Get<RouterTable>().GetNextHop(target));
        printf("resend id=%u ms=%u ingress=%c a=%d b=%d\n", id, ms, survivor ? 'B' : 'A',
               Locator(&a.GetInstance(), echo.dst), Locator(&b.GetInstance(), echo.dst));
        VerifyOrQuit(weight_wire_ping(id, ms) == 1);
        WeightIngress::SendFrame(survivor ? b : a, echo.dst, echo.src, 0, id);
    }

    static unsigned Retries(Node &n)
    {
        return otLinkGetCounters(&n.GetInstance())->mTxDirectMaxRetryExpiry;
    }

    // Read without resolving or refreshing the mapping under test.
    static int Locator(otInstance *ot, const Ip6::Address &target)
    {
        otCacheEntryIterator it{};
        otCacheEntryInfo entry{};
        otError err;
        while ((err = otThreadGetNextCacheEntry(ot, &entry, &it)) == OT_ERROR_NONE)
        {
            if (!(AsCoreType(&entry.mTarget) == target)) continue;
            return entry.mState == OT_CACHE_ENTRY_STATE_CACHED || entry.mState == OT_CACHE_ENTRY_STATE_SNOOPED
                       ? int(entry.mRloc16) : -2;
        }
        VerifyOrQuit(err == OT_ERROR_NOT_FOUND);
        return -1;
    }

    static bool Visible(Gateway &leader, Gateway &live, Node &peer)
    {
        auto rloc = otThreadGetRloc16(leader.ot);
        return Published(peer, rloc, live.omr) && Route(peer, rloc, OT_ROUTE_PREFERENCE_MED);
    }

    void Poll(Gateway &leader, Gateway &live, Node &peer, unsigned ms, bool &running)
    {
        auto ot = leader.ot;
        auto role = otThreadGetDeviceRole(ot);
        bool allowed = lab_role_allowed(role, true);
        if (allowed && running && !router) return; // Original leader before reattachment.
        if (allowed && !router)
        {
            VerifyOrQuit(role == OT_DEVICE_ROLE_ROUTER);
            router = ms;
        }
        if (allowed && ms % 500) return;
        if (!allowed) leader.partition = {};
        bool neighbor = allowed && lab_neighbor_ready(ot, false, ms, leader.retained, &leader.partition);
        bool eligible = allowed && lab_partition_ready(&leader.partition, otThreadGetPartitionId(ot), neighbor, ms);
        if (eligible != running)
        {
            SuccessOrQuit(otBorderRoutingSetEnabled(ot, eligible));
            SuccessOrQuit(otPlatInfraIfStateChanged(ot, 1, eligible));
            running = eligible;
            printf("gate ms=%u running=%d role=%u\n", ms, running, unsigned(role));
            if (eligible && !qualified) qualified = ms;
        }
        Ip6::Prefix link, omr;
        otRoutePreference pref;
        installed = running && otBorderRoutingGetFavoredOnLinkPrefix(ot, &link) == OT_ERROR_NONE &&
                    link == live.link && otBorderRoutingGetFavoredOmrPrefix(ot, &omr, &pref) == OT_ERROR_NONE &&
                    omr == live.omr;
        if (installed && !ready) ready = ms;
        if (installed && !published && Visible(leader, live, peer)) published = ms;
    }

    void Probe(Node &a, Node &b, Node &peer, Gateway &leader, Gateway &live, Echo &echo,
               WeightIngress &requests, unsigned ms, unsigned stable)
    {
        if (!ms)
        {
            baseline[0] = Retries(a);
            baseline[1] = Retries(b);
            baseline[2] = Retries(peer);
        }
        const unsigned id = ++echo.sent;
        if (peerUpgrade && ms - peerUpgrade < 3000)
            printf("mapping id=%u child=%u peer=%u a=%d b=%d\n", id, childLocator, otThreadGetRloc16(&peer.GetInstance()),
                   Locator(leader.ot, echo.dst), Locator(live.ot, echo.dst));
        bool useA = ms >= 120000;
        if (useA)
        {
            VerifyOrQuit(stable >= 30000);
            if (checked)
            {
                // Test A in a regular slot. On failure use B for one
                // more request before attempting another witness.
                if (trial && echo.arrived[trial]) committed = ms;
                const bool retry = trial && !committed;
                trial = 0;
                useA = !retry && published && installed && Visible(leader, live, peer);
                // Counterfactual only. A LAN host cannot observe the peer's
                // exact promotion time. Divert just the first affected slot.
                if (peerControl && useA && peerUpgrade && ms - peerUpgrade < 1000)
                {
                    printf("divert id=%u\n", id);
                    useA = false;
                }
                if (useA && !committed) trial = id;
            }
        }
        ingress[id] = useA ? 'A' : 'B';
        const bool admit = !useA || installed;
        if (useA && admit) VerifyOrQuit(qualified && otThreadGetDeviceRole(leader.ot) == OT_DEVICE_ROLE_ROUTER);
        printf("return_probe id=%u ingress=%c admit=%d witness=%d\n", id, ingress[id], admit, trial == id);
        if (admit)
        {
            requests.Ping(useA ? a : b, echo.dst, echo.src, id, ms);
            return;
        }
        // One lwIP stack models both gateways. Remove its routes only
        // during this synchronous input on A. B remains available.
        weight_wire_routes(nullptr);
        VerifyOrQuit(weight_wire_ping(id, ms) == 0);
        weight_wire_routes(live.omr.mPrefix.mFields.m8);
        ++denied;
        ++requests.cancelled;
        requests.sent = id;
    }

    void Finish(Node &a, Node &b, Node &peer, Echo &echo, unsigned cut)
    {
        if (delay) printf("retry delay_ms=%u attempts=%u\n", delay, echo.extra);
        for (unsigned i = 1; i <= echo.extra; ++i)
        {
            unsigned id = Echo::kRegular + i;
            printf("repeat id=%u parent=%u arrival_ms=%u via=%c peer_ms=%d\n", id, parent[i],
                   echo.arrived[id] ? echo.arrived[id] - cut : 0, echo.via[id] ? echo.via[id] : '-',
                   echo.peerAt[id] ? int(echo.peerAt[id] - cut) : -1);
        }
        VerifyOrQuit(router && qualified >= router + 3000 && ready >= qualified && published >= ready);
        VerifyOrQuit(!checked || (committed && !denied));
        unsigned missed = 0, first = 0, viaA = 0, viaB = 0;
        for (unsigned id = 121; id <= echo.sent; ++id)
        {
            VerifyOrQuit(!echo.arrived[id] || (echo.peerAt[id] && echo.peerAt[id] <= echo.arrived[id]));
            if (!echo.arrived[id]) ++missed;
            else if (ingress[id] == 'A')
            {
                if (!first || echo.arrived[id] - cut < first) first = echo.arrived[id] - cut;
                if (echo.via[id] == 'A') ++viaA;
                else ++viaB;
            }
            if (id > echo.sent - 10) VerifyOrQuit(ingress[id] == 'A' && echo.arrived[id]);
        }
        VerifyOrQuit(first && missed >= denied);
        printf("qualification checked=%d router_ms=%u qualified_ms=%u installed_ms=%u published_ms=%u "
               "committed_ms=%u first_ms=%u denied=%u missed=%u via_a=%u via_b=%u retries=%u,%u,%u\n",
               checked, router, qualified, ready, published, committed, first, denied, missed, viaA, viaB,
               Retries(a) - baseline[0], Retries(b) - baseline[1], Retries(peer) - baseline[2]);
    }
};
