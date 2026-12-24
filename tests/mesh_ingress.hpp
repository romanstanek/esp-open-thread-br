// Nexus LAN hosts learn PIOs only. Model a sticky choice between two
// equal RIOs and a controlled time at which A becomes unreachable.
struct CutIngress
{
    Trial &path;
    unsigned fallbackUs, delay;
    uint64_t cutUs = 0;
    bool oneHz = false, latePhase = false, singlePeer = false;
    unsigned gapSeq = 0;
    bool keepGap = false;
    uint64_t expires[2]{};
    Trial::Path *via = nullptr;
    bool emitted = false, selected = false, admitted = false;
    unsigned measuredUs = 0;

    static void Observe(const InfraIfPacketInfo &info, std::vector<uint8_t> &bytes, PacketAction &action, void *ctx)
    {
        auto &h = *static_cast<CutIngress *>(ctx);
        Trial &t = h.path;
        if (bytes.size() < 48 || bytes[6] != 58) return;
        if (info.mSrcNodeId == t.lan.GetId() && bytes[40] == 128)
        {
            VerifyOrQuit(h.via && !h.emitted);
            auto &current = h.via->trial;
            VerifyOrQuit(current.seq >= 5 && current.seq <= 40 && bytes[47] == current.seq &&
                         current.sentUs == ReturnWire::Clock() && bytes.size() == current.bytes);
            for (auto deadline : h.expires) VerifyOrQuit(deadline > current.sentUs);
            h.emitted = true;
            VerifyOrQuit(h.cutUs && current.sentUs >= h.cutUs);
            h.selected = current.sentUs - h.cutUs >= h.fallbackUs;
            // Off-link packets are broadcast in Nexus. A is unpowered.
            // A single request can also be lost on the LAN after fallback.
            // Keep the actual host selection distinct from B's admission.
            if (current.seq == h.gapSeq) VerifyOrQuit(h.selected);
            if (!h.selected || current.seq == h.gapSeq) action.mDrop = true;
            else action.mDelayUs = h.delay;
            return;
        }
        if (bytes[40] != Ip6::Icmp6Header::kTypeRouterAdvert) return;
        const bool old = info.mSrcNodeId == t.old.GetId();
        if (!old && info.mSrcNodeId != t.live.GetId()) return;
        const auto &all = Ip6::Address::GetLinkLocalAllNodesMulticast();
        const auto &host = t.lan.mInfraIf.GetLinkLocalAddress();
        if (memcmp(bytes.data() + 24, &all, 16) && memcmp(bytes.data() + 24, &host, 16)) return;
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
            VerifyOrQuit(rio.GetPreference() == NetworkData::kRoutePreferenceMedium &&
                         rio.GetRouteLifetime() == 1800);
            h.expires[old ? 0 : 1] = ReturnWire::Clock() + 1000000ULL * rio.GetRouteLifetime();
        }
    }

    static bool Receive(Instance &instance, Message &message, void *ctx)
    {
        auto &h = *static_cast<CutIngress *>(ctx);
        uint8_t packet[1280];
        const auto len = message.GetLength();
        if (len < 48 || len > sizeof(packet)) return false;
        SuccessOrQuit(message.Read(0, packet, len));
        if (packet[6] != 58 || packet[40] != 128 || memcmp(packet + 8, &h.path.host, 16)) return false;
        // Consume every copy, admitting exactly one at the selected gateway.
        if (&instance != &h.path.live.GetInstance()) return true;
        VerifyOrQuit(h.via && h.emitted && h.selected && !h.admitted);
        auto &t = h.via->trial;
        VerifyOrQuit(len == t.bytes && packet[7] == 64 && packet[44] == 0 && packet[45] == 123 &&
                     packet[46] == 0 && packet[47] == t.seq && !memcmp(packet + 24, &t.dst, 16));
        const auto elapsed = ReturnWire::Clock() - t.sentUs;
        VerifyOrQuit(elapsed == h.delay);
        h.measuredUs = unsigned(elapsed);
        h.admitted = t.Inject(*h.via, packet);
        return true;
    }
};
