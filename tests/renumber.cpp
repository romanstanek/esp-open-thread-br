// Exercise the pinned routing managers and sleepy SLAAC client on an
// independent partition leader. No synthetic Network Data or RAs.
#include <openthread/border_routing.h>
#include <openthread/netdata.h>
#include <openthread/thread_ftd.h>
#include "platform/nexus_core.hpp"
#include "platform/nexus_node.hpp"

using namespace ot;
using namespace ot::Nexus;

static Ip6::Prefix original, replacement;

struct Trace {
    uint32_t retiring, survivor;
    bool silent = false;
    unsigned lastDeadline = 0;
    bool initialA = false, initialB = false, stopped = false;
    unsigned start = 0, withdrawn = 0, deprecated = 0, advertised = 0, expired = 0;
};

static void Observe(const InfraIfPacketInfo &info, std::vector<uint8_t> &bytes, PacketAction &, void *context)
{
    Trace &t = *static_cast<Trace *>(context);
    if (bytes.size() < 56 || bytes[6] != Ip6::kProtoIcmp6 || bytes[40] != Ip6::Icmp6Header::kTypeRouterAdvert)
        return;
    if (info.mSrcNodeId != t.retiring && info.mSrcNodeId != t.survivor) return;
    Ip6::Nd::Icmp6Packet packet;
    packet.Init(bytes.data() + 40, bytes.size() - 40);
    Ip6::Nd::RouterAdvert::RxMessage ra(packet);
    VerifyOrQuit(ra.IsValid());
    const bool retiring = info.mSrcNodeId == t.retiring;
    VerifyOrQuit(!(t.silent && t.stopped && retiring));
    const unsigned now = Core::Get().GetNow().GetValue();
    for (const auto &option : ra) {
        if (option.GetType() != Ip6::Nd::Option::kTypeRouteInfo) continue;
        const auto &rio = static_cast<const Ip6::Nd::RouteInfoOption &>(option);
        VerifyOrQuit(rio.IsValid());
        Ip6::Prefix prefix;
        rio.GetPrefix(prefix);
        const uint32_t lifetime = rio.GetRouteLifetime();
        if (!t.stopped) {
            if (retiring && prefix == original) t.lastDeadline = now + lifetime * 1000;
            if (prefix == original && lifetime > 300) (retiring ? t.initialA : t.initialB) = true;
        } else if (retiring) {
            if (prefix == original) {
                VerifyOrQuit(!lifetime);
                if (!t.withdrawn) t.withdrawn = now;
            }
        } else if (prefix == replacement) {
            VerifyOrQuit(lifetime > 300);
            if (!t.advertised) t.advertised = now;
        } else if (prefix == original) {
            if (!lifetime) {
                // A periodic RA can round the last fraction of a second
                // down to zero before the explicit expiry RA follows.
                VerifyOrQuit(t.deprecated && rio.GetPreference() == NetworkData::kRoutePreferenceLow);
                if (!t.expired) t.expired = now;
            } else if (lifetime <= 300) {
                VerifyOrQuit(!t.expired && rio.GetPreference() == NetworkData::kRoutePreferenceLow);
                if (!t.deprecated) t.deprecated = now;
                const unsigned remaining = now - t.deprecated + lifetime * 1000;
                VerifyOrQuit(remaining > 299000 && remaining <= 300000);
            } else {
                VerifyOrQuit(!t.deprecated);
            }
        }
    }
}

static void Start(Node &node, const Ip6::Prefix &prefix, otRoutePreference preference)
{
    auto *ot = &node.GetInstance();
    SuccessOrQuit(otBorderRoutingInit(ot, 1, true));
    SuccessOrQuit(otBorderRoutingSetOmrConfig(ot, OT_BORDER_ROUTING_OMR_CONFIG_CUSTOM, &prefix, preference));
    SuccessOrQuit(otBorderRoutingSetEnabled(ot, true));
}

static bool Favored(Node &node, const Ip6::Prefix &expected)
{
    Ip6::Prefix prefix;
    otRoutePreference preference;
    SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(&node.GetInstance(), &prefix, &preference));
    return prefix == expected;
}

static bool Published(Node &leader, const Ip6::Prefix &prefix, uint16_t owner)
{
    otNetworkDataIterator it = OT_NETWORK_DATA_ITERATOR_INIT;
    otBorderRouterConfig config;
    bool found = false;
    otError error;
    while ((error = otNetDataGetNextOnMeshPrefix(&leader.GetInstance(), &it, &config)) == OT_ERROR_NONE) {
        if (AsCoreType(&config.mPrefix) != prefix) continue;
        VerifyOrQuit(config.mOnMesh && config.mStable && config.mSlaac && config.mPreferred &&
                     !found && config.mRloc16 == owner);
        found = true;
    }
    VerifyOrQuit(error == OT_ERROR_NOT_FOUND);
    return found;
}

enum AddressState { Absent, Deprecated, Preferred };

static AddressState Address(Node &child, const Ip6::Prefix &prefix, Ip6::Address *copy = nullptr)
{
    AddressState state = Absent;
    for (auto *addr = otIp6GetUnicastAddresses(&child.GetInstance()); addr; addr = addr->mNext) {
        if (!AsCoreType(&addr->mAddress).MatchesPrefix(prefix)) continue;
        VerifyOrQuit(state == Absent && addr->mValid && addr->mAddressOrigin == OT_ADDRESS_ORIGIN_SLAAC);
        if (copy) *copy = AsCoreType(&addr->mAddress);
        state = addr->mPreferred ? Preferred : Deprecated;
    }
    return state;
}

// Retain the actual addresses across SLAAC removal, never pointers into
// the child's mutable unicast list. Anchor all probes to one mesh-local EID.
struct Probes {
    Ip6::Address oldAddr, newAddr, source;
    unsigned sent = 0, delay[5]{};
    uint16_t id = 0;

    void Send(Node &leader, uint16_t next)
    {
        id = next;
        sent = Core::Get().GetNow().GetValue();
        leader.SendEchoRequest(id % 2 ? oldAddr : newAddr, id, 8, 64, &source);
    }
};

static void Reply(void *context, otMessage *, const otMessageInfo *info, const otIcmp6Header *header)
{
    const auto &icmp = *AsCoreTypePtr(header);
    if (icmp.GetType() != Ip6::Icmp6Header::kTypeEchoReply) return;
    auto &p = *static_cast<Probes *>(context);
    VerifyOrQuit(icmp.GetId() == p.id && p.id != 3 && !p.delay[p.id]);
    VerifyOrQuit(AsCoreType(&info->mPeerAddr) == (p.id % 2 ? p.oldAddr : p.newAddr));
    VerifyOrQuit(AsCoreType(&info->mSockAddr) == p.source);
    p.delay[p.id] = Core::Get().GetNow().GetValue() - p.sent;
}

int main(int argc, char **argv)
{
    const bool cut = argc == 2 && !strcmp(argv[1], "--power-cut");
    VerifyOrQuit(argc == 1 || cut);
    Core sim;
    Node &leader = sim.CreateNode(), &a = sim.CreateNode(), &b = sim.CreateNode(), &child = sim.CreateNode();
    sim.AdvanceTime(0);
    AllowLinkBetween(leader, a);
    AllowLinkBetween(leader, b);
    AllowLinkBetween(a, b);
    AllowLinkBetween(leader, child);
    leader.Form();
    sim.AdvanceTime(15000);
    VerifyOrQuit(leader.Get<Mle::Mle>().IsLeader());
    for (Node *node : {&a, &b}) {
        node->Join(leader, Node::kAsFtd);
        for (unsigned i = 0; i < 200 && !node->Get<Mle::Mle>().IsRouter(); ++i) sim.AdvanceTime(1000);
        VerifyOrQuit(node->Get<Mle::Mle>().IsRouter());
    }
    child.Join(leader, Node::kAsSed);
    SuccessOrQuit(child.Get<DataPollSender>().SetExternalPollPeriod(5000));
    sim.AdvanceTime(20000);
    VerifyOrQuit(child.Get<Mle::Mle>().IsChild() && !otThreadGetLinkMode(&child.GetInstance()).mRxOnWhenIdle);
    SuccessOrQuit(original.FromString("fd11:1111::/64"));
    SuccessOrQuit(replacement.FromString("fd22:2222::/64"));
    Trace trace{a.GetId(), b.GetId()};
    trace.silent = cut;
    const auto aRloc = otThreadGetRloc16(&a.GetInstance());
    const auto bRloc = otThreadGetRloc16(&b.GetInstance());
    sim.SetInfraIfImpairmentHook(Observe, &trace);
    Start(a, original, OT_ROUTE_PREFERENCE_HIGH);
    sim.AdvanceTime(60000);
    VerifyOrQuit(trace.initialA && Address(child, original) == Preferred);
    Start(b, replacement, OT_ROUTE_PREFERENCE_LOW);
    sim.AdvanceTime(60000);
    VerifyOrQuit(trace.initialB && Favored(a, original) && Favored(b, original));
    VerifyOrQuit(Published(leader, original, aRloc) && !Published(leader, replacement, bRloc));
    Probes probes;
    probes.source = leader.Get<Mle::Mle>().GetMeshLocalEid();
    VerifyOrQuit(Address(child, original, &probes.oldAddr) == Preferred && Address(child, replacement) == Absent);
    Ip6::Icmp::Handler handler(Reply, &probes);
    SuccessOrQuit(leader.Get<Ip6::Icmp>().RegisterHandler(handler));

    // In the silent case A cannot send its final RA or remove Network Data.
    otRouterInfo info{};
    SuccessOrQuit(otThreadGetRouterInfo(&leader.GetInstance(), aRloc, &info));
    VerifyOrQuit(info.mLinkEstablished);
    unsigned lost = 0, released = 0, unpublished = 0;
    trace.stopped = true;
    trace.start = sim.GetNow().GetValue();
    if (cut) {
        a.SetPowered(false);
    } else {
        SuccessOrQuit(otBorderRoutingSetEnabled(&a.GetInstance(), false));
    }
    unsigned deprecated = 0, preferred = 0, removed = 0;
    unsigned offset = 0;
    for (unsigned elapsed = 100; elapsed <= offset + 390000; elapsed += 100) {
        sim.AdvanceTime(100);
        VerifyOrQuit(leader.Get<Mle::Mle>().IsLeader() && (cut ? !a.IsPowered() : a.Get<Mle::Mle>().IsRouter()) &&
                     b.Get<Mle::Mle>().IsRouter() && child.Get<Mle::Mle>().IsChild());
        if (cut) {
            otError status = otThreadGetRouterInfo(&leader.GetInstance(), aRloc, &info);
            if (status == OT_ERROR_NOT_FOUND) {
                VerifyOrQuit(lost);
                if (!released) released = elapsed;
            } else {
                VerifyOrQuit(status == OT_ERROR_NONE && !released);
                if (!info.mLinkEstablished && !lost) lost = elapsed;
                if (lost) VerifyOrQuit(!info.mLinkEstablished);
            }
            if (!Published(leader, original, aRloc)) {
                if (!unpublished) unpublished = elapsed;
            } else {
                VerifyOrQuit(!unpublished);
            }
        }
        AddressState old = Address(child, original);
        if (deprecated) VerifyOrQuit(old != Preferred);
        if (removed) VerifyOrQuit(old == Absent);
        if (old == Deprecated && !deprecated) deprecated = elapsed;
        if (old == Absent && !removed) {
            VerifyOrQuit(deprecated);
            removed = elapsed;
        }
        AddressState current = Address(child, replacement);
        if (preferred) VerifyOrQuit(current == Preferred);
        if (current == Preferred && !preferred) preferred = elapsed;
        if (cut && !offset) {
            VerifyOrQuit(!trace.withdrawn && elapsed <= 360000);
            if (!preferred) continue;
            offset = elapsed;
        }
        unsigned since = elapsed - offset;
        if (since == 60000) {
            VerifyOrQuit(cut ? !trace.withdrawn : trace.withdrawn && trace.withdrawn - trace.start <= 100);
            VerifyOrQuit(trace.advertised && trace.deprecated && preferred && deprecated);
            VerifyOrQuit(Favored(b, replacement) && Published(leader, replacement, bRloc) && !Published(leader, original, aRloc));
            VerifyOrQuit(old == Deprecated && Address(child, replacement, &probes.newAddr) == Preferred);
            probes.Send(leader, 1);
        } else if (since == 70000) {
            VerifyOrQuit(probes.delay[1] && old == Deprecated && current == Preferred);
            probes.Send(leader, 2);
        } else if (since == 80000) {
            VerifyOrQuit(probes.delay[2] && old == Deprecated && current == Preferred);
        } else if (since == 330000) {
            VerifyOrQuit(trace.expired && old == Absent && current == Preferred);
            probes.Send(leader, 3);
        } else if (since == 340000) {
            VerifyOrQuit(!probes.delay[3]);
            probes.Send(leader, 4);
        } else if (since == 350000) {
            VerifyOrQuit(probes.delay[4]);
        }
    }
    SuccessOrQuit(leader.Get<Ip6::Icmp>().UnregisterHandler(handler));
    VerifyOrQuit(trace.expired && trace.expired - trace.deprecated >= 299000 &&
                 trace.expired - trace.deprecated <= 310000);
    VerifyOrQuit(removed && removed - deprecated >= 299900 && removed - deprecated <= 300100);
    VerifyOrQuit(Favored(b, replacement) && Published(leader, replacement, bRloc) && !Published(leader, original, aRloc));
    VerifyOrQuit(Address(child, original) == Absent && Address(child, replacement) == Preferred);
    if (cut) {
        VerifyOrQuit(!trace.withdrawn && offset && released && unpublished && trace.lastDeadline > trace.start);
        printf("detection ms link_lost=%u released=%u unpublished=%u last_rio_remaining=%u\n",
               lost, released, unpublished, trace.lastDeadline - trace.start);
        printf("power-cut ms new_rio=%u old_rio_low=%u old_rio_zero=%u new_slaac=%u old_slaac_low=%u old_slaac_gone=%u\n",
               trace.advertised - trace.start, trace.deprecated - trace.start,
               trace.expired - trace.start, preferred, deprecated, removed);
        puts("PASS  silent power cut replaces the OMR and restores sleepy peer reachability without withdrawal");
        return 0;
    }
    printf("renumber ms withdrawal=%u new_rio=%u old_rio_low=%u old_rio_zero=%u new_slaac=%u old_slaac_low=%u old_slaac_gone=%u\n",
           trace.withdrawn - trace.start, trace.advertised - trace.start, trace.deprecated - trace.start,
           trace.expired - trace.start, preferred, deprecated, removed);
    puts("PASS  two border routers replace the OMR, withdraw RIOs and renumber a sleepy child");
    printf("renumber echo ms overlap_old=%u overlap_new=%u expired_new=%u\n",
           probes.delay[1], probes.delay[2], probes.delay[4]);
    puts("PASS  sleepy child answers both OMR addresses during overlap and only the new address after expiry");
    return 0;
}
