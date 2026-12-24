// A host follows the first positive RIO after a manager restart. Ethernet
// next hop and a 500 ms route-install cadence are controlled inputs.
struct RioProbe
{
    Trial::Path &via;
    unsigned received = 0;
    bool attempted = false, accepted = false;

    static void Observe(const InfraIfPacketInfo &info, std::vector<uint8_t> &bytes, PacketAction &action, void *ctx)
    {
        auto &p = *static_cast<RioProbe *>(ctx);
        auto &t = p.via.trial;
        Trial::Observe(info, bytes, action, &t);
        if (info.mSrcNodeId != t.lan.GetId() || bytes.size() != t.bytes ||
            bytes[6] != 58 || bytes[40] != 128) return;
        // Never let Nexus fan this request out to the second gateway.
        action.mDrop = true;
        VerifyOrQuit(!p.attempted && bytes[7] == 64 && bytes[45] == 123 && bytes[47] == t.seq &&
                     !memcmp(bytes.data() + 8, &t.host, 16) && !memcmp(bytes.data() + 24, &t.dst, 16));
        p.attempted = true;
        p.accepted = t.Inject(p.via, bytes.data());
    }

    static void Receive(void *ctx, const Ip6::Address &source, uint16_t id, uint16_t seq)
    {
        auto &p = *static_cast<RioProbe *>(ctx);
        auto &t = p.via.trial;
        VerifyOrQuit(t.delivered && !p.received && source == t.dst && id == 123 && seq == t.seq);
        p.received = Now();
    }
};

static void FirstRio(Core &sim, Trial::Path &a, Trial::Path &b, const char *arm)
{
    const bool wait = !strcmp(arm, "installed");
    const bool alternate = !strcmp(arm, "survivor");
    const bool wake = !strcmp(arm, "wake-early") || !strcmp(arm, "wake-delayed");
    const bool delayed = !strcmp(arm, "delayed") || !strcmp(arm, "wake-delayed");
    VerifyOrQuit(wait || alternate || delayed || wake || !strcmp(arm, "early"));
    auto &t = a.trial;
    auto *ot = &a.node.GetInstance();
    RioProbe p{alternate ? b : a};
    sim.SetInfraIfImpairmentHook(RioProbe::Observe, &p);
    t.lan.mInfraIf.SetEchoReplyHandler(RioProbe::Receive, &p);
    t.sendToLan = true;
    t.seq = 1;
    t.zeroRio = 0;
    t.stopped = Now();
    a.api.routes(nullptr, nullptr);
    SuccessOrQuit(otBorderRoutingSetEnabled(ot, false));
    SuccessOrQuit(otPlatInfraIfStateChanged(ot, 1, false));
    sim.AdvanceTime(4500);
    VerifyOrQuit(t.zeroRio == 1 && t.withdrawal == t.stopped && t.Hop() == otThreadGetRloc16(&b.node.GetInstance()));
    t.stopped = t.mediumRio = 0;
    const unsigned start = Now();
    SuccessOrQuit(otBorderRoutingSetEnabled(ot, true));
    SuccessOrQuit(otPlatInfraIfStateChanged(ot, 1, true));
    unsigned installed = 0, advertised = 0;
    for (unsigned ms = 0; ms <= 12000; ++ms)
    {
        if (!advertised && t.mediumRio) advertised = t.mediumRio - start;
        // One modeled 100 Hz tick to process the wake, with no DAD
        // delay. A regular poll can still install the route first.
        if (!installed && (ms % 500 == 0 || (wake && advertised && ms == advertised + 10)))
        {
            Ip6::Prefix link, omr;
            otRoutePreference pref;
            SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(ot, &link));
            SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(ot, &omr, &pref));
            if (link.GetLength() && omr.GetLength())
            {
                VerifyOrQuit(ms && link.GetLength() == 64 && t.host.MatchesPrefix(link) && t.omr == omr);
                a.api.routes(link.mPrefix.mFields.m8, omr.mPrefix.mFields.m8);
                installed = ms;
            }
        }
        if (!t.sentAt && advertised && ms >= advertised + (delayed ? 250 : 1) && (!wait || installed))
        {
            VerifyOrQuit(t.lan.mInfraIf.HasAddress(t.host) && t.Send(p.via, true));
        }
        sim.AdvanceTime(1);
    }
    VerifyOrQuit(advertised >= 9000 && advertised < 10000 && installed >= advertised &&
                 installed - advertised < 500 && p.attempted);
    unsigned sent = t.sentAt - start;
    VerifyOrQuit(p.accepted == (alternate || sent >= installed) && t.reached == p.accepted &&
                 t.delivered == !!p.received && (!t.reached || t.selected == t.returned));
    printf("first_rio arm=%s advertised=%u installed=%u sent=%u accepted=%u peer=%u return=%c emitted=%u received=%u\n",
           arm, advertised, installed, sent, p.accepted, t.reached,
           t.returned == 0xffff ? '-' : t.returned == otThreadGetRloc16(ot) ? 'A' : 'B', t.delivered, !!p.received);
    sim.SetInfraIfImpairmentHook(nullptr);
    t.lan.mInfraIf.SetEchoReplyHandler(nullptr, nullptr);
    for (auto *path : {&a, &b}) otIp6SetReceiveCallback(&path->node.GetInstance(), nullptr, nullptr);
}
