// Exercise the peer's Thread return path independently of host gateway selection.
#include <openthread/link.h>
#include "platform/nexus_core.hpp"
#include "platform/nexus_node.hpp"
#include "thread/network_data_local.hpp"
#include "thread/network_data_notifier.hpp"
#include "thread/neighbor_table.hpp"

namespace ot {
namespace Nexus {

static void Publish(Node &node)
{
    NetworkData::OnMeshPrefixConfig mesh;
    mesh.Clear();
    SuccessOrQuit(mesh.GetPrefix().FromString("fd01::/64"));
    mesh.mStable = mesh.mOnMesh = mesh.mPreferred = mesh.mSlaac = true;
    mesh.mPreference = NetworkData::kRoutePreferenceLow;
    SuccessOrQuit(node.Get<NetworkData::Local>().AddOnMeshPrefix(mesh));

    NetworkData::ExternalRouteConfig route;
    route.Clear();
    SuccessOrQuit(route.GetPrefix().FromString("fc00::/7"));
    route.mStable = true;
    route.mPreference = NetworkData::kRoutePreferenceMedium;
    SuccessOrQuit(node.Get<NetworkData::Local>().AddHasRoutePrefix(route));
    node.Get<NetworkData::Notifier>().HandleServerDataUpdated();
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

enum class Loss { Alternate, Preferred, WithdrawFirst };

static void Run(Loss loss, uint32_t interval)
{
    Core sim;
    Node &a = sim.CreateNode();
    Node &b = sim.CreateNode();
    Node &peer = sim.CreateNode();
    sim.AdvanceTime(0);
    a.Form();
    sim.AdvanceTime(13000);
    b.Join(a);
    peer.Join(a);
    sim.AdvanceTime(200000);
    VerifyOrQuit(b.Get<Mle::Mle>().IsRouter() && peer.Get<Mle::Mle>().IsRouter());
    Publish(a);
    Publish(b);
    sim.AdvanceTime(10000);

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
    bool loseA = loss == Loss::Alternate ? !preferA : preferA;
    Node &lost = loseA ? a : b;
    Node &live = loseA ? b : a;
    uint16_t survivor = live.Get<Mle::Mle>().GetRloc16();
    // Stand in for the wired host at the surviving router. Requests always
    // enter through this node, even while the peer chooses the old route.
    Address(live, "fd02::5678", src);
    uint16_t reply = 0;
    Ip6::Icmp::Handler handler(Reply, &reply);
    SuccessOrQuit(live.Get<Ip6::Icmp>().RegisterHandler(handler));
    if (loss == Loss::WithdrawFirst)
    {
        Ip6::Prefix prefix;
        SuccessOrQuit(prefix.FromString("fc00::/7"));
        SuccessOrQuit(lost.Get<NetworkData::Local>().RemoveHasRoutePrefix(prefix));
        lost.Get<NetworkData::Notifier>().HandleServerDataUpdated();
        for (unsigned i = 0; i < 100 && next() != survivor; ++i)
            sim.AdvanceTime(100);
        VerifyOrQuit(next() == survivor);
    }
    printf("lost=%04x survivor=%04x interval_ms=%u withdraw=%d\n",
           lost.Get<Mle::Mle>().GetRloc16(), survivor, interval, loss == Loss::WithdrawFirst);
    lost.SetPowered(false);
    auto expiries = [&]() { return otLinkGetCounters(&peer.GetInstance())->mTxDirectMaxRetryExpiry; };
    for (uint16_t i = 1; i <= 5; ++i)
    {
        uint16_t before = next();
        uint32_t previous = expiries();
        live.SendEchoRequest(dst, i, 0, 64, &src);
        sim.AdvanceTime(interval);
        auto *neighbor = peer.Get<NeighborTable>().FindNeighbor(old);
        printf("probe=%u route=%04x after=%04x failures=%d reply=%u\n", i, before, next(),
               neighbor ? neighbor->GetLinkFailures() : -1, reply);
        bool missed = loss == Loss::Preferred && i <= 4;
        VerifyOrQuit(expiries() - previous == (missed ? 1u : 0u));
        if (missed)
        {
            VerifyOrQuit(before == old && reply == 0);
            VerifyOrQuit(neighbor && neighbor->GetLinkFailures() == i);
            VerifyOrQuit(next() == (i < 4 ? old : survivor));
        }
        else
        {
            VerifyOrQuit(before == survivor && next() == survivor && reply == i);
        }
    }
    SuccessOrQuit(live.Get<Ip6::Icmp>().UnregisterHandler(handler));
}
} // namespace Nexus
} // namespace ot

int main()
{
    using namespace ot::Nexus;
    Run(Loss::Alternate, 1000);
    Run(Loss::WithdrawFirst, 1000);
    Run(Loss::Preferred, 1000);
    Run(Loss::Preferred, 250);
    printf("PASS  peer changes return route after four failures at 1 Hz and 4 Hz, alternate loss and confirmed withdrawal are uninterrupted\n");
    return 0;
}
