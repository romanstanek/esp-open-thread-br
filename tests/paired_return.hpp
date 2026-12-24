// Included inside ot::Nexus by return_path.cpp. Compare one active peer
// with a quiet peer and a matched run in which neither receives probes.
struct PairedReplies : WeightedReplies
{
    const Ip6::Address &source;
    const Ip6::Address *targets;

    PairedReplies(const Ip6::Address &src, const Ip6::Address *dst) : source(src), targets(dst) {}

    static void Receive(void *context, otMessage *message, const otMessageInfo *info, const otIcmp6Header *header)
    {
        const auto &icmp = *AsCoreTypePtr(header);
        if (icmp.GetType() != Ip6::Icmp6Header::kTypeEchoReply) return;
        auto &log = *static_cast<PairedReplies *>(context);
        uint16_t id = icmp.GetId();
        VerifyOrQuit((id >= 1 && id <= 12) || (id >= 21 && id <= 32) || (id >= 41 && id <= 52));
        VerifyOrQuit(AsCoreType(&info->mPeerAddr) == log.targets[id >= 41 ? 1 : 0]);
        VerifyOrQuit(AsCoreType(&info->mSockAddr) == log.source);
        WeightedReplies::Receive(static_cast<WeightedReplies *>(&log), message, info, header);
    }
};

static void PairedReturn(bool active, bool cut, unsigned seconds, bool delayed)
{
    Core sim;
    Node &leader = sim.CreateNode();
    Node &alternate = sim.CreateNode();
    Node *peers[] = {&sim.CreateNode(), &sim.CreateNode()};
    sim.AdvanceTime(0);
    // Each peer hears both gateways but cannot update the other directly.
    AllowLinkBetween(leader, alternate);
    for (Node *peer : peers)
    {
        AllowLinkBetween(*peer, leader);
        AllowLinkBetween(*peer, alternate);
    }
    leader.Form();
    sim.AdvanceTime(13000);
    alternate.Join(leader);
    for (Node *peer : peers) peer->Join(leader);
    sim.AdvanceTime(200000);
    Publish(leader);
    Publish(alternate);
    sim.AdvanceTime(10000);
    Ip6::Address src, dst[2];
    Address(leader, "fd02::5678", src);
    Address(alternate, "fd02::5678", src);
    Address(*peers[0], "fd01::1234", dst[0]);
    Address(*peers[1], "fd01::1235", dst[1]);
    Ip6::Prefix prefix;
    SuccessOrQuit(prefix.FromString("fc00::/7"));
    uint16_t a = leader.Get<Mle::Mle>().GetRloc16();
    uint16_t b = alternate.Get<Mle::Mle>().GetRloc16();
    auto version = [](Node &node) { return node.Get<NetworkData::Leader>().GetVersion(NetworkData::kFullSet); };
    auto selected = [&](unsigned k) {
        uint16_t rloc;
        SuccessOrQuit(peers[k]->Get<NetworkData::Leader>().RouteLookup(dst[k], src, rloc));
        VerifyOrQuit(rloc == a || rloc == b);
        return rloc;
    };
    auto check = [&](Node &node, Route first, Route second) {
        VerifyOrQuit(PeerRoute(node, a, prefix) == first && PeerRoute(node, b, prefix) == second);
        VerifyOrQuit(otThreadGetPartitionId(&node.GetInstance()) == otThreadGetPartitionId(&leader.GetInstance()));
    };
    auto expiries = [&](unsigned k) { return otLinkGetCounters(&peers[k]->GetInstance())->mTxDirectMaxRetryExpiry; };
    PublishRoute(leader, NetworkData::kRoutePreferenceLow);
    sim.AdvanceTime(5000);
    uint8_t stale = version(leader);
    for (unsigned k = 0; k < 2; k++)
    {
        check(*peers[k], Route::Low, Route::Medium);
        VerifyOrQuit(peers[k]->Get<Mle::Mle>().IsRouter() && version(*peers[k]) == stale && selected(k) == b);
        peers[k]->SetPosition(delayed && k == 1 ? 200 : 10, 0);
    }
    auto range = [&](float value) {
        for (Node *node : {&leader, &alternate, peers[0], peers[1]}) node->SetRadioRange(value);
    };
    range(5);
    PublishRoute(leader, NetworkData::kRoutePreferenceMedium);
    sim.AdvanceTime(2500);
    for (Node *node : {&leader, &alternate}) check(*node, Route::Medium, Route::Medium);
    PublishRoute(alternate, NetworkData::kRoutePreferenceLow);
    sim.AdvanceTime(2500);
    uint8_t current = version(leader);
    VerifyOrQuit(current == static_cast<uint8_t>(stale + 2) && version(alternate) == current);
    for (Node *node : {&leader, &alternate}) check(*node, Route::Medium, Route::Low);
    for (unsigned k = 0; k < 2; k++)
    {
        check(*peers[k], Route::Low, Route::Medium);
        VerifyOrQuit(version(*peers[k]) == stale && selected(k) == b);
    }

    PairedReplies first(src, dst), second(src, dst);
    first.start = second.start = sim.GetNow().GetValue() - 1;
    Ip6::Icmp::Handler one(PairedReplies::Receive, &first), two(PairedReplies::Receive, &second);
    SuccessOrQuit(leader.Get<Ip6::Icmp>().RegisterHandler(one));
    SuccessOrQuit(alternate.Get<Ip6::Icmp>().RegisterHandler(two));
    range(100);
    unsigned guard = 0;
    for (unsigned i = 0; i < seconds; ++i)
    {
        if (delayed && i == 8)
        {
            VerifyOrQuit(version(*peers[1]) == stale && selected(1) == b);
            peers[1]->SetPosition(10, 0);
        }
        unsigned id = i + 1;
        if (active) leader.SendEchoRequest(dst[0], id, 8, 64, &src);
        sim.AdvanceTime(1000);
        if (active)
        {
            VerifyOrQuit((first.at[id] != 0) != (second.at[id] != 0));
            uint32_t stamp = first.at[id] ? first.at[id] : second.at[id];
            VerifyOrQuit(stamp - 1 - i * 1000 < 1000);
            guard = first.at[id] ? guard + 1 : 0;
        }
    }
    VerifyOrQuit(leader.Get<Mle::Mle>().IsLeader() && alternate.Get<Mle::Mle>().IsRouter());
    printf("paired start active=%u cut=%u seconds=%u a=%04x b=%04x stale=%u current=%u guard=%u delayed=%u\n",
           active, cut, seconds, a, b, stale, current, guard, delayed);
    uint32_t before[2];
    for (unsigned k = 0; k < 2; k++)
    {
        bool fresh = version(*peers[k]) == current;
        VerifyOrQuit(peers[k]->Get<Mle::Mle>().IsRouter() && (fresh || version(*peers[k]) == stale));
        check(*peers[k], fresh ? Route::Medium : Route::Low, fresh ? Route::Low : Route::Medium);
        VerifyOrQuit(selected(k) == (fresh ? a : b));
        before[k] = expiries(k);
        printf("paired peer=%u rloc=%04x fresh=%u selected=%04x\n",
               k, peers[k]->Get<Mle::Mle>().GetRloc16(), fresh, selected(k));
    }
    if (cut) alternate.SetPowered(false);
    // Separate peer trains by half a second and keep both handlers alive.
    // IDs 21-32 and 41-52 never overlap with the pre-cut probes.
    for (unsigned i = 0; i < 12; ++i)
    {
        for (unsigned k = 0; k < 2; k++)
        {
            leader.SendEchoRequest(dst[k], 21 + 20 * k + i, 8, 64, &src);
            sim.AdvanceTime(500);
        }
    }
    sim.AdvanceTime(500);
    SuccessOrQuit(leader.Get<Ip6::Icmp>().UnregisterHandler(one));
    SuccessOrQuit(alternate.Get<Ip6::Icmp>().UnregisterHandler(two));
    unsigned received = active ? seconds : 0;
    for (unsigned k = 0; k < 2; k++)
    {
        unsigned viaA = 0, viaB = 0;
        for (unsigned i = 0; i < 12; ++i)
        {
            unsigned id = 21 + 20 * k + i;
            VerifyOrQuit(!first.at[id] || !second.at[id]);
            if (!first.at[id] && !second.at[id]) continue;
            uint32_t rtt = (first.at[id] ? first.at[id] : second.at[id]) - 1 - (seconds + i) * 1000 - k * 500;
            VerifyOrQuit(rtt < 1000);
            (first.at[id] ? viaA : viaB) |= 1u << i;
            ++received;
        }
        printf("paired result=%u via_a=%u via_b=%u expiries=%u final=%04x\n",
               k, viaA, viaB, expiries(k) - before[k], selected(k));
    }
    VerifyOrQuit(!first.duplicates && !second.duplicates && first.count + second.count == received);
}
