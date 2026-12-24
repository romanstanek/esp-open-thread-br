// Keep ingress on the survivor to isolate Thread return-path changes.
// Use the planned primary send times, then five more probes after clearing low.
template <typename Lookup>
static void RunRelayStream(Core &sim, Node &relay, Node &lost, Node &live, Node &peer,
                           const Ip6::Address &src, const Ip6::Address &dst, RelaySteering &steering,
                           Lookup next, unsigned cut, bool low, unsigned offset = 0)
{
    uint16_t a = 0, b = 0;
    RelayEgress original{src, dst, a, &sim}, alternate{src, dst, b, &sim};
    otIp6SetReceiveCallback(&lost.GetInstance(), RelayEgress::Receive, &original);
    otIp6SetReceiveCallback(&live.GetInstance(), RelayEgress::Receive, &alternate);
    auto locator = [](Node &node) { return node.Get<Mle::Mle>().GetRloc16(); };
    auto retries = [](Node &node) { return otLinkGetCounters(&node.GetInstance())->mTxDirectMaxRetryExpiry; };
    uint16_t old = locator(lost), survivor = locator(live), hop = locator(relay), source = locator(peer);
    uint32_t base = retries(relay), peerBase = retries(peer), start = sim.GetNow().GetValue();
    printf("stream original=%04x alternate=%04x relay=%04x peer=%04x cut=%u low=%u start=%u\n",
           old, survivor, hop, source, cut, unsigned(low), start);
    for (unsigned i = 0; i < 42; ++i)
    {
        if (i == 41)
        {
            VerifyOrQuit(steering.Sample("end", sim.GetNow().GetValue() - start, next()) == 0);
            sim.AdvanceTime(30000);
        }
        unsigned s = i == 41 ? 71 : i;
        uint32_t now = sim.GetNow().GetValue();
        VerifyOrQuit(now - start == s * 1000);
        VerifyOrQuit(relay.Get<Mle::Mle>().IsLeader() && locator(relay) == hop &&
                     peer.Get<Mle::Mle>().IsRouter() && locator(peer) == source &&
                     lost.Get<Mle::Mle>().IsRouter() && locator(lost) == old &&
                     live.Get<Mle::Mle>().IsRouter() && locator(live) == survivor);
        if (s == 8 && low) otBorderRoutingSetRoutePreference(&lost.GetInstance(), OT_ROUTE_PREFERENCE_LOW);
        if (s == cut)
        {
            lost.SetPosition(10.0f, 0.0f);
            relay.SetRadioRange(5.0f);
            lost.SetRadioRange(5.0f);
        }
        if (s == cut + 4)
        {
            relay.SetRadioRange(100.0f);
            lost.SetRadioRange(100.0f);
        }
        // A successful alternate path alone cannot prove that the
        // departing radio was actually out of range in both directions.
        if (s >= cut)
        {
            float distance = lost.GetPositionX() - relay.GetPositionX();
            bool isolated = s < cut + 4;
            VerifyOrQuit(distance == 10.0f && lost.GetPositionY() == relay.GetPositionY() &&
                         lost.GetPositionZ() == relay.GetPositionZ());
            VerifyOrQuit((distance > lost.GetRadioRange()) == isolated &&
                         (distance > relay.GetRadioRange()) == isolated);
        }
        if (s == cut || s == cut + 4)
            printf("radio ms=%u isolated=%u\n", now - start, unsigned(s == cut));
        for (Node *node : {&live, &peer})
        {
            VerifyOrQuit(node->GetPositionX() == relay.GetPositionX() &&
                         node->GetPositionY() == relay.GetPositionY() &&
                         node->GetPositionZ() == relay.GetPositionZ());
        }
        if (s == 36 && low) otBorderRoutingClearRoutePreference(&lost.GetInstance());
        unsigned mask = steering.Sample(i == 41 ? "recheck" : "send", now - start, next());
        if (i == 41) VerifyOrQuit(mask == 0);
        a = b = 0;
        live.SendEchoRequest(dst, offset + i + 1, 0, 64, &src);
        sim.AdvanceTime(1000);
        VerifyOrQuit(!a || !b);
        uint32_t rtt = (a ? original.received : alternate.received) - now;
        printf("receipt id=%u original=%u alternate=%u rtt=%d relay_delta=%u peer_delta=%u\n",
               offset + i + 1, a, b, a || b ? int(rtt) : -1, retries(relay) - base, retries(peer) - peerBase);
    }
    otIp6SetReceiveCallback(&lost.GetInstance(), nullptr, nullptr);
    otIp6SetReceiveCallback(&live.GetInstance(), nullptr, nullptr);
}
