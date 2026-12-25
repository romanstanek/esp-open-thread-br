// Exercise the peer's Thread return path independently of host gateway selection.
#include <openthread/border_router.h>
#include <openthread/border_routing.h>
#include <openthread/link.h>
#include <openthread/trel.h>
#include <openthread/platform/infra_if.h>
#include "../main/route_repair.h"
#include <openthread/thread.h>
#include <openthread/thread_ftd.h>
#include "platform/nexus_core.hpp"
#include "platform/nexus_node.hpp"
#include "thread/network_data_local.hpp"
#include "thread/network_data_notifier.hpp"
#include "thread/neighbor_table.hpp"
#include "thread/router_table.hpp"

#ifdef OPENBR_WEIGHT_WIRE
#include "weight_wire.h"
#endif
#include "../main/election_neighbor.h"

namespace ot {
namespace Nexus {

#include "weight_queries.hpp"
#ifdef OPENBR_WEIGHT_WIRE
#include "weight_ingress.hpp"
#endif
#ifdef OPENBR_WEIGHT_POLICY
#include "weight_policy.hpp"
#endif

#ifdef OPENBR_WEIGHT_RECOVERY
extern "C" void WeightTrialGateway(NetworkData::Notifier *owner, uint16_t leader);
#endif

static void PublishRoute(Node &node, int8_t preference)
{
    NetworkData::ExternalRouteConfig route;
    route.Clear();
    SuccessOrQuit(route.GetPrefix().FromString("fc00::/7"));
    route.mStable = true;
    route.mPreference = preference;
    SuccessOrQuit(node.Get<NetworkData::Local>().AddHasRoutePrefix(route));
    node.Get<NetworkData::Notifier>().HandleServerDataUpdated();
}

static void Publish(Node &node)
{
    NetworkData::OnMeshPrefixConfig mesh;
    mesh.Clear();
    SuccessOrQuit(mesh.GetPrefix().FromString("fd01::/64"));
    mesh.mStable = mesh.mOnMesh = mesh.mPreferred = mesh.mSlaac = true;
    mesh.mPreference = NetworkData::kRoutePreferenceLow;
    SuccessOrQuit(node.Get<NetworkData::Local>().AddOnMeshPrefix(mesh));

    PublishRoute(node, NetworkData::kRoutePreferenceMedium);
}

static void Address(Node &node, const char *text, Ip6::Address &address)
{
    otNetifAddress entry{};
    SuccessOrQuit(address.FromString(text));
    entry.mAddress = address;
    entry.mPrefixLength = 64;
    entry.mPreferred = entry.mValid = true;
    SuccessOrQuit(otIp6AddUnicastAddress(&node.GetInstance(), &entry));
}

static void Reply(void *context, otMessage *, const otMessageInfo *, const otIcmp6Header *header)
{
    const auto &icmp = *AsCoreTypePtr(header);
    if (icmp.GetType() == Ip6::Icmp6Header::kTypeEchoReply)
        *static_cast<uint16_t *>(context) = icmp.GetId();
}

enum class Loss
{
    Alternate, Preferred, WithdrawImmediate, WithdrawConfirmed, Demote, LoseReplacement, LoseLeader, WeightedLeader
};

// Route selection can change after MAC failures while both routes are still
// published. Check the peer's own Network Data to distinguish that case.
enum class Route { Absent, Low, Medium };
static Route PeerRoute(Node &node, uint16_t rloc, const Ip6::Prefix &prefix)
{
    NetworkData::Iterator it = NetworkData::kIteratorInit;
    NetworkData::ExternalRouteConfig route;
    while (node.Get<NetworkData::Leader>().GetNext(it, rloc, route) == kErrorNone)
    {
        if (route.GetPrefix() == prefix)
        {
            if (route.mPreference == NetworkData::kRoutePreferenceLow)
                return Route::Low;
            VerifyOrQuit(route.mPreference == NetworkData::kRoutePreferenceMedium);
            return Route::Medium;
        }
    }
    return Route::Absent;
}

static void Run(Loss loss, uint32_t interval, uint32_t idleMs = 0)
{
    Core sim;
    Node &a = sim.CreateNode();
    Node &b = sim.CreateNode();
    Node &peer = sim.CreateNode();
    sim.AdvanceTime(0);
#ifdef OPENBR_WEIGHT_POLICY
    if (loss == Loss::WeightedLeader)
    {
        // Same startup sequence as Node::Form with the lab network name.
        MeshCoP::Dataset::Info info;
        SuccessOrQuit(info.GenerateRandom(a));
        SuccessOrQuit(info.Update<MeshCoP::Dataset::kNetworkName>().Set(LAB_NAME));
        a.Get<MeshCoP::ActiveDatasetManager>().SaveLocal(info);
        a.Get<ThreadNetif>().Up();
        SuccessOrQuit(a.Get<Mle::Mle>().Start());
    }
    else
#endif
    {
        a.Form();
    }
    sim.AdvanceTime(13000);
    b.Join(a);
    peer.Join(a);
    sim.AdvanceTime(200000);
    VerifyOrQuit(b.Get<Mle::Mle>().IsRouter() && peer.Get<Mle::Mle>().IsRouter());
    const bool weighted = loss == Loss::WeightedLeader;
    const bool leaderLoss = weighted || loss == Loss::LoseLeader;
    if (leaderLoss)
    {
        // Publish the nonleader first so it wins the initial equal-cost tie.
        Publish(b);
        sim.AdvanceTime(10000);
        Publish(a);
    }
    else
    {
        Publish(a);
        Publish(b);
    }
#ifdef OPENBR_WEIGHT_POLICY
    WeightPolicy policy;
    if (weighted)
    {
        policy.Start(b);
        for (unsigned i = 0; i < 20; ++i)
        {
            policy.Poll();
            sim.AdvanceTime(500);
        }
        policy.Poll();
        VerifyOrQuit(policy.partition.qualified_router);
    }
    else
#endif
    {
        sim.AdvanceTime(10000);
    }

    Ip6::Address src, dst;
    Address(peer, "fd01::1234", dst);
    SuccessOrQuit(src.FromString("fd02::5678"));
    auto next = [&]() {
        uint16_t hop;
        SuccessOrQuit(peer.Get<NetworkData::Leader>().RouteLookup(dst, src, hop));
        return hop;
    };
    uint16_t old = next();
    VerifyOrQuit(old == a.Get<Mle::Mle>().GetRloc16() || old == b.Get<Mle::Mle>().GetRloc16());
    bool preferA = old == a.Get<Mle::Mle>().GetRloc16();
    bool loseReplacement = loss == Loss::LoseReplacement || leaderLoss;
    bool loseA = (loss == Loss::Alternate || loseReplacement) ? !preferA : preferA;
    Node &lost = loseA ? a : b;
    Node &live = loseA ? b : a;
    uint16_t survivor = live.Get<Mle::Mle>().GetRloc16();
    // Stand in for the wired host at the surviving router. Requests always
    // enter through this node, even while the peer chooses the old route.
    Address(live, "fd02::5678", src);
    uint16_t reply = 0;
    Ip6::Icmp::Handler handler(Reply, &reply);
    SuccessOrQuit(live.Get<Ip6::Icmp>().RegisterHandler(handler));
    Ip6::Prefix prefix;
    SuccessOrQuit(prefix.FromString("fc00::/7"));
    auto route = [&](uint16_t rloc) { return PeerRoute(peer, rloc, prefix); };
    auto expiries = [&]() { return otLinkGetCounters(&peer.GetInstance())->mTxDirectMaxRetryExpiry; };
    VerifyOrQuit(route(a.Get<Mle::Mle>().GetRloc16()) == Route::Medium);
    VerifyOrQuit(route(b.Get<Mle::Mle>().GetRloc16()) == Route::Medium);
    uint16_t failed = lost.Get<Mle::Mle>().GetRloc16();
    uint16_t target = loseReplacement ? failed : survivor;
    uint32_t elapsed = 0;
    const char *action = "none";
#ifdef OPENBR_WEIGHT_RECOVERY
    if (weighted)
        WeightTrialGateway(&live.Get<NetworkData::Notifier>(), failed);
#endif
    if (loss == Loss::Demote || loseReplacement)
    {
        action = loseReplacement ? "lose-replacement" : "demote";
        PublishRoute(loseReplacement ? live : lost, NetworkData::kRoutePreferenceLow);
    }
    else if (loss == Loss::WithdrawImmediate || loss == Loss::WithdrawConfirmed)
    {
        action = loss == Loss::WithdrawConfirmed ? "withdraw-confirmed" : "withdraw-immediate";
        SuccessOrQuit(lost.Get<NetworkData::Local>().RemoveHasRoutePrefix(prefix));
        lost.Get<NetworkData::Notifier>().HandleServerDataUpdated();
    }
    VerifyOrQuit(route(old) == Route::Medium && next() == old);
    if (loss == Loss::WithdrawConfirmed || loss == Loss::Demote || loseReplacement)
    {
        Route expected = loss == Loss::WithdrawConfirmed ? Route::Absent : Route::Low;
        // Sample in simulated milliseconds. The timeout bounds the test,
        // not the time a deployed router should wait before shutdown.
        while (elapsed < 10000 && (route(old) != expected || next() != target))
        {
            sim.AdvanceTime(1);
            ++elapsed;
        }
        VerifyOrQuit(route(old) == expected && next() == target);
        VerifyOrQuit(route(target) == Route::Medium);
    }
    if (loss == Loss::Demote)
    {
        uint32_t previous = expiries();
        live.SendEchoRequest(dst, 100, 0, 64, &src);
        sim.AdvanceTime(interval);
        VerifyOrQuit(reply == 100 && expiries() == previous && next() == survivor);
        VerifyOrQuit(route(old) == Route::Low && route(survivor) == Route::Medium);
        printf("pre_shutdown_reply=%u old_pref=low survivor_pref=medium\n", reply);
    }
    printf("lost=%04x survivor=%04x interval_ms=%u action=%s convergence_wait_ms=%u\n",
           lost.Get<Mle::Mle>().GetRloc16(), survivor, interval, action, elapsed);
    if (loseReplacement)
    {
        VerifyOrQuit(lost.Get<Mle::Mle>().IsLeader() == leaderLoss);
        VerifyOrQuit(live.Get<Mle::Mle>().IsLeader() == (loss == Loss::LoseReplacement));
        printf("replacement_leader=%d\n", lost.Get<Mle::Mle>().IsLeader());
    }
    uint32_t startExpiries = expiries();
    // Policy variants also run the firmware's neighbor and retry gates.
    // This fixture has neither wired forwarding nor a routing manager.
    if (leaderLoss)
    {
        auto *gateway = &live.GetInstance();
        VerifyOrQuit(otThreadGetLocalLeaderWeight(gateway) == 65 &&
                     otThreadGetLocalLeaderWeight(&peer.GetInstance()) == 65);
        if (weighted)
            otThreadSetLocalLeaderWeight(gateway, 66);
        VerifyOrQuit(otThreadGetLocalLeaderWeight(gateway) == (weighted ? 66 : 65));
        VerifyOrQuit(otThreadGetLeaderWeight(gateway) == 65);
    }
    if (idleMs)
        VerifyOrQuit(loss == Loss::Preferred && lost.Get<Mle::Mle>().IsLeader());
    WeightedReplies replies;
    Ip6::Icmp::Handler extra(WeightedReplies::Receive, &replies);
    if (weighted)
    {
        SuccessOrQuit(live.Get<Ip6::Icmp>().RegisterHandler(extra));
        replies.start = sim.GetNow().GetValue();
    }
#ifdef OPENBR_WEIGHT_WIRE
    WeightIngress ingress;
    if (weighted) weight_wire_start();
#endif
    auto sendProbe = [&](uint16_t id) {
#ifdef OPENBR_WEIGHT_WIRE
        if (weighted)
        {
            ingress.Ping(live, dst, src, id, sim.GetNow().GetValue() - replies.start);
            return;
        }
#endif
        live.SendEchoRequest(dst, id, 0, 64, &src);
    };
    lost.SetPowered(false);
    if (idleMs)
    {
        // No echo requests during the gap. Allow normal Thread control traffic.
        sim.AdvanceTime(idleMs);
        auto *neighbor = peer.Get<NeighborTable>().FindNeighbor(failed);
        VerifyOrQuit(live.Get<Mle::Mle>().IsRouter() && peer.Get<Mle::Mle>().IsRouter());
        VerifyOrQuit(route(failed) == Route::Medium && route(survivor) == Route::Medium);
        VerifyOrQuit(next() == failed && neighbor && neighbor->GetLinkFailures() == 0);
        VerifyOrQuit(expiries() == startExpiries);
        printf("idle_ms=%u roles=router/router selected=%04x failures=0 peer_expiry_delta=0\n", idleMs, next());
    }
    for (uint16_t i = 1; i <= 5; ++i)
    {
        uint16_t before = next();
        uint32_t previous = expiries();
        sendProbe(i);
#ifdef OPENBR_WEIGHT_POLICY
        if (weighted)
        {
            for (unsigned step = 0; step < interval; ++step)
            {
                policy.Poll();
                sim.AdvanceTime(1);
            }
        }
        else
#endif
        {
            sim.AdvanceTime(interval);
        }
        auto *neighbor = peer.Get<NeighborTable>().FindNeighbor(failed);
        printf("probe=%u route=%04x after=%04x failures=%d reply=%u\n", i, before, next(),
               neighbor ? neighbor->GetLinkFailures() : -1, reply);
        bool failedTx = (loss == Loss::Preferred || loss == Loss::WithdrawImmediate || loseReplacement) && i <= 4;
        VerifyOrQuit(expiries() - previous == (failedTx ? 1u : 0u));
        if (loseReplacement)
        {
            // A stale medium route still wins against a live low route after
            // the link fails. Probe five is lost without a new MAC expiry.
            VerifyOrQuit(route(failed) == Route::Medium && route(survivor) == Route::Low);
            VerifyOrQuit(before == failed && next() == failed && reply == 0);
            VerifyOrQuit(neighbor && neighbor->GetLinkFailures() == (i < 4 ? i : 4));
        }
        else if (failedTx)
        {
            VerifyOrQuit(before == old && reply == 0);
            VerifyOrQuit(route(old) == Route::Medium);
            VerifyOrQuit(neighbor && neighbor->GetLinkFailures() == i);
            VerifyOrQuit(next() == (i < 4 ? old : survivor));
        }
        else
        {
            VerifyOrQuit(before == survivor && next() == survivor && reply == i);
            if (loss == Loss::Demote)
                VerifyOrQuit(route(old) == Route::Low && route(survivor) == Route::Medium);
        }
    }
    if (leaderLoss)
    {
        PublishRoute(live, NetworkData::kRoutePreferenceMedium);
        NetworkData::Iterator it = NetworkData::kIteratorInit;
        NetworkData::ExternalRouteConfig local;
        SuccessOrQuit(live.Get<NetworkData::Local>().GetNext(it, local));
        VerifyOrQuit(local.GetPrefix() == prefix && local.mPreference == NetworkData::kRoutePreferenceMedium);
        VerifyOrQuit(route(survivor) == Route::Low && next() == failed);
        printf("rollback_ms=%u local=medium peer=low selected=%04x\n", 5 * interval, failed);

        // Sample before each probe. A split partition can have no external
        // route at all, even when the local router retained its publication.
        auto &mle = live.Get<Mle::Mle>();
        auto &pmle = peer.Get<Mle::Mle>();
        if (weighted)
        {
            // Keep identical 1 Hz traffic and sample the election and Network
            // Data independently. A joined child alone does not imply a route.
            auto *gateway = &live.GetInstance();
            auto *endpoint = &peer.GetInstance();
            uint32_t elected = 0, joined = 0, registered = 0, selected = 0;
            unsigned stale = 0, absent = 0;
            uint16_t first = 0;
            bool split = false;
            for (elapsed = 5 * interval; elapsed < 200000; ++elapsed)
            {
#ifdef OPENBR_WEIGHT_POLICY
                policy.Poll();
#endif
                const bool same = otThreadGetPartitionId(gateway) == otThreadGetPartitionId(endpoint);
                if (!elected && mle.IsLeader())
                {
                    elected = elapsed;
#ifdef OPENBR_WEIGHT_WIRE
                    ingress.Hold(elapsed);
#endif
                    VerifyOrQuit(otThreadGetLeaderWeight(gateway) == 66);
#ifdef OPENBR_WEIGHT_REGISTER
                    SuccessOrQuit(otBorderRouterRegister(gateway));
                    printf("weighted register_requested_ms=%u\n", elapsed);
#endif
                    // The new partition has already sampled the local weight.
                    otThreadSetLocalLeaderWeight(gateway, 65);
                }
                if (elected)
                {
                    VerifyOrQuit(mle.IsLeader() && mle.GetRloc16() == survivor &&
                                 otThreadGetLocalLeaderWeight(gateway) == 65 && otThreadGetLeaderWeight(gateway) == 66);
                    if (!same && pmle.IsLeader() && otThreadGetLeaderWeight(endpoint) == 65)
                        split = true;
                    if (!joined && same && pmle.IsChild())
                    {
                        joined = elapsed;
                        VerifyOrQuit(split && otThreadGetLeaderWeight(endpoint) == 66);
                    }
                    if (!registered && PeerRoute(live, survivor, prefix) == Route::Medium)
                        registered = elapsed;
                }
                uint16_t hop = 0;
                Error error = peer.Get<NetworkData::Leader>().RouteLookup(dst, src, hop);
                if (!selected && error == kErrorNone && hop == survivor)
                {
                    selected = elapsed;
#ifdef OPENBR_WEIGHT_RECOVERY
                    VerifyOrQuit(joined && registered == elected && selected == joined);
#else
                    VerifyOrQuit(joined && registered > joined);
#endif
                }
                if (selected)
                {
                    VerifyOrQuit(same && pmle.IsChild() && error == kErrorNone && hop == survivor);
                    VerifyOrQuit(route(survivor) == Route::Medium && route(failed) == Route::Absent);
                }
#ifdef OPENBR_WEIGHT_RESTART
                // Match a single simulated 100 ms polling opportunity after
                // child reattachment. The full firmware eligibility gate is absent.
                if (elected && elapsed == elected + 1400)
                {
                    VerifyOrQuit(joined && selected && !replies.count);
                    RestartWeightedQuery(live, dst);
                }
#endif
#ifdef OPENBR_WEIGHT_WIRE
                if (ingress.holding && policy.released && policy.prefixReady)
                    ingress.Release(live, dst, src, elapsed);
#endif
                if (elapsed % interval == 0)
                {
                    const uint16_t seq = elapsed / interval + 1;
                    if (reply)
                    {
                        VerifyOrQuit(reply == seq - 1 && selected);
                        if (!first)
                        {
                            first = replies.first;
                            VerifyOrQuit(expiries() - startExpiries == 7);
                        }
                        if (replies.count >= 6) break;
                    }
                    else if (error == kErrorNone && hop == failed)
                    {
                        VerifyOrQuit(!absent && route(failed) == Route::Medium && route(survivor) == Route::Low);
                        ++stale;
                    }
                    else if (error == kErrorNoRoute)
                    {
                        VerifyOrQuit(!selected && route(failed) == Route::Absent && route(survivor) == Route::Absent);
                        ++absent;
                    }
                    else
                    {
                        VerifyOrQuit(selected && error == kErrorNone && hop == survivor);
                    }
                    sendProbe(seq);
                }
                sim.AdvanceTime(1);
            }
#ifdef OPENBR_WEIGHT_POLICY
            VerifyOrQuit(policy.ot == gateway && policy.promotion - replies.start == elected);
            policy.Finish(replies.start);
#ifdef OPENBR_WEIGHT_WIRE
            VerifyOrQuit(!ingress.holding && ingress.submitted == replies.last);
            weight_wire_finish();
#endif
#endif
            SuccessOrQuit(live.Get<Ip6::Icmp>().UnregisterHandler(extra));
            VerifyOrQuit(elapsed < 200000 && first && stale && absent && !replies.duplicates);
            VerifyOrQuit(replies.count == 6 && replies.last == first + 5);
            for (unsigned id = first; id <= replies.last; ++id)
                VerifyOrQuit(replies.at[id] >= selected && replies.at[id] >= (id - 1) * interval);
            printf("weighted arrival_ms=%u next_ms=%u sixth_ms=%u\n",
                   replies.at[first], replies.at[first + 1], replies.at[first + 5]);
#ifdef OPENBR_WEIGHT_RECOVERY
            WeightTrialGateway(nullptr, 0);
#if defined(OPENBR_PREFIX_DELAY)
            if (OPENBR_PREFIX_DELAY < LAB_ELECTION_MS)
            {
                // Only the six-second resolver still retains probes 130–134.
                VerifyOrQuit(first == (OPENTHREAD_CONFIG_TMF_ADDRESS_QUERY_TIMEOUT == 6 ? 130 : 135));
                VerifyOrQuit(replies.at[first] > elected + OPENBR_PREFIX_DELAY);
            }
            else VerifyOrQuit(first > 135);
#elif defined(OPENBR_WEIGHT_RESTART) || defined(OPENBR_WEIGHT_POLICY)
            // Two queued probes sent before route selection can arrive together.
            VerifyOrQuit(first == 130 && replies.at[131] < 131000);
#else
            // A valid route can precede a working echo path.
            VerifyOrQuit(first >= 6 + stale + absent);
            printf("weighted routed_misses=%u\n", first - 6 - stale - absent);
#endif
#else
            VerifyOrQuit(first == 6 + stale + absent);
#endif
            VerifyOrQuit(expiries() - startExpiries == 7);
            printf("weighted simulated=66 elected_ms=%u peer_child_ms=%u registered_ms=%u selected_ms=%u "
                   "stale_after_rollback=%u no_route=%u first_reply=%u missed=%u roles=leader/child "
                   "route=%04x peer_expiry_delta=%u\n",
                   elected, joined, registered, selected, stale, absent, first, first - 1, survivor,
                   expiries() - startExpiries);
            SuccessOrQuit(live.Get<Ip6::Icmp>().UnregisterHandler(handler));
            return;
        }
        unsigned stale = 0;
        unsigned absent = 0;
        for (uint16_t i = 6; i <= 200000 / interval; ++i)
        {
            uint16_t hop = 0;
            Error error = peer.Get<NetworkData::Leader>().RouteLookup(dst, src, hop);
            bool samePartition = otThreadGetPartitionId(&live.GetInstance()) ==
                                 otThreadGetPartitionId(&peer.GetInstance());
            if (error == kErrorNoRoute)
            {
                VerifyOrQuit(stale > 0 && !samePartition && mle.IsLeader() && pmle.IsLeader());
                VerifyOrQuit(route(failed) == Route::Absent && route(mle.GetRloc16()) == Route::Absent);
                if (++absent == 1)
                    printf("probe=%u route=none roles=leader/leader partitions=split\n", i);
            }
            else if (error == kErrorNone && hop == failed)
            {
                VerifyOrQuit(absent == 0 && samePartition && mle.IsRouter() && pmle.IsRouter());
                VerifyOrQuit(route(failed) == Route::Medium && route(survivor) == Route::Low);
                ++stale;
            }
            else
            {
                VerifyOrQuit(error == kErrorNone && absent > 0 && samePartition);
                VerifyOrQuit(pmle.IsLeader() && mle.IsChild() && hop == mle.GetRloc16() && hop != survivor);
                VerifyOrQuit(route(hop) == Route::Medium && route(failed) == Route::Absent);
            }
            live.SendEchoRequest(dst, i, 0, 64, &src);
            sim.AdvanceTime(interval);
            if (error == kErrorNone && hop != failed)
            {
                VerifyOrQuit(reply == i && next() == hop);
                printf("first_reply=%u missed=%u stale_after_rollback=%u no_route=%u roles=child/leader "
                       "route=%04x peer_expiry_delta=%u\n",
                       i, i - 1, stale, absent, hop, expiries() - startExpiries);
                break;
            }
            VerifyOrQuit(reply == 0);
        }
        VerifyOrQuit(reply != 0 && mle.IsChild());
        // Keep the 1 Hz stream running after the first reply. Sample the
        // promotion at 1 ms resolution since the route can vanish between
        // probes. Local role change alone is not proof of a usable route.
        const uint16_t child = mle.GetRloc16();
        const uint32_t childRecoveryMs = reply * interval;
        const uint32_t prior = expiries();
        uint16_t seq = reply;
        uint32_t promoted = 0;
        uint32_t ready = 0;
        unsigned noRouteMs = 0;
        for (elapsed = 0; elapsed < 180000; ++elapsed)
        {
            if (mle.IsRouter() && !promoted)
            {
                promoted = elapsed;
                VerifyOrQuit(mle.GetRloc16() != child && next() == child);
            }
            if (promoted && !ready)
            {
                VerifyOrQuit(mle.IsRouter() && pmle.IsLeader());
                uint16_t hop = 0;
                Error error = peer.Get<NetworkData::Leader>().RouteLookup(dst, src, hop);
                if (error == kErrorNoRoute)
                {
                    VerifyOrQuit(route(child) == Route::Absent && route(mle.GetRloc16()) == Route::Absent);
                    ++noRouteMs;
                }
                else
                {
                    SuccessOrQuit(error);
                    if (hop == child)
                        VerifyOrQuit(noRouteMs == 0 && route(child) == Route::Medium);
                    else
                    {
                        VerifyOrQuit(hop == mle.GetRloc16() && route(hop) == Route::Medium);
                        VerifyOrQuit(route(child) == Route::Absent && route(failed) == Route::Absent);
                        ready = elapsed;
                    }
                }
            }
            if (elapsed % interval == 0)
            {
                VerifyOrQuit(reply == seq);
                live.SendEchoRequest(dst, ++seq, 0, 64, &src);
                if (ready)
                {
                    sim.AdvanceTime(interval);
                    VerifyOrQuit(reply == seq && next() == mle.GetRloc16() && mle.IsRouter() && pmle.IsLeader());
                    VerifyOrQuit(expiries() == prior);
                    printf("promotion_ms=%u route_update_ms=%u no_route_ms=%u child=%04x router=%04x "
                           "post_promotion_reply=%u peer_expiry_delta=%u\n",
                           childRecoveryMs + promoted, ready - promoted, noRouteMs, child, next(), reply,
                           expiries() - prior);
                    break;
                }
            }
            sim.AdvanceTime(1);
        }
        VerifyOrQuit(elapsed < 180000 && noRouteMs > 0);
    }
    else if (loseReplacement)
    {
        PublishRoute(live, NetworkData::kRoutePreferenceMedium);
        elapsed = 0;
        while (elapsed < 10000 && route(survivor) != Route::Medium)
        {
            sim.AdvanceTime(1);
            ++elapsed;
        }
        VerifyOrQuit(route(survivor) == Route::Medium && route(failed) == Route::Medium);
        VerifyOrQuit(next() == survivor);
        uint32_t previous = expiries();
        live.SendEchoRequest(dst, 6, 0, 64, &src);
        sim.AdvanceTime(interval);
        VerifyOrQuit(reply == 6 && next() == survivor && expiries() == previous);
        printf("restore_wait_ms=%u restored_reply=%u\n", elapsed, reply);
    }
    SuccessOrQuit(live.Get<Ip6::Icmp>().UnregisterHandler(handler));
}
// Capture peer transmissions as well as the routing table lookup. In the
// allowlisted star every unicast from the peer must go to the relay.
static void CaptureHop(const otRadioFrame *frame, bool tx, void *context)
{
    if (!tx)
        return;
    Mac::Frame::ParseInfo info;
    SuccessOrQuit(info.ParseFrom(*static_cast<const Mac::Frame *>(frame), Mac::Frame::kParseAddrFields));
    const auto &dest = info.mAddrs.mDestination;
    if (dest.IsShort() && dest.GetShort() != Mac::kShortAddrBroadcast)
    {
        auto &observed = *static_cast<uint16_t *>(context);
        VerifyOrQuit(observed == Mle::kInvalidRloc16 || observed == dest.GetShort());
        observed = dest.GetShort();
    }
}

// A nonzero ID belongs to exactly one reply in this probe interval.
static void RelayReply(void *context, otMessage *, const otMessageInfo *, const otIcmp6Header *header)
{
    const auto &icmp = *AsCoreTypePtr(header);
    if (icmp.GetType() != Ip6::Icmp6Header::kTypeEchoReply) return;
    auto &id = *static_cast<uint16_t *>(context);
    VerifyOrQuit(!id && icmp.GetId());
    id = icmp.GetId();
}

#include "relay_neighbor.hpp"
#include "relay_steer.hpp"
#include "relay_manager.hpp"
#include "relay_stream.hpp"

enum class Restore { None, DataFirst, AckFirst, Both };
static void RunRelay(Loss loss, uint32_t interval, Restore restore = Restore::None, unsigned reconnect = 0,
                     Steer plan = Steer::Off, unsigned waitMs = 0, bool managed = false, RelayLoad load = RelayLoad::Off,
                     unsigned streamCut = 0, bool rotate = false, unsigned payload = 0, unsigned reverseIsolation = 4)
{
    Core sim;
    Node &relay = sim.CreateNode();
    Node &a = sim.CreateNode();
    Node &b = sim.CreateNode();
    Node &peer = sim.CreateNode();
    Node *lan = managed ? &sim.CreateNode() : nullptr;
    sim.AdvanceTime(0);
#if OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE
    if (managed)
        for (auto *node : {&relay, &a, &b, &peer}) otTrelSetEnabled(&node->GetInstance(), false);
#endif
    AllowLinkBetween(relay, a);
    AllowLinkBetween(relay, b);
    AllowLinkBetween(relay, peer);
    relay.Form();
    sim.AdvanceTime(13000);
    a.Join(relay);
    b.Join(relay);
    peer.Join(relay);
    sim.AdvanceTime(200000);
    VerifyOrQuit(relay.Get<Mle::Mle>().IsLeader() && peer.Get<Mle::Mle>().IsRouter());
    VerifyOrQuit(a.Get<Mle::Mle>().IsRouter() && b.Get<Mle::Mle>().IsRouter());
    Ip6::Address src, dst;
    if (managed)
        StartRelayManagers(sim, a, b, peer, *lan, src, dst);
    else
    {
        Publish(a);
        Publish(b);
        sim.AdvanceTime(10000);
        Address(peer, "fd01::1234", dst);
        SuccessOrQuit(src.FromString("fd02::5678"));
    }
    auto next = [&]() {
        uint16_t dest;
        SuccessOrQuit(peer.Get<NetworkData::Leader>().RouteLookup(dst, src, dest));
        return dest;
    };
    uint16_t old = next();
    bool preferred = loss == Loss::Preferred;
    bool loseA = (old == a.Get<Mle::Mle>().GetRloc16()) == preferred;
    Node &lost = loseA ? a : b;
    Node &live = loseA ? b : a;
    uint16_t failed = lost.Get<Mle::Mle>().GetRloc16();
    uint16_t survivor = live.Get<Mle::Mle>().GetRloc16();
    uint16_t mac = relay.Get<Mle::Mle>().GetRloc16();
    VerifyOrQuit(old == (preferred ? failed : survivor));
    VerifyOrQuit(peer.Get<RouterTable>().GetNextHop(failed) == mac);
    VerifyOrQuit(peer.Get<RouterTable>().GetNextHop(survivor) == mac);
    RelaySteering steering(relay, lost, live, peer, managed);
    if (streamCut)
    {
        uint32_t start = sim.GetNow().GetValue();
        RunRelayStream(sim, relay, lost, live, peer, src, dst, steering, next, rotate ? 22 : streamCut,
                       rotate || plan == Steer::Timed, payload);
        if (rotate)
        {
            // Restore the original geometry before shrinking the relay's
            // range again. Keep both managers and all routing state alive.
            lost.SetPosition(0.0f, 0.0f);
            VerifyOrQuit(sim.GetNow().GetValue() - start == 72000 && next() == survivor);
            RelaySteering reverse(relay, live, lost, peer, true);
            RunRelayStream(sim, relay, live, lost, peer, src, dst, reverse, next, streamCut,
                           plan == Steer::Timed, payload, 42, reverseIsolation);
        }
        return;
    }
    bool inRange = load == RelayLoad::Healthy || load == RelayLoad::Restart;
    steering.neighbor.scheduled = load == RelayLoad::Restart;
    if (load != RelayLoad::Off) steering.neighbor.Start(lost);
    unsigned elapsed = steering.Prepare(sim, plan, waitMs, next);
    if (load != RelayLoad::Off) steering.neighbor.Capture(sim, lost);
    if (!managed) Address(live, "fd02::5678", src);
    uint16_t reply = 0;
    Ip6::Icmp::Handler handler(RelayReply, &reply);
    RelayEgress egress{src, dst, reply};
    if (managed) otIp6SetReceiveCallback(&live.GetInstance(), RelayEgress::Receive, &egress);
    else SuccessOrQuit(live.Get<Ip6::Icmp>().RegisterHandler(handler));
    auto expiries = [](Node &node) { return otLinkGetCounters(&node.GetInstance())->mTxDirectMaxRetryExpiry; };
    uint32_t relayBase = expiries(relay);
    uint32_t peerBase = expiries(peer);
    uint16_t observed = Mle::kInvalidRloc16;
    otLinkSetPcapCallback(&peer.GetInstance(), CaptureHop, &observed);
    // A shared destination stands in for the wired host at either gateway.
    // Record which router actually receives each reply, not just the route.
    const char *mode = restore == Restore::DataFirst ? "data-first" :
                       restore == Restore::AckFirst ? "ack-first" :
                       restore == Restore::Both ? "both" : "power-off";
    printf("relay interval_ms=%u lost=%04x survivor=%04x mode=%s\n", interval, failed, survivor, mode);
    if (reconnect) printf("source peer=%04x\n", peer.Get<Mle::Mle>().GetRloc16());
    uint16_t originalReply = 0;
    uint16_t outbound = 0;
    Ip6::Icmp::Handler radioHandler(RelayReply, &outbound);
    if (load != RelayLoad::Off) SuccessOrQuit(lost.Get<Ip6::Icmp>().RegisterHandler(radioHandler));
    Ip6::Icmp::Handler otherHandler(RelayReply, &originalReply);
    RelayEgress original{src, dst, originalReply};
    if (restore == Restore::None)
        lost.SetPowered(false);
    else
    {
        if (managed) otIp6SetReceiveCallback(&lost.GetInstance(), RelayEgress::Receive, &original);
        else
        {
            Address(lost, "fd02::5678", src);
            SuccessOrQuit(lost.Get<Ip6::Icmp>().RegisterHandler(otherHandler));
        }
        // Only the preferred router moves out of range. In-range controls
        // keep all four radios colocated with the same range settings.
        lost.SetPosition(inRange ? 0.0f : 10.0f, 0.0f);
        relay.SetRadioRange(5.0f);
        lost.SetRadioRange(5.0f);
    }
#if OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE
    Node *nodes[] = {&relay, &peer, &a, &b};
    if (reconnect)
        for (Node *node : nodes) otTrelResetCounters(&node->GetInstance());
#endif
    unsigned firstReply = !preferred ? 1 : (interval == 1000 ? 6 : 8);
    unsigned count = restore == Restore::None ? firstReply + 1 : 10;
    for (uint16_t i = 1; i <= count; ++i)
    {
        if (reconnect)
        {
            if (i == reconnect)
            {
                relay.SetRadioRange(100.0f);
                lost.SetRadioRange(100.0f);
                printf("restore both probe=%u\n", i);
            }
        }
        else if (restore != Restore::None)
        {
            // Restore one transmitter at probe three and both at probe five.
            if (i == 3 && restore != Restore::AckFirst)
                relay.SetRadioRange(100.0f);
            if (i == 3 && restore != Restore::DataFirst)
                lost.SetRadioRange(100.0f);
            if (i == 5)
            {
                relay.SetRadioRange(100.0f);
                lost.SetRadioRange(100.0f);
            }
        }
        reply = originalReply = 0;
        uint16_t before = next();
        VerifyOrQuit(peer.Get<RouterTable>().GetNextHop(before) == mac);
        observed = Mle::kInvalidRloc16;
        uint16_t via = relay.Get<RouterTable>().GetNextHop(before);
        live.SendEchoRequest(dst, i, 0, 64, &src);
        if (load == RelayLoad::Off) sim.AdvanceTime(interval);
        else
        {
            outbound = 0;
            if (load != RelayLoad::Quiet && i <= 4)
                lost.SendEchoRequest(relay.Get<Mle::Mle>().GetMeshLocalRloc(), 100 + i, 32, 64);
            for (unsigned j = 0; j < 2; ++j)
            {
                sim.AdvanceTime(500);
                VerifyOrQuit(!steering.neighbor.Poll(lost, (i - 1) * 1000 + (j + 1) * 500));
            }
            printf("outbound probe=%u reply=%u\n", i, outbound);
            VerifyOrQuit(outbound == (inRange && i <= 4 ? 100 + i : 0));
        }
        if (plan != Steer::Off && plan != Steer::Qualified) steering.Sample("probe", elapsed + i * interval, next());
        printf("relay probe=%u dest=%04x mac=%04x after=%04x reply=%u original_reply=%u peer_delta=%u relay_delta=%u\n",
               i, before, observed, next(), reply, originalReply, expiries(peer) - peerBase, expiries(relay) - relayBase);
        VerifyOrQuit(observed == mac && expiries(peer) == peerBase);
        if (reconnect)
        {
            // Snapshot before the request. This is a lookup, not a capture of forwarding.
            VerifyOrQuit(via == before || via == survivor || via == peer.Get<Mle::Mle>().GetRloc16() ||
                         via == Mle::kInvalidRloc16);
            printf("hop probe=%u relay_next=%s\n", i, via == before ? "direct" :
                   via == survivor ? "alternate" : via == Mle::kInvalidRloc16 ? "none" : "peer");
            VerifyOrQuit(relay.Get<Mle::Mle>().IsLeader() && peer.Get<Mle::Mle>().IsRouter());
            VerifyOrQuit(lost.Get<Mle::Mle>().IsRouter() && live.Get<Mle::Mle>().IsRouter());
            VerifyOrQuit(lost.Get<Mle::Mle>().GetRloc16() == failed && live.Get<Mle::Mle>().GetRloc16() == survivor);
            VerifyOrQuit((!reply || reply == i) && (!originalReply || originalReply == i));
            VerifyOrQuit(!reply || !originalReply);
            continue;
        }
        if (restore != Restore::None)
        {
            // Data can arrive even when the ACK cannot return. Both one-way
            // cases lose probe five while the route update propagates.
            bool both = restore == Restore::Both;
            bool alternate = !both && (i == 6 || i == 7);
            bool original = (both && i >= 3) || (restore == Restore::DataFirst && (i == 3 || i == 4)) || i >= 8;
            unsigned limit = both ? 2 : 4;
            VerifyOrQuit(expiries(relay) - relayBase == (i < limit ? i : limit));
            VerifyOrQuit(before == (alternate ? survivor : failed));
            VerifyOrQuit(next() == (!both && (i == 5 || i == 6) ? survivor : failed));
            VerifyOrQuit(reply == (alternate ? i : 0));
            VerifyOrQuit(originalReply == (original ? i : 0));
            continue;
        }
        VerifyOrQuit(expiries(relay) - relayBase == (preferred ? (i <= 4 ? i : 4u) : 0u));
        VerifyOrQuit(before == (i < firstReply ? failed : survivor));
        VerifyOrQuit(reply == (i < firstReply ? 0 : i));
    }
#if OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE
    if (reconnect)
    {
        for (Node *node : nodes)
        {
            const auto *counters = otTrelGetCounters(&node->GetInstance());
            VerifyOrQuit(!counters->mTxPackets && !counters->mRxPackets);
        }
    }
#endif
    steering.Rollback(sim, plan, elapsed + count * interval, next);
    if (load != RelayLoad::Off)
    {
        sim.SetInfraIfImpairmentHook(nullptr);
        VerifyOrQuit(!outbound);
        SuccessOrQuit(lost.Get<Ip6::Icmp>().UnregisterHandler(radioHandler));
    }
    if (managed)
    {
        otIp6SetReceiveCallback(&lost.GetInstance(), nullptr, nullptr);
        otIp6SetReceiveCallback(&live.GetInstance(), nullptr, nullptr);
    }
    else if (restore != Restore::None)
        SuccessOrQuit(lost.Get<Ip6::Icmp>().UnregisterHandler(otherHandler));
    otLinkSetPcapCallback(&peer.GetInstance(), nullptr, nullptr);
    if (!managed) SuccessOrQuit(live.Get<Ip6::Icmp>().UnregisterHandler(handler));
}
// Contrast an explicit rollback on timeout with an unsafe shutdown using
// the same stale peer view. Neither path runs the firmware stop sequence.
enum class Timeout { Rollback, Shutdown, Keep, Cut };

static void DelayedDemotion(Timeout timeout, const char *comparison = nullptr, int quietMs = -1,
                            bool steer = false)
{
    Core sim;
    Node &leader = sim.CreateNode();
    Node &alternate = sim.CreateNode();
    Node &peer = sim.CreateNode();
    sim.AdvanceTime(0);
    leader.Form();
    sim.AdvanceTime(13000);
    alternate.Join(leader);
    peer.Join(leader);
    sim.AdvanceTime(200000);
    Publish(leader);
    Publish(alternate);
    sim.AdvanceTime(10000);
    Ip6::Address src, dst;
    Address(peer, "fd01::1234", dst);
    Address(alternate, "fd02::5678", src);
    Ip6::Prefix prefix;
    SuccessOrQuit(prefix.FromString("fc00::/7"));
    uint16_t old = leader.Get<Mle::Mle>().GetRloc16();
    uint16_t other = alternate.Get<Mle::Mle>().GetRloc16();
    auto next = [&]() {
        uint16_t rloc;
        SuccessOrQuit(peer.Get<NetworkData::Leader>().RouteLookup(dst, src, rloc));
        return rloc;
    };
    auto version = [](Node &node) { return node.Get<NetworkData::Leader>().GetVersion(NetworkData::kFullSet); };
    bool rollback = timeout == Timeout::Rollback;
    bool demote = rollback || timeout == Timeout::Shutdown;
    bool keep = rollback || timeout == Timeout::Keep;
    uint8_t base = version(peer);
    VerifyOrQuit(next() == old && base == version(leader) && base == version(alternate));
    VerifyOrQuit(PeerRoute(peer, old, prefix) == Route::Medium && PeerRoute(peer, other, prefix) == Route::Medium);

    auto expiries = [&]() { return otLinkGetCounters(&peer.GetInstance())->mTxDirectMaxRetryExpiry; };
    auto compareProbes = [&](Node &sender, const char *action) {
        const bool reverse = &sender == &leader;
        uint32_t prior = expiries();
        WeightedReplies primary, secondary;
        // Reserve timestamp zero for missing replies, including when the
        // simulator delivers a reply in the same millisecond as the send.
        primary.start = secondary.start = sim.GetNow().GetValue() - 1;
        Ip6::Icmp::Handler a(WeightedReplies::Receive, &primary), b(WeightedReplies::Receive, &secondary);
        if (keep || !reverse) SuccessOrQuit(alternate.Get<Ip6::Icmp>().RegisterHandler(b));
        if (keep || reverse) SuccessOrQuit(leader.Get<Ip6::Icmp>().RegisterHandler(a));
        for (uint16_t i = 1; i <= 12; ++i)
        {
            uint16_t before = next();
            sender.SendEchoRequest(dst, i, 0, 64, &src);
            sim.AdvanceTime(1000);
            Route alternateRoute = PeerRoute(peer, other, prefix);
            VerifyOrQuit(alternateRoute == Route::Medium || (steer && alternateRoute == Route::Low));
            VerifyOrQuit(PeerRoute(peer, old, prefix) != Route::Absent);
            printf("comparison probe=%u before=%04x after=%04x peer_version=%u low=%u alternate_low=%u expiries=%u\n",
                   i, before, next(), version(peer), PeerRoute(peer, old, prefix) == Route::Low,
                   alternateRoute == Route::Low, expiries() - prior);
        }
        if (keep || reverse) SuccessOrQuit(leader.Get<Ip6::Icmp>().UnregisterHandler(a));
        if (keep || !reverse) SuccessOrQuit(alternate.Get<Ip6::Icmp>().UnregisterHandler(b));
        unsigned missing = 0, late = 0;
        for (unsigned i = 1; i <= 12; ++i)
        {
            VerifyOrQuit(!primary.at[i] || !secondary.at[i]);
            uint32_t received = primary.at[i] ? primary.at[i] : secondary.at[i];
            if (!received) { ++missing; continue; }
            uint32_t rtt = received - 1 - 1000 * (i - 1);
            if (rtt >= 1000) ++late;
            printf("comparison reply=%u via=%s rtt_ms=%u\n", i, primary.at[i] ? "old" : "alternate", rtt);
        }
        VerifyOrQuit(!primary.duplicates && !secondary.duplicates && primary.count + secondary.count + missing == 12);
        printf("comparison action=%s old=%u alternate=%u missing=%u late=%u expiries=%u\n",
               action, primary.count, secondary.count, missing, late, expiries() - prior);
    };

    if (quietMs >= 0)
    {
        // This peer learned the demotion but misses its cancellation.
        // Restore radio contact before any echo traffic. Lose only the
        // alternate in the cut arm, keeping the leader and source live.
        Address(leader, "fd02::5678", src);
        PublishRoute(leader, NetworkData::kRoutePreferenceLow);
        sim.AdvanceTime(5000);
        VerifyOrQuit(next() == other && PeerRoute(peer, old, prefix) == Route::Low);
        uint8_t low = version(peer);
        VerifyOrQuit(low == version(leader) && low == version(alternate) && low != base);
        peer.SetPosition(10, 0);
        peer.SetRadioRange(5);
        leader.SetRadioRange(5);
        alternate.SetRadioRange(5);
        PublishRoute(leader, NetworkData::kRoutePreferenceMedium);
        // Keep the same five-second isolation in both arms. Confirm that
        // cancellation reached both gateways before changing the alternate.
        auto checkGateways = [&](Route preference) {
            VerifyOrQuit(version(leader) == version(alternate));
            for (Node *router : {&leader, &alternate})
            {
                VerifyOrQuit(PeerRoute(*router, old, prefix) == Route::Medium &&
                             PeerRoute(*router, other, prefix) == preference);
            }
        };
        sim.AdvanceTime(2500);
        uint8_t equal = version(leader);
        VerifyOrQuit(equal != low);
        checkGateways(Route::Medium);
        if (steer) PublishRoute(alternate, NetworkData::kRoutePreferenceLow);
        sim.AdvanceTime(2500);
        checkGateways(steer ? Route::Low : Route::Medium);
        VerifyOrQuit((version(leader) != equal) == steer);
        VerifyOrQuit(version(peer) == low && next() == other && PeerRoute(peer, old, prefix) == Route::Low);
        VerifyOrQuit(PeerRoute(peer, other, prefix) == Route::Medium);
        uint32_t prior = expiries();
        peer.SetRadioRange(100);
        leader.SetRadioRange(100);
        alternate.SetRadioRange(100);
        if (quietMs) sim.AdvanceTime(quietMs);
        VerifyOrQuit(PeerRoute(peer, old, prefix) == (version(peer) == low ? Route::Low : Route::Medium));
        VerifyOrQuit(PeerRoute(peer, other, prefix) ==
                     (steer && version(peer) == version(leader) ? Route::Low : Route::Medium));
        printf("reverse start quiet_ms=%d keep=%u leader=%04x alternate=%04x stale=%u current=%u peer=%u "
               "selected=%04x quiet_expiries=%u equal=%u steer=%u\n",
               quietMs, keep, old, other, low, version(leader), version(peer), next(), expiries() - prior, equal, steer);
        if (!keep) alternate.SetPowered(false);
        compareProbes(leader, keep ? "keep" : "cut");
        return;
    }

    // Isolate only the peer. The two gateways can still exchange Network Data.
    peer.SetPosition(10, 0);
    peer.SetRadioRange(5);
    leader.SetRadioRange(5);
    alternate.SetRadioRange(5);
    if (demote) PublishRoute(leader, NetworkData::kRoutePreferenceLow);
    sim.AdvanceTime(5000);
    uint8_t demoted = version(leader);
    VerifyOrQuit(leader.Get<Mle::Mle>().IsLeader() && alternate.Get<Mle::Mle>().IsRouter());
    VerifyOrQuit(peer.Get<Mle::Mle>().IsRouter() && next() == old);
    VerifyOrQuit((demoted != base) == demote && version(alternate) == demoted && version(peer) == base);
    Route expected = demote ? Route::Low : Route::Medium;
    VerifyOrQuit(PeerRoute(leader, old, prefix) == expected && PeerRoute(alternate, old, prefix) == expected);
    VerifyOrQuit(PeerRoute(peer, old, prefix) == Route::Medium);
    printf("delayed timeout_ms=5000 action=%s leader_version=%u alternate_version=%u peer_version=%u "
           "peer_selected=%04x\n", comparison ? comparison : (rollback ? "rollback" : "shutdown"),
           demoted, version(alternate), base, old);

    if (rollback) PublishRoute(leader, NetworkData::kRoutePreferenceMedium);
    // All four comparison arms restore connectivity and begin probing at
    // 5100 ms, even when no rollback needs time to propagate. A cut is an
    // immediate power loss at that boundary, with no route withdrawal.
    if (rollback || comparison) sim.AdvanceTime(100);
    if (comparison)
    {
        VerifyOrQuit(version(peer) == base && next() == old);
        VerifyOrQuit(PeerRoute(peer, old, prefix) == Route::Medium &&
                     PeerRoute(peer, other, prefix) == Route::Medium);
        printf("comparison start action=%s old=%04x alternate=%04x leader_version=%u alternate_version=%u "
               "peer_version=%u\n", comparison, old, other, version(leader), version(alternate), version(peer));
    }
    if (rollback && !comparison)
    {
        VerifyOrQuit(version(leader) != demoted && version(leader) == version(alternate));
        VerifyOrQuit(version(peer) == base && version(leader) != base);
        VerifyOrQuit(PeerRoute(leader, old, prefix) == Route::Medium);
        VerifyOrQuit(PeerRoute(alternate, old, prefix) == Route::Medium);
    }
    if (keep)
    {
        // Observe delivery through either gateway while both stay online.
        Address(leader, "fd02::5678", src);
        leader.SetRadioRange(100);
    }
    else
    {
        leader.SetPowered(false);
    }
    peer.SetRadioRange(100);
    alternate.SetRadioRange(100);
    if (comparison)
    {
        compareProbes(alternate, comparison);
        return;
    }
    uint32_t prior = expiries();
    uint16_t reply = 0, original = 0;
    Ip6::Icmp::Handler liveHandler(Reply, &reply);
    Ip6::Icmp::Handler oldHandler(Reply, &original);
    SuccessOrQuit(alternate.Get<Ip6::Icmp>().RegisterHandler(liveHandler));
    if (rollback)
        SuccessOrQuit(leader.Get<Ip6::Icmp>().RegisterHandler(oldHandler));
    for (uint16_t i = 1; i <= 12; ++i)
    {
        reply = original = 0;
        uint16_t before = next();
        alternate.SendEchoRequest(dst, i, 0, 64, &src);
        sim.AdvanceTime(1000);
        printf("delayed probe=%u before=%04x after=%04x peer_version=%u original=%u alternate=%u expiries=%u\n",
               i, before, next(), version(peer), original, reply, expiries() - prior);
        VerifyOrQuit(PeerRoute(peer, other, prefix) == Route::Medium);
        if (rollback)
        {
            VerifyOrQuit(expiries() == prior && version(peer) == version(leader));
            VerifyOrQuit(PeerRoute(peer, old, prefix) == Route::Medium);
            VerifyOrQuit(before == (i == 1 ? old : other) && next() == other);
            VerifyOrQuit(original == (i == 1 ? i : 0) && reply == (i == 1 ? 0 : i));
        }
        else
        {
            // Probe four switches the route before the peer learns low preference.
            VerifyOrQuit(before == (i <= 4 ? old : other) && next() == (i < 4 ? old : other));
            VerifyOrQuit(expiries() - prior == (i <= 4 ? i : 4u) && reply == (i <= 4 ? 0 : i));
            VerifyOrQuit(version(peer) == (i <= 4 ? base : demoted));
            VerifyOrQuit(PeerRoute(peer, old, prefix) == (i <= 4 ? Route::Medium : Route::Low));
        }
    }
    SuccessOrQuit(alternate.Get<Ip6::Icmp>().UnregisterHandler(liveHandler));
    if (rollback)
        SuccessOrQuit(leader.Get<Ip6::Icmp>().UnregisterHandler(oldHandler));
}
#include "paired_return.hpp"
} // namespace Nexus
} // namespace ot

int main(int argc, char **argv)
{
    using namespace ot::Nexus;
    if (argc != 1)
    {
        if (argc == 3 && !strcmp(argv[1], "--relay-neighbor"))
        {
            RelayLoad load;
            if (!strcmp(argv[2], "quiet")) load = RelayLoad::Quiet;
            else if (!strcmp(argv[2], "active")) load = RelayLoad::Active;
            else if (!strcmp(argv[2], "healthy")) load = RelayLoad::Healthy;
            else if (!strcmp(argv[2], "restart")) load = RelayLoad::Restart;
            else return 2;
            RunRelay(Loss::Preferred, 1000, Restore::Both, 5, Steer::Qualified, 0, true, load);
            return 0;
        }
        if (argc >= 4 && (!strcmp(argv[1], "--relay-stream") || !strcmp(argv[1], "--relay-rotate")))
        {
            const bool rotate = !strcmp(argv[1], "--relay-rotate");
            const bool longer = rotate && !strcmp(argv[argc - 1], "--isolate-12");
            const int count = argc - int(longer);
            if (count != 4 && count != 5) return 2;
            unsigned payload = 0;
            if (count == 5)
            {
                if (!strcmp(argv[4], "1232")) payload = 1232;
                else if (!strcmp(argv[4], "8")) payload = 8;
                else return 2;
            }
            if ((strcmp(argv[2], "equal") && strcmp(argv[2], "low")) ||
                (strcmp(argv[3], "22") && strcmp(argv[3], "24"))) return 2;
            RunRelay(Loss::Preferred, 1000, Restore::Both, 0,
                     !strcmp(argv[2], "low") ? Steer::Timed : Steer::Equal, 0, true, RelayLoad::Off,
                     !strcmp(argv[3], "22") ? 22 : 24, rotate, payload, longer ? 12 : 4);
            return 0;
        }
        if (argc == 3 && (!strcmp(argv[1], "--relay-steer") || !strcmp(argv[1], "--relay-manager")))
        {
            Steer plan = Steer::Equal;
            unsigned wait = 0;
            if (!strcmp(argv[2], "leader")) plan = Steer::Leader;
            else if (!strcmp(argv[2], "retry")) plan = Steer::Retry;
            else if (!strcmp(argv[2], "worker") && !strcmp(argv[1], "--relay-manager")) plan = Steer::Worker;
            else if (!strcmp(argv[2], "all")) plan = Steer::All;
            else if (!strcmp(argv[2], "settled")) plan = Steer::Settled;
            else if (!strcmp(argv[1], "--relay-manager") &&
                     (!strcmp(argv[2], "low-22") || !strcmp(argv[2], "low-25")))
            {
                plan = Steer::Timed;
                wait = !strcmp(argv[2], "low-22") ? 22000 : 25000;
            }
            else
            {
                char *end;
                unsigned long delay = strtoul(argv[2], &end, 10);
                if (end == argv[2] || *end || delay > 30000) return 2;
                wait = static_cast<unsigned>(delay);
            }
            RunRelay(Loss::Preferred, 1000, Restore::Both, 5, plan, wait, !strcmp(argv[1], "--relay-manager"));
            return 0;
        }
        if (argc == 3 && !strcmp(argv[1], "--relay-restore"))
        {
            if (strlen(argv[2]) != 1 || !strchr("13456", argv[2][0])) return 2;
            RunRelay(Loss::Preferred, 1000, Restore::Both, argv[2][0] - '0');
            return 0;
        }
        if (argc == 3 && !strcmp(argv[1], "--paired-retry"))
        {
            bool omit = !strcmp(argv[2], "omit");
            if (strcmp(argv[2], "keep") && strcmp(argv[2], "cut") && !omit) return 2;
            PairedReturn(true, strcmp(argv[2], "keep") != 0, 12, true, true, omit);
            return 0;
        }
        if (argc == 5 && !strcmp(argv[1], "--paired-return"))
        {
            if (strcmp(argv[2], "active") && strcmp(argv[2], "quiet")) return 2;
            if (strcmp(argv[3], "cut") && strcmp(argv[3], "keep")) return 2;
            bool delayed = !strcmp(argv[4], "delayed");
            if (strcmp(argv[4], "5") && strcmp(argv[4], "12") && !delayed) return 2;
            PairedReturn(!strcmp(argv[2], "active"), !strcmp(argv[3], "cut"), delayed ? 12 : atoi(argv[4]), delayed);
            return 0;
        }
        if ((argc == 4 || (argc == 5 && !strcmp(argv[4], "--steer"))) && !strcmp(argv[1], "--cancel-loss"))
        {
            if (strcmp(argv[2], "keep") && strcmp(argv[2], "cut")) return 2;
            if (strcmp(argv[3], "0") && strcmp(argv[3], "100") && strcmp(argv[3], "1000") &&
                strcmp(argv[3], "5000") && strcmp(argv[3], "12000")) return 2;
            DelayedDemotion(!strcmp(argv[2], "keep") ? Timeout::Keep : Timeout::Cut, nullptr, atoi(argv[3]), argc == 5);
            return 0;
        }
        if (argc != 3 || strcmp(argv[1], "--comparison")) return 2;
        if (!strcmp(argv[2], "keep")) DelayedDemotion(Timeout::Keep, argv[2]);
        else if (!strcmp(argv[2], "rollback")) DelayedDemotion(Timeout::Rollback, argv[2]);
        else if (!strcmp(argv[2], "cut")) DelayedDemotion(Timeout::Cut, argv[2]);
        else if (!strcmp(argv[2], "demote-cut")) DelayedDemotion(Timeout::Shutdown, argv[2]);
        else return 2;
        return 0;
    }
    DelayedDemotion(Timeout::Rollback);
    DelayedDemotion(Timeout::Shutdown);
    RunRelay(Loss::Preferred, 1000, Restore::DataFirst);
    RunRelay(Loss::Preferred, 1000, Restore::AckFirst);
    RunRelay(Loss::Preferred, 1000, Restore::Both);
    RunRelay(Loss::Alternate, 1000);
    RunRelay(Loss::Preferred, 1000);
    RunRelay(Loss::Preferred, 250);
    Run(Loss::Alternate, 1000);
    Run(Loss::WithdrawImmediate, 1000);
    Run(Loss::WithdrawConfirmed, 1000);
    Run(Loss::Demote, 1000);
    Run(Loss::LoseReplacement, 1000);
    Run(Loss::LoseLeader, 1000);
#if !OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE
    Run(Loss::WeightedLeader, 1000);
    printf("PASS  simulated gateway weight reverses the election before the external route recovers\n");
#endif
    Run(Loss::Preferred, 1000);
    Run(Loss::Preferred, 250);
    Run(Loss::Preferred, 1000, 10000);
    Run(Loss::Preferred, 250, 10000);
    printf("PASS  stale peer at demotion timeout loses four replies on shutdown and none on rollback\n");
    printf("PASS  asymmetric relay restoration separates data delivery from ACK loss and route recovery\n");
    printf("PASS  relay absorbs four retry expiries while the peer switches border routers over the same MAC hop\n");
    printf("PASS  router promotion briefly removes the child route before the next successful echo\n");
    printf("PASS  after ten idle seconds the peer still misses four replies at 1 Hz and 4 Hz\n");
    printf("PASS  leader loss delays rollback through stale route, partition split and renewed registration\n");
    printf("PASS  failed replacement blocks low route past four failures until equal preference is restored\n");
    printf("PASS  low preference keeps both routes and delivers replies before and after shutdown\n");
    printf("PASS  immediate power loss after withdrawal still costs four replies, peer-confirmed withdrawal loses none\n");
    printf("PASS  peer changes return route after four failures at 1 Hz and 4 Hz, alternate loss and confirmed withdrawal are uninterrupted\n");
    return 0;
}
