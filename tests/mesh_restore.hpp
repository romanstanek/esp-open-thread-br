// Nexus only. Keep the normal address on B while a temporary, more
// specific route exercises A in both directions from a second address.
#include <openthread/border_router.h>

struct ReturnWire
{
    Trial *active = nullptr;
    struct Frame
    {
        Ip6::Address src;
        uint64_t sent = 0, emitted = 0, received = 0;
        unsigned targetUs = 0;
        bool drop = false;
    };
    // Sequence 29 through 64. A delayed receipt can cross both slot
    // and round boundaries after the Trial object has been reused.
    Frame frames[65]{};

    static uint64_t Clock() { return Core::Get().GetNowMicro64(); }

    static void Packet(const InfraIfPacketInfo &info, std::vector<uint8_t> &bytes, PacketAction &action, void *ctx)
    {
        if (bytes.size() != 1280 || bytes[6] != 58 || bytes[40] != 129) return;
        auto &wire = *static_cast<ReturnWire *>(ctx);
        auto *t = wire.active;
        VerifyOrQuit(t && t->delivered && t->seq < 65 && info.mDstNodeId == t->lan.GetId() &&
                     info.mSrcNodeId == (t->returned == otThreadGetRloc16(&t->old.GetInstance()) ?
                                         t->old.GetId() : t->live.GetId()) &&
                     !memcmp(bytes.data() + 24, &t->host, 16) && bytes[47] == t->seq);
        auto &f = wire.frames[t->seq];
        VerifyOrQuit(!f.emitted && f.sent);
        f.emitted = Clock();
        action.mDrop = f.drop;
        if (f.targetUs)
        {
            VerifyOrQuit(!f.drop && f.sent + f.targetUs > f.emitted);
            action.mDelayUs = f.sent + f.targetUs - f.emitted;
        }
    }

    static void Receipt(void *ctx, const Ip6::Address &src, uint16_t id, uint16_t seq)
    {
        auto &wire = *static_cast<ReturnWire *>(ctx);
        VerifyOrQuit(id == 123 && seq < 65);
        auto &f = wire.frames[seq];
        VerifyOrQuit(f.emitted && !f.received && !f.drop && src == f.src);
        f.received = Clock();
        if (f.targetUs) VerifyOrQuit(f.received - f.sent == f.targetUs);
    }
};

static void MeshRestore(Core &sim, Trial::Path *left, Trial::Path *right, unsigned &seq,
                        const char *fault, const char *policy, bool xFirst)
{
    const bool receipts = !strcmp(policy, "receipts");
    const bool verified = receipts || !strcmp(policy, "verified");
    struct Timing { const char *name; unsigned slot, us; bool dropNext = false; };
    const Timing timings[] = {
        {"first", 0, 1472874}, {"second", 1, 1372626}, {"test", 2, 1077251},
        {"stale", 2, 2100000, true}, {"missing", 1, 0}, {"before", 1, 499999}, {"at", 1, 500000}, {"after", 1, 500001},
        {"close-before", 1, 1499999}, {"close-at", 1, 1500000}, {"close-after", 1, 1500001},
        {"mixed", 1, 1372626}, {"mixed", 3, 0},
        {"reverse", 0, 1472874}, {"reverse", 1, 750000},
        {"tie", 0, 2000000}, {"tie", 1, 1500000}, {"tie", 2, 1000000},
        {"spill", 0, 2000000}, {"spill", 1, 1500000}, {"spill", 2, 1000001, true},
    };
    const Timing *slots[4]{};
    bool timing = false;
    for (const auto &entry : timings)
        if (!strcmp(fault, entry.name))
        {
            VerifyOrQuit(entry.slot < 4 && !slots[entry.slot]);
            slots[entry.slot] = &entry;
            timing = true;
        }
    const bool delayed = !strcmp(fault, "delayed"), partial = !strcmp(fault, "partial");
    const bool shared = !strcmp(fault, "shared"), relapse = !strcmp(fault, "relapse");
    const bool ordinary = !strcmp(fault, "ordinary");
    VerifyOrQuit(timing || delayed || partial || shared || relapse || ordinary || !strcmp(fault, "clear"));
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
    const unsigned first = seq + 1;
    unsigned streak = 0;
    for (unsigned round = 0; round < 9; ++round)
    {
        MeshPing ping;
        ping.Start(x.live, x.old);
        unsigned normal = 0, test = 0;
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
            wire.active = &t;
            VerifyOrQuit(seq < 65);
            auto &frame = wire.frames[seq];
            frame.src = t.dst;
            frame.sent = ReturnWire::Clock();
            const auto *target = slots[slot];
            frame.drop = (impaired && (viaA || shared)) || (round == 3 && target && target->dropNext);
            if (target && round == 2)
            {
                frame.targetUs = target->us;
                frame.drop = !target->us;
            }
            otIp6SetReceiveCallback(a, Trial::Reply, &left[index]);
            otIp6SetReceiveCallback(b, Trial::Reply, &right[index]);
            VerifyOrQuit(t.Send(check ? left[index] : right[index]));
            sim.AdvanceTime(500);
            VerifyOrQuit(t.reached && t.selected == (viaA ? ra : rb) && t.returned == t.selected &&
                         t.delivered && frame.emitted);
            VerifyOrQuit(!!frame.received == (!frame.drop && frame.targetUs <= 500000));
            if (frame.received) (check ? test : normal) |= 1u << index;
            t.history->push_back(t);
            t.seq = 256;
            t.host = host;
            t.sendToLan = false;
            wire.active = nullptr;
        }
        ping.Check();
        if (timing && round == 2)
        {
            unsigned arrived = 0;
            for (unsigned slot = 0; slot < 4; ++slot)
                if (wire.frames[seq - 3 + slot].received) arrived |= 1u << slot;
            printf("decision %u %u %u %u\n", normal, test, arrived, unsigned(primary));
        }
        // Revisit only this round. Never credit an earlier sequence
        // to the same peer's next request.
        unsigned last = 0;
        for (unsigned slot = 0; slot < 4; ++slot)
        {
            const auto &frame = wire.frames[seq - 3 + slot];
            if (!frame.received || (!receipts && frame.received - frame.sent > 500000)) continue;
            const unsigned mask = 1u << ((slot % 2) ^ !xFirst);
            if (receipts) (slot < 2 ? normal : test) |= mask;
            if (slot < 2)
            {
                const unsigned arrived = slot * 500 + (frame.received - frame.sent) / 1000;
                if (arrived > last) last = arrived;
            }
        }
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
    for (unsigned number = first; number <= seq; ++number)
    {
        const auto &frame = wire.frames[number];
        VerifyOrQuit(frame.emitted && !!frame.received == !frame.drop);
        if (number >= first + 8 && number < first + 12 && slots[number - first - 8])
            printf("timed %u %u\n", number, frame.received ? unsigned(frame.received - frame.sent) : 0);
    }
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
