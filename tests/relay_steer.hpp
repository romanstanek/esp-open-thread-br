// Sample Network Data independently on the relay leader, the departing
// gateway, its replacement and the peer. A bit records low preference.
enum class Steer { Off, Equal, Leader, Retry, Worker, Qualified, All, Settled, Timed };

class RelaySteering
{
public:
    RelayNeighbor neighbor;
    RelaySteering(Node &relay, Node &lost, Node &live, Node &peer, bool manager)
        : nodes{&relay, &lost, &live, &peer}, managed(manager)
    {
        SuccessOrQuit(prefix.FromString("fc00::/7"));
    }

    template <typename Lookup> unsigned Prepare(Core &sim, Steer plan, unsigned waitMs, Lookup next)
    {
        if (plan == Steer::Off) return 0;
        VerifyOrQuit(Sample("start", 0, next()) == 0);
        if (plan != Steer::Equal)
        {
            if (managed) otBorderRoutingSetRoutePreference(&nodes[1]->GetInstance(), OT_ROUTE_PREFERENCE_LOW);
            else PublishRoute(*nodes[1], NetworkData::kRoutePreferenceLow);
        }
        unsigned elapsed = 0;
        unsigned required = (plan == Steer::Leader || plan == Steer::Retry || plan == Steer::Worker || plan == Steer::Qualified) ? kLeader : kAll;
        for (;;)
        {
            unsigned mask = Sample(nullptr, elapsed, next());
            if (plan == Steer::Equal || plan == Steer::Timed)
            {
                if (elapsed == waitMs) break;
            }
            else if ((mask & required) == required) break;
            VerifyOrQuit(elapsed < 30000);
            sim.AdvanceTime(1);
            ++elapsed;
        }
        if (plan == Steer::Settled)
        {
            sim.AdvanceTime(1000);
            elapsed += 1000;
        }
        Sample("cut", elapsed, next());
        return elapsed;
    }

    template <typename Lookup> void Rollback(Core &sim, Steer plan, unsigned start, Lookup next)
    {
        if (plan == Steer::Off) return;
        if (plan == Steer::Qualified)
        {
            neighbor.Restore(sim, *nodes[1], nodes, prefix);
            return;
        }
        struct lab_route_repair repair{};
        auto due = [&](unsigned ms) {
            return lab_route_repair_due(&repair, &nodes[1]->GetInstance(), 1, ms);
        };
        // Sample the local preference before rollback and every 500 ms
        // afterwards. Worker qualification is exercised in tests/infra.c.
        if (plan == Steer::Worker) VerifyOrQuit(!due(start));
        if (plan != Steer::Equal)
        {
            if (managed) otBorderRoutingClearRoutePreference(&nodes[1]->GetInstance());
            else PublishRoute(*nodes[1], NetworkData::kRoutePreferenceMedium);
        }
        unsigned delay = 0;
        bool retried = false;
        while (unsigned mask = Sample(nullptr, start + delay, next()))
        {
            if (delay == (managed ? 360000u : 180000u)) break;
            if ((plan == Steer::Retry && delay >= 1000 && (mask & kDeparting) && !retried) ||
                (plan == Steer::Worker && delay % 500 == 0 && due(start + delay)))
            {
                // The local route is already medium. Re-register only on observed disagreement.
                VerifyOrQuit(!retried);
                Sample("retry", start + delay, next());
                SuccessOrQuit(otBorderRouterRegister(&nodes[1]->GetInstance()));
                retried = true;
            }
            sim.AdvanceTime(100);
            delay += 100;
        }
        unsigned finalMask = Sample("rollback", start + delay, next());
        if (!finalMask)
        {
            sim.AdvanceTime(30000);
            VerifyOrQuit(Sample("recheck", start + delay + 30000, next()) == 0);
        }
    }

    unsigned Sample(const char *stage, unsigned elapsed, uint16_t selected)
    {
        NetworkData::Iterator it = NetworkData::kIteratorInit;
        NetworkData::ExternalRouteConfig local;
        SuccessOrQuit(nodes[1]->Get<NetworkData::Local>().GetNext(it, local));
        VerifyOrQuit(local.GetPrefix() == prefix);
        unsigned mask = 0;
        unsigned versions[4];
        for (unsigned i = 0; i < 4; ++i)
        {
            Node &node = *nodes[i];
            versions[i] = node.Get<NetworkData::Leader>().GetVersion(NetworkData::kFullSet);
            Route route = PeerRoute(node, nodes[1]->Get<Mle::Mle>().GetRloc16(), prefix);
            VerifyOrQuit(route != Route::Absent);
            VerifyOrQuit(PeerRoute(node, nodes[2]->Get<Mle::Mle>().GetRloc16(), prefix) == Route::Medium);
            if (route == Route::Low) mask |= 1u << i;
        }
        if (stage || mask != previous)
            printf("steering stage=%s ms=%u low=%u local=%d versions=%u,%u,%u,%u selected=%04x\n",
                   stage ? stage : "change", elapsed, mask, local.mPreference, versions[0], versions[1], versions[2], versions[3], selected);
        previous = mask;
        return mask;
    }

private:
    enum : unsigned { kLeader = 1, kDeparting = 2, kAll = 15 };
    Node *nodes[4];
    bool managed;
    Ip6::Prefix prefix;
    unsigned previous = 0;
};
