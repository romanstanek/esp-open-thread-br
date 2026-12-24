// Real routing managers with a common OMR to isolate external route preference.
static void StartRelayManagers(Core &sim, Node &a, Node &b, Node &peer, Node &lan,
                               Ip6::Address &src, Ip6::Address &dst)
{
    Ip6::Prefix omr, link;
    SuccessOrQuit(omr.FromString("fd11:1234::/64"));
    for (auto *ot : {&a.GetInstance(), &b.GetInstance()})
    {
        SuccessOrQuit(otBorderRoutingInit(ot, 1, true));
        SuccessOrQuit(otBorderRoutingSetOmrConfig(ot, OT_BORDER_ROUTING_OMR_CONFIG_CUSTOM, &omr, OT_ROUTE_PREFERENCE_LOW));
        SuccessOrQuit(otBorderRoutingSetEnabled(ot, true));
        sim.AdvanceTime(60000);
    }
    SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(&a.GetInstance(), &link));
    for (auto *ot : {&a.GetInstance(), &b.GetInstance()})
    {
        Ip6::Prefix favored;
        otRoutePreference preference;
        SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(ot, &favored, &preference));
        VerifyOrQuit(favored == omr && preference == OT_ROUTE_PREFERENCE_LOW);
        SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(ot, &favored));
        VerifyOrQuit(favored == link);
    }
    const auto *host = lan.mInfraIf.FindAddress(link);
    VerifyOrQuit(host);
    src = *host;
    unsigned count = 0;
    for (auto *ip = otIp6GetUnicastAddresses(&peer.GetInstance()); ip; ip = ip->mNext)
    {
        if (!AsCoreType(&ip->mAddress).MatchesPrefix(omr)) continue;
        VerifyOrQuit(ip->mAddressOrigin == OT_ADDRESS_ORIGIN_SLAAC && ip->mPreferred && ip->mValid);
        dst = AsCoreType(&ip->mAddress);
        ++count;
    }
    VerifyOrQuit(count == 1);
}

struct RelayEgress
{
    const Ip6::Address &host, &peer;
    uint16_t &reply;
    Core *clock = nullptr;
    uint32_t received = 0;

    static void Receive(otMessage *msg, void *ctx)
    {
        auto &path = *static_cast<RelayEgress *>(ctx);
        uint8_t data[48];
        if (otMessageGetLength(msg) == sizeof(data) && otMessageRead(msg, 0, data, sizeof(data)) == sizeof(data) &&
            data[6] == Ip6::kProtoIcmp6 && data[40] == Ip6::Icmp6Header::kTypeEchoReply)
        {
            VerifyOrQuit(otMessageGetOrigin(msg) == OT_MESSAGE_ORIGIN_THREAD_NETIF &&
                         !memcmp(data + 8, path.peer.mFields.m8, 16) && !memcmp(data + 24, path.host.mFields.m8, 16));
            VerifyOrQuit(!path.reply && !data[44] && data[45]);
            path.reply = data[45];
            if (path.clock) path.received = path.clock->GetNow().GetValue();
        }
        otMessageFree(msg);
    }
};
