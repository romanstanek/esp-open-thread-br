// Record A's first positive shared-OMR advertisement after each restart.
// A wake requests a normal qualification sample, never route installation.
struct ManagerScan
{
    Node &gateway;
    Gateway &live;
    unsigned start;
    bool wake;
    unsigned restarted = 0, due = 0;
    bool advertised = false;

    static void Observe(const InfraIfPacketInfo &info, std::vector<uint8_t> &bytes, PacketAction &, void *ctx)
    {
        auto &s = *static_cast<ManagerScan *>(ctx);
        if (!s.restarted || s.advertised || info.mSrcNodeId != s.gateway.GetId() ||
            bytes.size() < 48 || bytes[6] != 58 || bytes[40] != Ip6::Icmp6Header::kTypeRouterAdvert) return;
        Ip6::Nd::Icmp6Packet packet;
        packet.Init(bytes.data() + 40, bytes.size() - 40);
        Ip6::Nd::RouterAdvert::RxMessage ra(packet);
        VerifyOrQuit(ra.IsValid() && bytes[7] == 255);
        unsigned matches = 0;
        for (const auto &option : ra)
        {
            if (option.GetType() != Ip6::Nd::Option::kTypeRouteInfo) continue;
            const auto &rio = static_cast<const Ip6::Nd::RouteInfoOption &>(option);
            VerifyOrQuit(rio.IsValid());
            Ip6::Prefix prefix;
            rio.GetPrefix(prefix);
            if (prefix == s.live.omr && rio.GetRouteLifetime()) ++matches;
        }
        if (matches != 1) return;
        s.advertised = true;
        const unsigned ms = Now() - s.start;
        printf("scan_rio ms=%u\n", ms);
        if (s.wake) s.due = ms + 10;
    }

    void Sample(unsigned ms, bool wasRunning, bool running, bool installed)
    {
        if (wasRunning != running)
        {
            restarted = running ? ms : 0;
            advertised = false;
            due = 0;
        }
        if (!restarted) return;
        Ip6::Prefix link, omr;
        otRoutePreference pref;
        auto *ot = &gateway.GetInstance();
        const bool onLink = otBorderRoutingGetFavoredOnLinkPrefix(ot, &link) == OT_ERROR_NONE && link == live.link;
        const bool mesh = otBorderRoutingGetFavoredOmrPrefix(ot, &omr, &pref) == OT_ERROR_NONE && omr == live.omr;
        VerifyOrQuit(installed == (onLink && mesh));
        printf("scan_sample ms=%u link=%d omr=%d\n", ms, onLink, mesh);
        if (installed)
        {
            restarted = 0;
            due = 0;
        }
    }
};
