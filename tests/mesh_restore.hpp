// Nexus only. Keep the normal address on B while a temporary, more
// specific route exercises A in both directions from a second address.
#include <openthread/border_router.h>

struct ReturnWire
{
    Trial *active = nullptr;
    bool drop = false;
    unsigned emitted = 0, received = 0;

    static void Packet(const InfraIfPacketInfo &info, std::vector<uint8_t> &bytes, PacketAction &action, void *ctx)
    {
        if (bytes.size() != 1280 || bytes[6] != 58 || bytes[40] != 129) return;
        auto &wire = *static_cast<ReturnWire *>(ctx);
        auto *t = wire.active;
        VerifyOrQuit(t && t->delivered && !wire.emitted && info.mDstNodeId == t->lan.GetId() &&
                     info.mSrcNodeId == (t->returned == otThreadGetRloc16(&t->old.GetInstance()) ?
                                         t->old.GetId() : t->live.GetId()) &&
                     !memcmp(bytes.data() + 24, &t->host, 16) && bytes[47] == t->seq);
        wire.emitted = Now();
        action.mDrop = wire.drop;
    }

    static void Receipt(void *ctx, const Ip6::Address &src, uint16_t id, uint16_t seq)
    {
        auto &wire = *static_cast<ReturnWire *>(ctx);
        VerifyOrQuit(wire.active && wire.emitted && !wire.received && id == 123 &&
                     src == wire.active->dst && seq == wire.active->seq);
        wire.received = Now();
    }
};

static void MeshRestore(Core &sim, Trial::Path *left, Trial::Path *right, unsigned &seq,
                        const char *fault, bool verified, bool xFirst)
{
    const bool delayed = !strcmp(fault, "delayed"), partial = !strcmp(fault, "partial");
    const bool shared = !strcmp(fault, "shared"), relapse = !strcmp(fault, "relapse");
    const bool ordinary = !strcmp(fault, "ordinary");
    VerifyOrQuit(delayed || partial || shared || relapse || ordinary || !strcmp(fault, "clear"));
    auto &x = left[0].trial;
    auto &lan = x.lan.mInfraIf;
    auto *a = &x.old.GetInstance(), *b = &x.live.GetInstance();
    const auto ra = otThreadGetRloc16(a), rb = otThreadGetRloc16(b);
    const auto host = x.host;
    auto alias = host;
    alias.mFields.m8[15] ^= 1;
    VerifyOrQuit(!lan.HasAddress(alias) && lan.HasAddress(host));
    lan.AddAddress(alias);
    otExternalRouteConfig route{};
    route.mPrefix.mPrefix = alias;
    route.mPrefix.mLength = 128;
    route.mPreference = OT_ROUTE_PREFERENCE_MED;
    route.mStable = true;
    SuccessOrQuit(otBorderRouterAddRoute(a, &route));
    SuccessOrQuit(otBorderRouterRegister(a));
    auto selected = [&](const Ip6::Address &address, uint16_t expected) {
        bool ok = true;
        for (unsigned i : {0u, 1u})
        {
            Trial &t = left[i].trial;
            t.host = address;
            if (t.Hop() != expected) ok = false;
            t.host = host;
        }
        return ok;
    };
    auto published = [&](Node &node) {
        NetworkData::Iterator it = NetworkData::kIteratorInit;
        NetworkData::ExternalRouteConfig entry;
        while (node.Get<NetworkData::Leader>().GetNext(it, ra, entry) == kErrorNone)
            if (entry.GetPrefix().GetLength() == 128 && alias.MatchesPrefix(entry.GetPrefix())) return true;
        return false;
    };
    unsigned wait = 0;
    while (!selected(alias, ra))
    {
        VerifyOrQuit(selected(host, rb) && wait < 30000);
        sim.AdvanceTime(100);
        wait += 100;
    }
    VerifyOrQuit(selected(host, rb) && published(x.peer) && published(left[1].trial.peer));
    ReturnWire wire;
    lan.SetEchoReplyHandler(ReturnWire::Receipt, &wire);
    sim.SetInfraIfImpairmentHook(ReturnWire::Packet, &wire);
    bool primary = false;
    unsigned streak = 0;
    for (unsigned round = 0; round < 9; ++round)
    {
        MeshPing ping;
        ping.Start(x.live, x.old);
        unsigned normal = 0, test = 0, last = 0;
        for (unsigned slot = 0; slot < 4; ++slot)
        {
            const unsigned index = (slot % 2) ^ !xFirst;
            const bool check = slot >= 2;
            Trial &t = left[index].trial;
            t.host = check ? alias : host;
            t.seq = ++seq;
            t.sendToLan = true;
            const bool viaA = check || primary;
            const bool impaired = ((delayed || shared || (partial && index == 0)) && round < 3) ||
                                  (relapse && round >= 2 && round < 5) || (ordinary && !check && round < 5);
            wire = {&t, impaired && (viaA || shared)};
            otIp6SetReceiveCallback(a, Trial::Reply, &left[index]);
            otIp6SetReceiveCallback(b, Trial::Reply, &right[index]);
            VerifyOrQuit(t.Send(check ? left[index] : right[index]));
            sim.AdvanceTime(500);
            VerifyOrQuit(t.reached && t.selected == (viaA ? ra : rb) && t.returned == t.selected &&
                         t.delivered && wire.emitted && !!wire.received == !wire.drop);
            if (wire.received)
            {
                (check ? test : normal) |= 1u << index;
                if (!check) last = slot * 500 + wire.received - t.sentAt;
            }
            t.history->push_back(t);
            t.seq = 256;
            t.host = host;
            t.sendToLan = false;
            wire.active = nullptr;
        }
        ping.Check();
        streak = test == 3 ? streak + 1 : 0;
        const bool next = verified ? (primary ? normal == 3 && test == 3 : streak >= 2) : ping.received;
        printf("restore_round %u %u %u %u %u %u\n", round, unsigned(primary), normal, test, unsigned(next), last);
        if (next != primary)
        {
            primary = next;
            otBorderRoutingSetRoutePreference(b, primary ? OT_ROUTE_PREFERENCE_LOW : OT_ROUTE_PREFERENCE_HIGH);
            streak = 0;
        }
    }
    VerifyOrQuit(primary && selected(host, ra));
    sim.SetInfraIfImpairmentHook(nullptr);
    lan.SetEchoReplyHandler(nullptr, nullptr);
    SuccessOrQuit(otBorderRouterRemoveRoute(a, &route.mPrefix));
    SuccessOrQuit(otBorderRouterRegister(a));
    sim.AdvanceTime(30000);
    for (Node *node : {&x.old, &x.live, &x.peer, &left[1].trial.peer}) VerifyOrQuit(!published(*node));
    lan.RemoveAddress(alias);
    VerifyOrQuit(!lan.HasAddress(alias) && lan.HasAddress(host));
    printf("restore_end %u %u\n", seq, wait);
}
