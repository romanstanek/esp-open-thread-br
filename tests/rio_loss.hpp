#pragma once

// Nexus LAN nodes learn PIOs but have no RIO cache. Model just the
// per-advertiser deadlines a wired observer would learn. Filter at that
// observer, never on the shared LAN where the routers hear each other.
struct RioObserver {
    CableEcho &echo;
    struct Route {
        unsigned deadline = 0, observed = 0, missed = 0;
    } a{}, b{};
    bool blind = false;
    unsigned resume = 0, recovered = 0;

    CableEcho::Path *Lookup(unsigned now, bool hearB = false)
    {
        if (now < a.observed) return &echo.a;
        if (now < (hearB ? b.deadline : b.observed)) return &echo.b;
        return nullptr;
    }

    static void Packet(const InfraIfPacketInfo &info, std::vector<uint8_t> &bytes, PacketAction &action, void *ctx)
    {
        auto &t = *static_cast<RioObserver *>(ctx);
        if (bytes.size() < 56 || bytes[6] != 58) return;
        if (info.mSrcNodeId == t.echo.lan->GetId() && bytes[40] == 128) {
            action.mDrop = true;
            t.echo.Ingress(bytes);
            return;
        }
        if (bytes[40] != Ip6::Icmp6Header::kTypeRouterAdvert) return;
        const bool first = info.mSrcNodeId == t.echo.a.router.GetId();
        if (!first && info.mSrcNodeId != t.echo.b.router.GetId()) return;
        const auto &all = Ip6::Address::GetLinkLocalAllNodesMulticast();
        const auto &host = t.echo.lan->mInfraIf.GetLinkLocalAddress();
        if (memcmp(bytes.data() + 24, &all, 16) && memcmp(bytes.data() + 24, &host, 16)) return;
        Ip6::Nd::Icmp6Packet packet;
        packet.Init(bytes.data() + 40, bytes.size() - 40);
        Ip6::Nd::RouterAdvert::RxMessage ra(packet);
        VerifyOrQuit(ra.IsValid() && bytes[7] == 255);
        for (const auto &option : ra) {
            if (option.GetType() != Ip6::Nd::Option::kTypeRouteInfo) continue;
            const auto &rio = static_cast<const Ip6::Nd::RouteInfoOption &>(option);
            VerifyOrQuit(rio.IsValid());
            Ip6::Prefix prefix;
            rio.GetPrefix(prefix);
            if (prefix != original) continue;
            const unsigned now = CableEcho::Now();
            auto &route = first ? t.a : t.b;
            // Control observing every refresh must never lose either route.
            VerifyOrQuit(rio.GetRouteLifetime() == 1800 && (!route.deadline || now < route.deadline));
            route.deadline = now + 1000 * rio.GetRouteLifetime();
            if (t.blind) {
                ++route.missed;
                continue;
            }
            route.observed = route.deadline;
            if (t.resume && !t.recovered) {
                t.recovered = now;
                VerifyOrQuit(t.Lookup(now) == (first ? &t.echo.a : &t.echo.b));
            }
        }
    }
};

static void RioLoss(Core &sim, Node &a, Node &b, Node &child, const Ip6::Address &peer,
                    Node &lan, bool solicit)
{
    CableEcho echo(&lan, a, b);
    echo.Start(peer);
    RioObserver trace{echo};
    sim.SetInfraIfImpairmentHook(RioObserver::Packet, &trace);
    sim.AdvanceTime(200000);
    const unsigned start = echo.Now();
    const unsigned expired = std::max(trace.a.deadline, trace.b.deadline);
    VerifyOrQuit(start < std::min(trace.a.deadline, trace.b.deadline) && trace.Lookup(start));
    trace.blind = true;
    sim.AdvanceTime(expired - start - 1);
    VerifyOrQuit(trace.Lookup(echo.Now()));
    sim.AdvanceTime(1);
    // Both saved deadlines have now elapsed. The observer missing only
    // A still has B. Use that path to prove no mesh or forwarding outage.
    VerifyOrQuit(trace.a.missed && trace.b.missed && trace.a.deadline > expired && trace.b.deadline > expired);
    auto probe = [&](CableEcho::Path &path) {
        Ip6::Address current;
        VerifyOrQuit(Favored(a, original) && Favored(b, original) &&
                     Address(child, original, &current) == Preferred && current == peer);
        echo.a.Sync(true);
        echo.b.Sync(true);
        echo.Send(path, peer);
        sim.AdvanceTime(8000);
        VerifyOrQuit(echo.returned);
        echo.Check(echo.returned);
    };
    VerifyOrQuit(!trace.Lookup(echo.Now()) && trace.Lookup(echo.Now(), true) == &echo.b);
    probe(*trace.Lookup(echo.Now(), true));
    VerifyOrQuit(!trace.Lookup(echo.Now()));
    trace.blind = false;
    trace.resume = echo.Now();
    if (solicit) {
        const uint8_t rs[8] = {Ip6::Icmp6Header::kTypeRouterSolicit};
        lan.mInfraIf.SendIcmp6Nd(Ip6::Address::GetLinkLocalAllRoutersMulticast(), rs, sizeof(rs));
    }
    for (unsigned i = 0; !trace.recovered && i < 20000; ++i) sim.AdvanceTime(10);
    VerifyOrQuit(trace.recovered >= trace.resume);
    const unsigned delay = trace.recovered - trace.resume;
    VerifyOrQuit(delay <= (solicit ? 3000u : 195000u));
    // Both gateways may have replied within the same sampling interval.
    VerifyOrQuit(trace.Lookup(echo.Now()));
    probe(*trace.Lookup(echo.Now()));
    for (auto *node : {&a, &b}) otIp6SetReceiveCallback(&node->GetInstance(), nullptr, nullptr);
    lan.mInfraIf.SetEchoReplyHandler(nullptr, nullptr);
    sim.SetInfraIfImpairmentHook(nullptr);
    printf("rio ms expiry=%u readmit=%u outage=%u\n", expired - start, delay, trace.recovered - expired);
    printf("rio missed a=%u b=%u\n", trace.a.missed, trace.b.missed);
    puts(solicit ? "PASS  solicited recovery after missed RIO refreshes" :
                   "PASS  passive recovery after missed RIO refreshes");
}
