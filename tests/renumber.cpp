// Exercise the pinned routing managers and sleepy SLAAC client on an
// independent partition leader. No synthetic Network Data or RAs.
#include <cstdlib>
#include <openthread/border_routing.h>
#include <openthread/netdata.h>
#include <openthread/dataset.h>
#include <openthread/trel.h>
#include <openthread/thread_ftd.h>
#include "platform/nexus_core.hpp"
#include "platform/nexus_node.hpp"

using namespace ot;
using namespace ot::Nexus;

static Ip6::Prefix original, replacement;

struct Trace {
    uint32_t retiring, survivor;
    bool silent = false, healthy = false;
    unsigned lastDeadline = 0, lastNew = 0;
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
        if (t.healthy && t.start) {
            VerifyOrQuit(prefix != replacement && (prefix != original || lifetime > 300));
        }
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
            t.lastNew = now;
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
    Ip6::Address oldAddr, newAddr, source, target;
    static constexpr unsigned kCount = 14;
    unsigned sent = 0, delay[kCount]{};
    bool received[kCount]{}; // A valid echo can return in the same simulated millisecond.
    uint16_t id = 0;

    void Send(Node &leader, uint16_t next, const Ip6::Address *other = nullptr)
    {
        VerifyOrQuit(next < kCount && !received[next]);
        id = next;
        sent = Core::Get().GetNow().GetValue();
        target = other ? *other : (id % 2 ? oldAddr : newAddr);
        leader.SendEchoRequest(target, id, 8, 64, &source);
    }
};

static void Reply(void *context, otMessage *, const otMessageInfo *info, const otIcmp6Header *header)
{
    const auto &icmp = *AsCoreTypePtr(header);
    if (icmp.GetType() != Ip6::Icmp6Header::kTypeEchoReply) return;
    auto &p = *static_cast<Probes *>(context);
    VerifyOrQuit(icmp.GetId() == p.id && p.id != 3 && p.id != 5 && p.id != 10 && !p.received[p.id]);
    VerifyOrQuit(AsCoreType(&info->mPeerAddr) == p.target);
    VerifyOrQuit(AsCoreType(&info->mSockAddr) == p.source);
    p.received[p.id] = true;
    p.delay[p.id] = Core::Get().GetNow().GetValue() - p.sent;
}

#include "cable.hpp"
#include "rio_loss.hpp"
#include "renumber_restore.hpp"

int main(int argc, char **argv)
{
    bool radioOnly = argc >= 2 && !strcmp(argv[1], "--radio-only");
    if (radioOnly) { --argc; ++argv; }
    unsigned latePoll = 0;
    if (argc == 7 && !strcmp(argv[4], "--late-poll-ms")) {
        if (!strcmp(argv[5], "1000")) latePoll = 1000;
        else if (!strcmp(argv[5], "5000")) latePoll = 5000;
        else if (!strcmp(argv[5], "8000")) latePoll = 8000;
        else return 2;
        argv[4] = argv[6];
        argc -= 2;
    }
    GapRetry retry = GapRetry::None;
    if (argc == 5 && !strcmp(argv[4], "--probe-gap")) retry = GapRetry::Ready;
    if (argc == 5 && !strcmp(argv[4], "--gap-delayed")) retry = GapRetry::Delayed;
    if (argc == 5 && !strcmp(argv[4], "--gap-rio")) retry = GapRetry::Advertisement;
    if (argc == 5 && !strcmp(argv[4], "--gap-rio-wait")) retry = GapRetry::AfterPoll;
    if (latePoll && argc == 5 && !strcmp(argv[4], "--gap-rio-period")) retry = GapRetry::Configured;
    if (latePoll && argc == 5 && !strcmp(argv[4], "--rio-ten")) retry = GapRetry::Ten;
    if (latePoll && argc == 5 && !strcmp(argv[4], "--rio-bounded")) retry = GapRetry::Bounded;
    if (latePoll && argc == 5 && !strcmp(argv[4], "--rio-report")) retry = GapRetry::Report;
    if (latePoll && argc == 5 && !strcmp(argv[4], "--rio-denied")) retry = GapRetry::Denied;
    if (latePoll && retry != GapRetry::Advertisement && retry != GapRetry::AfterPoll &&
        retry != GapRetry::Configured && retry != GapRetry::Ten && retry != GapRetry::Bounded &&
        retry != GapRetry::Report && retry != GapRetry::Denied) return 2;
    const bool probeGap = retry != GapRetry::None;
    const bool secondCut = probeGap || (argc == 5 && !strcmp(argv[4], "--second-cut"));
    if (secondCut) --argc;
    const bool steer = argc == 4 && !strcmp(argv[3], "--steer-a");
    const bool viaA = steer || (argc == 4 && !strcmp(argv[3], "--via-a"));
    if (viaA) --argc;
    if (secondCut && !viaA) return 2;
    const bool powerTrial = argc == 3 && !strcmp(argv[1], "--power-cut");
    const bool wiredReturn = powerTrial && (!strcmp(argv[2], "--wired-auto") || !strcmp(argv[2], "--wired-high"));
    if (viaA && !wiredReturn) return 2;
    const bool overlap = wiredReturn || (powerTrial && (!strcmp(argv[2], "--overlap-auto") ||
                                                        !strcmp(argv[2], "--overlap-high")));
    const bool restoreAuto = powerTrial && (!strcmp(argv[2], "--restore-auto") || !strcmp(argv[2], "--overlap-auto") ||
                                            !strcmp(argv[2], "--wired-auto"));
    if (probeGap && !restoreAuto) return 2;
    const bool restore = overlap || restoreAuto || (powerTrial && !strcmp(argv[2], "--restore-high"));
    const bool throughDeadline = restore || (powerTrial && !strcmp(argv[2], "--through-deadline"));
    if (throughDeadline) --argc;
    const char *takeover = nullptr;
    if (argc == 6 && !strcmp(argv[2], "--takeover")) {
        takeover = argv[3];
        VerifyOrQuit(!strcmp(takeover, "child") || !strcmp(takeover, "advertised") ||
                     !strcmp(takeover, "report") || !strcmp(takeover, "denied") || !strcmp(takeover, "late") ||
                     !strcmp(takeover, "single") || !strcmp(takeover, "limited") || !strcmp(takeover, "train") ||
                     !strcmp(takeover, "cold") ||
                     !strcmp(takeover, "upstream") || !strcmp(takeover, "registered") || !strcmp(takeover, "settled"));
    }
    unsigned pollMs = 5000, phaseMs = 0;
    if (argc == 8 && !strcmp(argv[6], "--phase-ms")) {
        char *end = nullptr;
        long value = std::strtol(argv[7], &end, 10);
        VerifyOrQuit(end != argv[7] && !*end && value >= 0 && value < 500 && value % 100 == 0);
        phaseMs = static_cast<unsigned>(value);
        argc -= 2;
    }
    if (argc == 6 && (takeover || !strcmp(argv[2], "--offset-ms")) && !strcmp(argv[4], "--poll-ms")) {
        char *end = nullptr;
        long value = std::strtol(argv[5], &end, 10);
        VerifyOrQuit(end != argv[5] && !*end && value >= 250 && value <= 5000);
        pollMs = static_cast<unsigned>(value);
        argc -= takeover ? 4 : 2;
    }
    bool sweep = argc == 4 && !strcmp(argv[2], "--offset-ms");
    int offsetMs = 0;
    if (sweep) {
        char *end = nullptr;
        long value = std::strtol(argv[3], &end, 10);
        VerifyOrQuit(end != argv[3] && !*end && value >= -5000 && value <= 2000 && value % 100 == 0);
        offsetMs = static_cast<int>(value);
        argc -= 2;
    }
    auto mode = [&](const char *name) { return argc == 2 && !strcmp(argv[1], name); };
    const bool rioLoss = mode("--rio-loss") || mode("--rio-solicit");
    const bool wired = mode("--cable-wired") || mode("--cable-high-wired");
    VerifyOrQuit(!sweep || wired);
    VerifyOrQuit(!takeover || wired);
    const bool custom = mode("--cable-high") || mode("--cable-high-wired");
    const bool cable = rioLoss || wired || custom || mode("--cable");
    VerifyOrQuit(!cable || radioOnly);
    const bool asymmetric = mode("--one-way");
    const bool stagger = mode("--stagger") || mode("--stagger-live");
    const bool five = asymmetric || stagger || mode("--five") || mode("--five-live");
    const bool healthy = asymmetric || mode("--healthy") || mode("--five-live") || mode("--stagger-live");
    const bool fromLeader = five || healthy || mode("--both") || mode("--leader");
    const bool fromB = five || healthy || mode("--both") || mode("--survivor");
    const bool probing = fromLeader || fromB;
    const bool cut = !healthy && (probing || mode("--power-cut"));
    VerifyOrQuit((argc == 1 || cut || healthy || cable) && (!asymmetric || radioOnly));
    Core sim;
    Node &leader = sim.CreateNode(), &a = sim.CreateNode(), &b = sim.CreateNode(), &child = sim.CreateNode();
    Node *lan = wired || rioLoss || wiredReturn ? &sim.CreateNode() : nullptr;
    sim.AdvanceTime(0);
#if OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE
    if (radioOnly) {
        if (lan) otTrelSetEnabled(&lan->GetInstance(), false);
        for (Node *node : {&leader, &a, &b, &child}) otTrelSetEnabled(&node->GetInstance(), false);
    }
#else
    VerifyOrQuit(radioOnly);
#endif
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
    SuccessOrQuit(child.Get<DataPollSender>().SetExternalPollPeriod(pollMs));
    VerifyOrQuit(child.Get<DataPollSender>().GetExternalPollPeriod() == pollMs);
    if (sweep || takeover) printf("external_poll_ms=%u\n", pollMs);
    sim.AdvanceTime(20000);
    VerifyOrQuit(child.Get<Mle::Mle>().IsChild() && !otThreadGetLinkMode(&child.GetInstance()).mRxOnWhenIdle);
    SuccessOrQuit(original.FromString("fd11:1111::/64"));
    SuccessOrQuit(replacement.FromString("fd22:2222::/64"));
    Trace trace{a.GetId(), b.GetId()};
    trace.silent = cut;
    const auto aRloc = otThreadGetRloc16(&a.GetInstance());
    const auto bRloc = otThreadGetRloc16(&b.GetInstance());
    sim.SetInfraIfImpairmentHook(Observe, &trace);
    if ((cable && !custom) || restoreAuto) {
        SuccessOrQuit(otBorderRoutingInit(&a.GetInstance(), 1, true));
        SuccessOrQuit(otBorderRoutingGetOmrPrefix(&a.GetInstance(), &original));
        SuccessOrQuit(otBorderRoutingSetEnabled(&a.GetInstance(), true));
    } else Start(a, original, OT_ROUTE_PREFERENCE_HIGH);
    sim.AdvanceTime(60000);
    VerifyOrQuit(trace.initialA && Address(child, original) == Preferred);
    if ((cable && !custom) || restoreAuto) {
        SuccessOrQuit(otBorderRoutingInit(&b.GetInstance(), 1, true));
        SuccessOrQuit(otBorderRoutingGetOmrPrefix(&b.GetInstance(), &replacement));
        VerifyOrQuit(original != replacement);
        SuccessOrQuit(otBorderRoutingSetEnabled(&b.GetInstance(), true));
    } else Start(b, replacement, OT_ROUTE_PREFERENCE_LOW);
    sim.AdvanceTime(30000);

    otOperationalDatasetTlvs saved{};
    if (restore) {
        SuccessOrQuit(otDatasetGetActiveTlvs(&a.GetInstance(), &saved));
        printf("prefix old=%s new=%s\n", original.ToString().AsCString(), replacement.ToString().AsCString());
    }

    // Match the proposed CLI trial. The senders need no indication of the fault.
    struct Echoes {
        uint16_t base;
        Ip6::Address target;
        unsigned mask = 0, sent = 0;

        void Send(Node &node, unsigned ms, unsigned phase)
        {
            VerifyOrQuit(ms == phase + sent * 5000);
            node.SendEchoRequest(target, base + sent, 8, 64);
            ++sent;
        }
    };
    const auto target = a.Get<Mle::Mle>().GetMeshLocalRloc();
    Echoes left{100, target}, right{200, target};
    auto record = [](void *context, otMessage *, const otMessageInfo *info, const otIcmp6Header *header) {
        const auto &icmp = *AsCoreTypePtr(header);
        if (icmp.GetType() != Ip6::Icmp6Header::kTypeEchoReply) return;
        auto &seen = *static_cast<Echoes *>(context);
        unsigned index = icmp.GetId() - seen.base;
        VerifyOrQuit(index < 11 && !(seen.mask & (1u << index)) && AsCoreType(&info->mPeerAddr) == seen.target);
        seen.mask |= 1u << index;
    };
    Ip6::Icmp::Handler first(record, &left), second(record, &right);
    if (fromLeader) SuccessOrQuit(leader.Get<Ip6::Icmp>().RegisterHandler(first));
    if (fromB) SuccessOrQuit(b.Get<Ip6::Icmp>().RegisterHandler(second));
    auto tick = [&](unsigned ms) {
        if (!probing || ms >= (five ? 55000u : 50000u)) return;
        if (fromLeader && ms % 5000 == 1000) left.Send(leader, ms, 1000);
        if (fromB && ms % 5000 == (stagger ? 3500u : 1000u)) right.Send(b, ms, stagger ? 3500 : 1000);
    };
    for (unsigned ms = 0; ms < 30000; ms += 100) {
        tick(ms);
        sim.AdvanceTime(100);
    }
    VerifyOrQuit(left.mask == (fromLeader ? 63u : 0u) && right.mask == (fromB ? 63u : 0u));
    VerifyOrQuit(trace.initialB && Favored(a, original) && Favored(b, original));
    VerifyOrQuit(Published(leader, original, aRloc) && !Published(leader, replacement, bRloc));
    Probes probes;
    probes.source = leader.Get<Mle::Mle>().GetMeshLocalEid();
    VerifyOrQuit(Address(child, original, &probes.oldAddr) == Preferred && Address(child, replacement) == Absent);
    Ip6::Icmp::Handler handler(Reply, &probes);
    if (!probing) SuccessOrQuit(leader.Get<Ip6::Icmp>().RegisterHandler(handler));

    if (cable) {
        if (rioLoss) RioLoss(sim, a, b, child, probes.oldAddr, *lan, mode("--rio-solicit"));
        else Cable(sim, leader, a, b, child, probes, custom, lan, offsetMs, pollMs, phaseMs, takeover);
        SuccessOrQuit(leader.Get<Ip6::Icmp>().UnregisterHandler(handler));
        return 0;
    }

    // In the silent case A cannot send its final RA or remove Network Data.
    otRouterInfo info{};
    SuccessOrQuit(otThreadGetRouterInfo(&leader.GetInstance(), aRloc, &info));
    VerifyOrQuit(info.mLinkEstablished && info.mLinkQualityOut);
    SuccessOrQuit(otThreadGetRouterInfo(&b.GetInstance(), aRloc, &info));
    VerifyOrQuit(info.mLinkEstablished && info.mLinkQualityOut);
#if OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE
    VerifyOrQuit(otTrelIsEnabled(&a.GetInstance()) == !radioOnly &&
                 otTrelIsEnabled(&b.GetInstance()) == !radioOnly);
#endif
    unsigned lost = 0, released = 0, unpublished = 0;
    auto retries = [](Node &n) { return otLinkGetCounters(&n.GetInstance())->mTxDirectMaxRetryExpiry; };
    unsigned beforeLeft = retries(leader), beforeRight = retries(b);
    unsigned leaderZero = 0, survivorZero = 0;
    trace.stopped = !healthy;
    trace.healthy = healthy;
    if (healthy) trace.initialA = trace.initialB = false; // Require fresh RIOs from both.
    trace.start = sim.GetNow().GetValue();
    struct Loss { uint32_t id; unsigned frames = 0, acks = 0; } loss{a.GetId()};
    if (asymmetric) {
        sim.SetRadioImpairmentHook([](const RadioPacketInfo &packet, std::vector<uint8_t> &,
                                     PacketAction &action, void *context) {
            auto &stats = *static_cast<Loss *>(context);
            if (packet.mTxNodeId != stats.id) return;
            action.mDrop = true;
            ++(packet.mIsAck ? stats.acks : stats.frames);
        }, &loss);
    } else if (cut) {
        printf("tap cut_ms=%u\n", trace.start);
        a.SetPowered(false);
    } else if (!healthy) {
        SuccessOrQuit(otBorderRoutingSetEnabled(&a.GetInstance(), false));
    }
    unsigned deprecated = 0, preferred = 0, removed = 0;
    unsigned offset = 0;
    for (unsigned elapsed = 100; elapsed <= offset + 390000; elapsed += 100) {
        tick(elapsed + 29900);
        sim.AdvanceTime(100);
        if (asymmetric && elapsed == 25000) {
            VerifyOrQuit(left.mask == 63 && right.mask == 63);
            sim.SetRadioImpairmentHook(nullptr);
            VerifyOrQuit(loss.frames && loss.acks);
        }
        if (cut && elapsed == 26000) {
            printf("retry counts leader_retries=%u survivor_retries=%u\n",
                   retries(leader) - beforeLeft, retries(b) - beforeRight);
        }
        if (probing && elapsed == 26000) {
            unsigned count = five ? 11 : 10;
            VerifyOrQuit(left.sent == (fromLeader ? count : 0) && right.sent == (fromB ? count : 0));
            if (!asymmetric) {
                unsigned expected = healthy ? (1u << count) - 1 : 63;
                VerifyOrQuit(left.mask == (fromLeader ? expected : 0) && right.mask == (fromB ? expected : 0));
            }
        }
        // Allow queued echoes to drain after the radio path recovers.
        if (probing && elapsed == (asymmetric ? 360000u : 26000u)) {
            if (fromLeader) SuccessOrQuit(leader.Get<Ip6::Icmp>().UnregisterHandler(first));
            if (fromB) SuccessOrQuit(b.Get<Ip6::Icmp>().UnregisterHandler(second));
            SuccessOrQuit(leader.Get<Ip6::Icmp>().RegisterHandler(handler));
        }
        VerifyOrQuit(leader.Get<Mle::Mle>().IsLeader() && (cut ? !a.IsPowered() : a.Get<Mle::Mle>().IsRouter()) &&
                     b.Get<Mle::Mle>().IsRouter() && child.Get<Mle::Mle>().IsChild());
        if (healthy || cut) {
            auto observeLink = [&](Node &node, unsigned &zero) {
                otRouterInfo router{};
                otError err = otThreadGetRouterInfo(&node.GetInstance(), aRloc, &router);
                VerifyOrQuit(err == OT_ERROR_NONE || (cut && err == OT_ERROR_NOT_FOUND));
                if (!zero && err == OT_ERROR_NONE && !router.mLinkQualityOut) zero = elapsed;
                if (healthy && (!asymmetric || elapsed >= 300000))
                    VerifyOrQuit(router.mLinkEstablished && router.mLinkQualityIn && router.mLinkQualityOut);
            };
            observeLink(leader, leaderZero);
            observeLink(b, survivorZero);
        }
        if (healthy) {
            VerifyOrQuit(Published(leader, original, aRloc) && !Published(leader, replacement, bRloc));
            VerifyOrQuit(Address(child, original) == Preferred && Address(child, replacement) == Absent);
            if (elapsed == 370000) probes.Send(leader, 1);
            continue;
        }
        if (cut) {
            otError status = otThreadGetRouterInfo(&leader.GetInstance(), aRloc, &info);
            if (status == OT_ERROR_NOT_FOUND) {
                VerifyOrQuit(lost || leaderZero);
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
            VerifyOrQuit(probes.received[1] && old == Deprecated && current == Preferred);
            probes.Send(leader, 2);
        } else if (since == 80000) {
            VerifyOrQuit(probes.received[2] && old == Deprecated && current == Preferred);
            if (overlap) {
                VerifyOrQuit(!trace.withdrawn && !trace.expired && trace.deprecated && deprecated && !removed);
                printf("overlap old_slaac_low_ms=%u new_slaac_ms=%u old_rio_low_ms=%u\n",
                       trace.start + deprecated, trace.start + preferred, trace.deprecated);
                Restore(sim, leader, a, b, child, probes, saved, restoreAuto, radioOnly,
                        trace.start + deprecated, lan, viaA, steer, secondCut, retry, latePoll);
                SuccessOrQuit(leader.Get<Ip6::Icmp>().UnregisterHandler(handler));
                return 0;
            }
        } else if (since == 330000) {
            VerifyOrQuit(trace.expired && old == Absent && current == Preferred);
            probes.Send(leader, 3);
        } else if (since == 340000) {
            VerifyOrQuit(!probes.received[3]);
            probes.Send(leader, 4);
        } else if (since == 350000) {
            VerifyOrQuit(probes.received[4]);
        }
    }
    if (throughDeadline) {
        // Wait for an actual survivor RA past the failed advertiser's
        // independent lifetime. The periodic interval is at most 195 s.
        const unsigned limit = trace.lastDeadline + 10000;
        auto check = [&]() {
            VerifyOrQuit(!a.IsPowered() && leader.Get<Mle::Mle>().IsLeader() && b.Get<Mle::Mle>().IsRouter());
            VerifyOrQuit(child.Get<Mle::Mle>().IsChild() && !otThreadGetLinkMode(&child.GetInstance()).mRxOnWhenIdle);
            VerifyOrQuit(Favored(b, replacement) && Published(leader, replacement, bRloc) &&
                         !Published(leader, original, aRloc));
            for (Node *node : {&b, &child}) {
                Ip6::Address addr;
                VerifyOrQuit(Address(*node, original) == Absent && Address(*node, replacement, &addr) == Preferred);
                if (node == &child) VerifyOrQuit(addr == probes.newAddr);
            }
        };
        VerifyOrQuit(trace.expired && trace.expired < trace.lastDeadline && trace.lastDeadline > trace.start);
        while (trace.lastNew < limit) {
            check();
            VerifyOrQuit(sim.GetNow().GetValue() < limit + 200000);
            sim.AdvanceTime(1000);
        }
        check();
        probes.Send(leader, 5);
        sim.AdvanceTime(10000);
        VerifyOrQuit(!probes.received[5]);
        probes.Send(leader, 6);
        sim.AdvanceTime(10000);
        VerifyOrQuit(probes.received[6]);
        check();
        Ip6::Address survivor;
        VerifyOrQuit(Address(b, replacement, &survivor) == Preferred && survivor != probes.newAddr);
        probes.Send(leader, 7, &survivor);
        sim.AdvanceTime(10000);
        VerifyOrQuit(probes.received[7]);
        check();
        printf("tap child_old=%s child_new=%s\n", probes.oldAddr.ToString().AsCString(),
               probes.newAddr.ToString().AsCString());
        printf("tap last_new_ms=%u child_reply_ms=%u router_reply_ms=%u\n",
               trace.lastNew, probes.delay[6], probes.delay[7]);
        puts("PASS  survivor advertises NEW and sleepy child answers only NEW beyond A deadline");
    }
    if (!restore) SuccessOrQuit(leader.Get<Ip6::Icmp>().UnregisterHandler(handler));
    if (healthy) {
        VerifyOrQuit(probes.received[1] && Favored(b, original) && trace.initialA && trace.initialB);
        if (asymmetric) {
            VerifyOrQuit(leaderZero && survivorZero);
            printf("one-way quality leader_zero=%u survivor_zero=%u\n", leaderZero, survivorZero);
            puts("PASS  live publisher survives 25 seconds of one-way radio loss");
            return 0;
        }
        puts("PASS  bounded probes from each neighbor keep the live publisher and sleepy address intact");
        return 0;
    }
    VerifyOrQuit(trace.expired && trace.expired - trace.deprecated >= 299000 &&
                 trace.expired - trace.deprecated <= 310000);
    VerifyOrQuit(removed && removed - deprecated >= 299900 && removed - deprecated <= 300100);
    VerifyOrQuit(Favored(b, replacement) && Published(leader, replacement, bRloc) && !Published(leader, original, aRloc));
    VerifyOrQuit(Address(child, original) == Absent && Address(child, replacement) == Preferred);
    if (cut) {
        VerifyOrQuit(!trace.withdrawn && offset && released && unpublished && trace.lastDeadline > trace.start);
        printf("quality ms leader_zero=%u survivor_zero=%u\n", leaderZero, survivorZero);
        printf("detection ms link_lost=%u released=%u unpublished=%u last_rio_remaining=%u\n",
               lost, released, unpublished, trace.lastDeadline - trace.start);
        printf("power-cut ms new_rio=%u old_rio_low=%u old_rio_zero=%u new_slaac=%u old_slaac_low=%u old_slaac_gone=%u\n",
               trace.advertised - trace.start, trace.deprecated - trace.start,
               trace.expired - trace.start, preferred, deprecated, removed);
        puts("PASS  silent power cut replaces the OMR and restores sleepy peer reachability without withdrawal");
        if (restore) {
            Restore(sim, leader, a, b, child, probes, saved, restoreAuto, radioOnly);
            SuccessOrQuit(leader.Get<Ip6::Icmp>().UnregisterHandler(handler));
        }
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
