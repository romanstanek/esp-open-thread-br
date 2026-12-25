struct RelayPeer
{
    const Ip6::Address &host, &peer;
    unsigned payload;
    uint16_t expected = 0;
    uint32_t received = 0;

    static void Request(void *ctx, otMessage *message, const otMessageInfo *info, const otIcmp6Header *header)
    {
        const auto &icmp = *AsCoreTypePtr(header);
        if (icmp.GetType() != Ip6::Icmp6Header::kTypeEchoRequest) return;
        auto &probe = *static_cast<RelayPeer *>(ctx);
        uint8_t data[1232];
        unsigned offset = otMessageGetOffset(message);
        VerifyOrQuit(probe.expected && icmp.GetId() == probe.expected &&
                     otIp6IsAddressEqual(&info->mPeerAddr, &probe.host) &&
                     otIp6IsAddressEqual(&info->mSockAddr, &probe.peer) &&
                     otMessageGetLength(message) == offset + probe.payload &&
                     otMessageRead(message, offset, data, probe.payload) == probe.payload);
        for (unsigned j = 0; j < probe.payload; ++j)
            VerifyOrQuit(data[j] == RelayByte(probe.expected, j));
        probe.expected = 0;
        probe.received = Core::Get().GetNow().GetValue();
    }
};

// Keep ingress on the survivor to isolate Thread return-path changes.
// Use the planned primary send times, then five more probes after clearing low.
template <typename Lookup>
static void RunRelayStream(Core &sim, Node &relay, Node &lost, Node &live, Node &peer,
                           const Ip6::Address &src, const Ip6::Address &dst, RelaySteering &steering,
                           Lookup next, unsigned cut, bool low, unsigned payload, unsigned offset = 0,
                           unsigned isolation = 4)
{
    const unsigned restore = cut + isolation;
    VerifyOrQuit((isolation == 4 || (isolation == 12 && offset == 42)) && restore <= 36);
    RelayPeer probe{src, dst, payload};
    Ip6::Icmp::Handler handler(RelayPeer::Request, &probe);
    SuccessOrQuit(peer.Get<Ip6::Icmp>().RegisterHandler(handler));
    uint16_t a = 0, b = 0;
    RelayEgress original{src, dst, a, &sim}, alternate{src, dst, b, &sim};
    original.payload = alternate.payload = payload;
    otIp6SetReceiveCallback(&lost.GetInstance(), RelayEgress::Receive, &original);
    otIp6SetReceiveCallback(&live.GetInstance(), RelayEgress::Receive, &alternate);
    auto locator = [](Node &node) { return node.Get<Mle::Mle>().GetRloc16(); };
    auto retries = [](Node &node) { return otLinkGetCounters(&node.GetInstance())->mTxDirectMaxRetryExpiry; };
    uint16_t old = locator(lost), survivor = locator(live), hop = locator(relay), source = locator(peer);
    uint32_t base = retries(relay), peerBase = retries(peer), start = sim.GetNow().GetValue();
    printf("stream original=%04x alternate=%04x relay=%04x peer=%04x cut=%u low=%u start=%u payload=%u\n",
           old, survivor, hop, source, cut, unsigned(low), start, payload);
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
        // The longest second cut ends at 36s. Restore both radios before
        // clearing low preference and sending the probe on that same tick.
        if (s == restore)
        {
            relay.SetRadioRange(100.0f);
            lost.SetRadioRange(100.0f);
        }
        // A successful alternate path alone cannot prove that the
        // departing radio was actually out of range in both directions.
        if (s >= cut)
        {
            float distance = lost.GetPositionX() - relay.GetPositionX();
            bool isolated = s < restore;
            VerifyOrQuit(distance == 10.0f && lost.GetPositionY() == relay.GetPositionY() &&
                         lost.GetPositionZ() == relay.GetPositionZ());
            VerifyOrQuit((distance > lost.GetRadioRange()) == isolated &&
                         (distance > relay.GetRadioRange()) == isolated);
        }
        if (s == cut || s == restore)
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
        // Nexus SendEchoRequest reserves bytes without filling them.
        // Give each probe a known pattern that spans the fragment boundaries.
        uint16_t id = offset + i + 1;
        probe.expected = id;
        uint8_t bytes[1232];
        VerifyOrQuit(payload <= sizeof(bytes));
        for (unsigned j = 0; j < payload; ++j) bytes[j] = RelayByte(id, j);
        auto &icmp = live.Get<Ip6::Icmp>();
        auto *message = icmp.NewMessage();
        VerifyOrQuit(message);
        SuccessOrQuit(message->AppendBytes(bytes, payload));
        Ip6::MessageInfo info;
        info.SetPeerAddr(dst);
        info.SetSockAddr(src);
        info.SetHopLimit(64);
        SuccessOrQuit(icmp.SendEchoRequest(*message, info, id));
        sim.AdvanceTime(1000);
        VerifyOrQuit(!probe.expected && (!a || !b));
        uint32_t rtt = (a ? original.received : alternate.received) - now;
        printf("receipt id=%u original=%u alternate=%u rtt=%d peer_ms=%u relay_delta=%u peer_delta=%u\n",
               id, a, b, a || b ? int(rtt) : -1, probe.received - now, retries(relay) - base, retries(peer) - peerBase);
    }
    SuccessOrQuit(peer.Get<Ip6::Icmp>().UnregisterHandler(handler));
    otIp6SetReceiveCallback(&lost.GetInstance(), nullptr, nullptr);
    otIp6SetReceiveCallback(&live.GetInstance(), nullptr, nullptr);
}
