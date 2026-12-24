// Check the actual Network Data view, including entries that lack one of
// the flags required by Published(). A deprecated address may still reply.
static void TransitState(Node &a, Node &b, Node &peer, Gateway &leader, Gateway &live,
                         const Echo &echo, bool withdrawn, bool demoted = false)
{
    const auto ra = otThreadGetRloc16(leader.ot), rb = otThreadGetRloc16(live.ot);
    VerifyOrQuit(ra != rb && otBorderRoutingGetState(leader.ot) == OT_BORDER_ROUTING_STATE_RUNNING &&
                 otBorderRoutingGetState(live.ot) == (withdrawn ? OT_BORDER_ROUTING_STATE_DISABLED :
                                                                  OT_BORDER_ROUTING_STATE_RUNNING));
    Ip6::Prefix favored;
    otRoutePreference pref;
    SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(leader.ot, &favored, &pref));
    VerifyOrQuit(favored == live.omr);
    SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(leader.ot, &favored));
    VerifyOrQuit(favored == live.link);
    for (auto *node : {&a, &b, &peer})
    {
        auto *ot = &node->GetInstance();
        otNetworkDataIterator it = OT_NETWORK_DATA_ITERATOR_INIT;
        otBorderRouterConfig entry;
        otError err;
        unsigned count = 0;
        while ((err = otNetDataGetNextOnMeshPrefix(ot, &it, &entry)) == OT_ERROR_NONE)
        {
            if (!(AsCoreType(&entry.mPrefix) == live.omr)) continue;
            VerifyOrQuit(entry.mRloc16 == ra || (!withdrawn && entry.mRloc16 == rb));
            ++count;
        }
        VerifyOrQuit(err == OT_ERROR_NOT_FOUND && count == (withdrawn ? 1u : 2u) &&
                     Published(*node, ra, live.omr) && (withdrawn || Published(*node, rb, live.omr)));
        it = OT_NETWORK_DATA_ITERATOR_INIT;
        otExternalRouteConfig route;
        count = 0;
        while ((err = otNetDataGetNextRoute(ot, &it, &route)) == OT_ERROR_NONE)
        {
            VerifyOrQuit(route.mRloc16 == ra || (!withdrawn && route.mRloc16 == rb));
            ++count;
        }
        VerifyOrQuit(err == OT_ERROR_NOT_FOUND && count == (withdrawn ? 1u : 2u) &&
                     Route(*node, ra, OT_ROUTE_PREFERENCE_MED) && (withdrawn || Route(*node, rb, demoted ? OT_ROUTE_PREFERENCE_LOW : OT_ROUTE_PREFERENCE_MED)));
    }
    bool valid = false;
    for (auto *addr = otIp6GetUnicastAddresses(&peer.GetInstance()); addr; addr = addr->mNext)
        if (otIp6IsAddressEqual(&addr->mAddress, &echo.dst))
            valid = addr->mValid && addr->mPreferred && addr->mAddressOrigin == OT_ADDRESS_ORIGIN_SLAAC;
    VerifyOrQuit(valid);
    uint16_t next;
    SuccessOrQuit(peer.Get<NetworkData::Leader>().RouteLookup(echo.dst, echo.src, next));
    VerifyOrQuit(next == ra || (!withdrawn && !demoted && next == rb));
}

static bool LocalOmr(Gateway &gateway)
{
    otNetworkDataIterator it = OT_NETWORK_DATA_ITERATOR_INIT;
    otBorderRouterConfig entry;
    otError err;
    while ((err = otBorderRouterGetNextOnMeshPrefix(gateway.ot, &it, &entry)) == OT_ERROR_NONE)
        if (AsCoreType(&entry.mPrefix) == gateway.omr) return true;
    VerifyOrQuit(err == OT_ERROR_NOT_FOUND);
    return false;
}

// Only the ingress changes at 120 s in the keep control. The other
// variants withdraw B then, with optional preparation ten seconds earlier.
static void TransitProbe(Node &a, Node &b, Node &peer, Gateway &leader, Gateway &live, Echo &echo,
                         WeightIngress &requests, const char *transit, unsigned elapsed, unsigned stable)
{
    const bool staged = !strcmp(transit, "staged");
    const bool withdraw = strcmp(transit, "keep") != 0;
    if (elapsed == 110000 && !strcmp(transit, "promote"))
    {
        TransitState(a, b, peer, leader, live, echo, false);
        const bool request = a.Get<Mle::Mle>().IsChild();
        if (request) SuccessOrQuit(otThreadBecomeRouter(leader.ot));
        printf("upgrade ms=%u requested=%d\n", elapsed, request);
    }
    if (elapsed == 110000 && staged)
    {
        TransitState(a, b, peer, leader, live, echo, false);
        otBorderRoutingSetRoutePreference(live.ot, OT_ROUTE_PREFERENCE_LOW);
        printf("demote ms=%u\n", elapsed);
    }
    if (elapsed == 120000)
    {
        VerifyOrQuit(stable >= 30000);
        TransitState(a, b, peer, leader, live, echo, false, staged);
        VerifyOrQuit(LocalOmr(live));
        if (withdraw)
        {
            SuccessOrQuit(otBorderRoutingSetEnabled(live.ot, false));
            VerifyOrQuit(!LocalOmr(live));
        }
        printf("intervention mode=%s ms=%u\n", transit, elapsed);
    }
    if (elapsed >= 275000) TransitState(a, b, peer, leader, live, echo, withdraw);
    const auto ra = otThreadGetRloc16(leader.ot), rb = otThreadGetRloc16(live.ot);
    printf("path ms=%u omr_a=%d omr_b=%d route_a=%d route_b=%d\n", elapsed,
           Published(peer, ra, live.omr), Published(peer, rb, live.omr),
           Route(peer, ra, OT_ROUTE_PREFERENCE_MED), Route(peer, rb, OT_ROUTE_PREFERENCE_MED));
    requests.Ping(elapsed < 120000 ? b : a, echo.dst, echo.src, ++echo.sent, elapsed);
}
