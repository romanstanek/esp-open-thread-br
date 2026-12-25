// Isolate host gateway choice from Thread return routing. The host's
// selected MAC is an input here, not an implementation of macOS routing.
#include <cstdlib>
#include <openthread/border_routing.h>
#include <openthread/platform/infra_if.h>
#include <openthread/thread_ftd.h>
#include "platform/nexus_core.hpp"
#include "platform/nexus_node.hpp"
#include "discovered_api.h"
#include "../main/forward.h"

using namespace ot;
using namespace ot::Nexus;

static unsigned Now() { return Core::Get().GetNow().GetValue(); }

struct Trial
{
    Node &old, &live, &peer, &lan;
    const bool tap = std::getenv("OPENBR_STOP_TAP") != nullptr;
    Ip6::Address host, dst;
    Ip6::Prefix omr;
    unsigned stopped = 0, withdrawal = 0, seq = 0, lowRio = 0;
    uint64_t stoppedUs = 0;
    uint16_t bytes = 56;
    unsigned sentAt = 0, peerAt = 0, replyAt = 0;
    uint64_t sentUs = 0, peerUs = 0, replyUs = 0;
    bool reached = false, delivered = false;
    bool sendToLan = false;
    bool highChecks = false;
    uint16_t selected = 0xffff, returned = 0xffff;
    unsigned zeroRio = 0, mediumRio = 0;

    void InspectSurvivorCache() const
    {
        otCacheEntryIterator iterator{};
        otCacheEntryInfo entry;
        otError error;
        const char *state = "absent";
        while ((error = otThreadGetNextCacheEntry(&live.GetInstance(), &entry, &iterator)) == OT_ERROR_NONE)
        {
            if (!otIp6IsAddressEqual(&entry.mTarget, &dst)) continue;
            VerifyOrQuit(entry.mRloc16 == otThreadGetRloc16(&peer.GetInstance()));
            VerifyOrQuit(entry.mState == OT_CACHE_ENTRY_STATE_CACHED || entry.mState == OT_CACHE_ENTRY_STATE_SNOOPED);
            state = entry.mState == OT_CACHE_ENTRY_STATE_CACHED ? "cached" : "snooped";
        }
        VerifyOrQuit(error == OT_ERROR_NOT_FOUND);
        printf("survivor before9=%s\n", state);
    }

    void CheckPreference(uint16_t router, int preference)
    {
        NetworkData::Iterator it = NetworkData::kIteratorInit;
        NetworkData::ExternalRouteConfig route;
        bool found = false;
        while (peer.Get<NetworkData::Leader>().GetNext(it, router, route) == kErrorNone)
        {
            if (!host.MatchesPrefix(route.GetPrefix())) continue;
            VerifyOrQuit(!found && route.mPreference == preference);
            found = true;
        }
        VerifyOrQuit(found);
    }

    Trial(Node &a, Node &b, Node &p, Node &h) : old(a), live(b), peer(p), lan(h)
    {
        if (tap) printf("nodes %u %u %u\n", lan.GetId(), old.GetId(), live.GetId());
    }

    // The test supplies Ethernet headers separately. Preserve the IPv6
    // datagram and the actual simulation clock, including ties.
    void Tap(unsigned src, unsigned dest, const uint8_t *data, unsigned size) const
    {
        if (!tap) return;
        printf("tap %llu %u %u ", static_cast<unsigned long long>(Core::Get().GetNowMicro64()), src, dest);
        for (unsigned i = 0; i < size; ++i) printf("%02x", data[i]);
        printf("\n");
    }

    uint16_t Hop() const
    {
        uint16_t hop;
        SuccessOrQuit(peer.Get<NetworkData::Leader>().RouteLookup(dst, host, hop));
        return hop;
    }

    static void Observe(const InfraIfPacketInfo &info, std::vector<uint8_t> &bytes, PacketAction &, void *ctx)
    {
        auto &t = *static_cast<Trial *>(ctx);
        if (info.mSrcNodeId != t.old.GetId() || bytes.size() < 56 || bytes[6] != 58 ||
            bytes[40] != Ip6::Icmp6Header::kTypeRouterAdvert) return;
        t.Tap(t.old.GetId(), 0, bytes.data(), bytes.size());
        Ip6::Nd::Icmp6Packet packet;
        packet.Init(bytes.data() + 40, bytes.size() - 40);
        Ip6::Nd::RouterAdvert::RxMessage ra(packet);
        VerifyOrQuit(ra.IsValid());
        for (const auto &option : ra)
        {
            if (option.GetType() != Ip6::Nd::Option::kTypeRouteInfo) continue;
            const auto &rio = static_cast<const Ip6::Nd::RouteInfoOption &>(option);
            VerifyOrQuit(rio.IsValid());
            Ip6::Prefix prefix;
            rio.GetPrefix(prefix);
            if (prefix != t.omr) continue;
            if (!rio.GetRouteLifetime()) ++t.zeroRio;
            else if (rio.GetPreference() == NetworkData::kRoutePreferenceMedium) t.mediumRio = Now();
            if (!t.stopped)
            {
                if (rio.GetPreference() == NetworkData::kRoutePreferenceLow && rio.GetRouteLifetime())
                    t.lowRio = Now();
                continue;
            }
            VerifyOrQuit(!rio.GetRouteLifetime());
            t.withdrawal = Now();
        }
    }

    Node *retired = nullptr;

    // Optional history for the timed monitor. Keep delayed packets bound
    // to the original peer, payload and send time across later slots.
    std::vector<Trial> *history = nullptr;

    Trial &ForSequence(unsigned number)
    {
        if (!history || number == seq) return *this;
        VerifyOrQuit(number && number <= history->size());
        return history->at(number - 1);
    }

    static void Request(void *ctx, otMessage *, const otMessageInfo *info, const otIcmp6Header *header)
    {
        auto &current = *static_cast<Trial *>(ctx);
        const auto &icmp = *AsCoreTypePtr(header);
        if (icmp.GetType() != Ip6::Icmp6Header::kTypeEchoRequest) return;
        auto &t = current.ForSequence(icmp.GetSequence());
        VerifyOrQuit(&current.peer == &t.peer);
        VerifyOrQuit(!t.reached && icmp.GetId() == 123 && icmp.GetSequence() == t.seq &&
                     otIp6IsAddressEqual(&info->mPeerAddr, &t.host) && otIp6IsAddressEqual(&info->mSockAddr, &t.dst));
        t.reached = true;
        t.peerAt = Now();
        t.peerUs = Core::Get().GetNowMicro64();
        t.selected = t.Hop();
    }

    struct Path { Trial &trial; Node &node; const DiscoveredApi &api; };

    static void Reply(otMessage *message, void *ctx)
    {
        auto &path = *static_cast<Path *>(ctx);
        // A delayed reply can belong to an earlier slot of a different
        // size. Validate against that sequence's recorded request below.
        const auto size = otMessageGetLength(message);
        uint8_t in[1280], out[1280];
        if ((size == 56 || size == 1280) && otMessageRead(message, 0, in, size) == size &&
            in[6] == 58 && in[40] == 129)
        {
            auto &t = path.trial.ForSequence(in[47]);
            VerifyOrQuit(size == t.bytes);
            VerifyOrQuit(t.reached && t.returned == 0xffff && otMessageGetOrigin(message) == OT_MESSAGE_ORIGIN_THREAD_NETIF &&
                         !memcmp(in + 8, &t.dst, 16) && !memcmp(in + 24, &t.host, 16) &&
                         in[44] == 0 && in[45] == 123 && in[46] == 0 && in[47] == t.seq);
            for (unsigned i = 48; i < t.bytes; ++i) VerifyOrQuit(in[i] == t.Payload(i));
            // Both supported packet sizes are even and have no extension headers.
            unsigned sum = t.bytes - 40 + 58;
            for (unsigned i = 8; i < t.bytes; i += 2) sum += in[i] * 256 + in[i + 1];
            VerifyOrQuit(sum % 65535 == 0);
            t.replyAt = Now();
            t.replyUs = Core::Get().GetNowMicro64();
            t.returned = otThreadGetRloc16(&path.node.GetInstance());
            t.delivered = path.api.forward(false, in, t.bytes, Now(), out) == t.bytes;
            if (t.delivered && t.sendToLan) SuccessOrQuit(path.node.mInfraIf.SendRawIp6(out, t.bytes));
            if (t.delivered) t.Tap(path.node.GetId(), t.lan.GetId(), out, t.bytes);
            else
            {
                VerifyOrQuit(t.retired ? &path.node == t.retired : (t.stopped && &path.node == &t.old));
                printf("rejected after_us=%llu\n", static_cast<unsigned long long>(Core::Get().GetNowMicro64() - t.stoppedUs));
            }
        }
        otMessageFree(message);
    }

    // Keep the original short probes unchanged. Vary long probes across fragments.
    uint8_t Payload(unsigned offset) const { return static_cast<uint8_t>(seq + (bytes == 56 ? 0 : offset)); }

    bool Send(Path &path, bool fromLan = false)
    {
        reached = delivered = false;
        returned = selected = 0xffff;
        sentAt = Now();
        sentUs = Core::Get().GetNowMicro64();
        uint8_t packet[1280] = {0x60, 0, 0, 0, 0, 0, 58, 64};
        packet[4] = (bytes - 40) >> 8;
        packet[5] = static_cast<uint8_t>(bytes - 40);
        memcpy(packet + 8, &host, 16);
        memcpy(packet + 24, &dst, 16);
        packet[40] = 128;
        packet[45] = 123;
        packet[47] = seq;
        for (unsigned i = 48; i < bytes; ++i) packet[i] = Payload(i);
        unsigned sum = bytes - 40 + 58;
        for (unsigned i = 8; i < bytes; i += 2) sum += packet[i] * 256 + packet[i+1];
        uint16_t checksum = 65535 - sum % 65535;
        packet[42] = checksum >> 8;
        packet[43] = checksum;
        if (fromLan) return lan.mInfraIf.SendRawIp6(packet, bytes) == kErrorNone;
        return Inject(path, packet);
    }

    bool Inject(Path &path, const uint8_t *packet)
    {
        uint8_t out[1280];
        Tap(lan.GetId(), path.node.GetId(), packet, bytes);
        if (!path.api.forward(true, packet, bytes, Now(), out)) return false;
        auto *ot = &path.node.GetInstance();
        otMessage *message = otIp6NewMessage(ot, nullptr);
        VerifyOrQuit(message);
        otMessageSetOrigin(message, OT_MESSAGE_ORIGIN_HOST_UNTRUSTED);
        otMessageSetLoopbackToHostAllowed(message, false);
        SuccessOrQuit(otMessageAppend(message, out, bytes));
        SuccessOrQuit(otIp6Send(ot, message));
        return true;
    }
};

#if OPENTHREAD_CONFIG_PING_SENDER_ENABLE
#include "mesh_load.hpp"
#include "paired_mtu.hpp"
#endif

// Only the opted-in restarting gateway can defer its initial policy RA.
// All existing trials run with an unconditional pass-through.
static struct {
    otInstance *gateway;
    unsigned start, first, blocked, allowed;
    bool installed, inject, drop, checkOutput, onWire;
    unsigned failed, skipped;
    bool sample;
    unsigned due;
    bool notify;
    const DiscoveredApi *routes;
    unsigned epoch, stale;
    void (*retry)(otInstance *);
} initialRa;

extern "C" void lab_initial_ra_reset(otInstance *ot)
{
    if (ot == initialRa.gateway)
    {
        initialRa.retry = nullptr;
    }
}

extern "C" void lab_initial_ra_defer(otInstance *ot, void (*retry)(otInstance *))
{
    if (ot != initialRa.gateway || !initialRa.notify) return;
    // A successful enqueue may still be awaiting output confirmation.
    // A denial in this state must use only the normal delayed retry.
    VerifyOrQuit(!initialRa.drop || !initialRa.failed);
    initialRa.retry = retry;
}

// Return enqueue success but omit the first local output. In the control
// the manager can't distinguish this from a successful transmission.
extern "C" bool lab_test_ra_drop(otInstance *ot)
{
    if (ot != initialRa.gateway || !initialRa.drop || initialRa.failed) return false;
    initialRa.failed = Now() - initialRa.start;
    VerifyOrQuit(initialRa.installed && initialRa.allowed == initialRa.failed);
    return true;
}

extern "C" bool lab_initial_ra_unconfirmed(otInstance *ot)
{
    return ot == initialRa.gateway && initialRa.checkOutput && initialRa.failed && !initialRa.onWire;
}

extern "C" bool lab_test_ra_fail(otInstance *ot)
{
    if (ot != initialRa.gateway || !initialRa.inject || initialRa.failed) return false;
    initialRa.failed = Now() - initialRa.start;
    VerifyOrQuit(initialRa.installed && initialRa.allowed == initialRa.failed);
    return true;
}

extern "C" bool lab_initial_ra_ready(otInstance *ot)
{
    if (ot != initialRa.gateway) return true;
    const unsigned elapsed = Now() - initialRa.start;
    if (!initialRa.first) initialRa.first = elapsed;
    const bool stale = initialRa.routes && initialRa.epoch != initialRa.routes->discovery_epoch();
    if (!initialRa.installed || stale)
    {
        if (stale)
        {
            ++initialRa.stale;
            printf("gate_stale ms=%u\n", elapsed);
        }
        if (initialRa.sample && !initialRa.due)
        {
            Ip6::Prefix link, omr;
            otRoutePreference pref;
            SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(ot, &link));
            SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(ot, &omr, &pref));
            if (link.GetLength() == 64 && omr.GetLength() == 64)
            {
                initialRa.due = elapsed + 10;
                printf("gate_sample requested=%u due=%u\n", elapsed, initialRa.due);
            }
        }
        ++initialRa.blocked;
        if (initialRa.failed) ++initialRa.skipped;
    }
    else
    {
        initialRa.retry = nullptr;
        initialRa.allowed = elapsed;
    }
    return initialRa.installed && !stale;
}

#include "rio_retire.hpp"
#include "first_rio.hpp"

int main(int argc, char **argv)
{
#if OPENTHREAD_CONFIG_PING_SENDER_ENABLE
    if (argc == 4 && !strncmp(argv[1], "--paired-", 9)) return PairedMtu(argv[2], argv[3], argv[1] + 9);
    if (argc == 5 && !strcmp(argv[1], "--mesh-load")) return MeshLoad(argv[2], argv[3], argv[4]);
#endif
    const bool inverted = argc >= 3 && !strcmp(argv[1], "--rio-leader");
    const bool retirement = argc >= 3 && !strncmp(argv[2], "retire-", 7) &&
                            (inverted || !strcmp(argv[1], "--first-rio"));
    bool firstRio = retirement || (argc == 3 && !strcmp(argv[1], "--first-rio"));
    VerifyOrQuit(!inverted || retirement);
    bool mtu = argc >= 3 && !strcmp(argv[argc - 1], "--mtu");
    if (mtu) --argc;
    if (retirement) VerifyOrQuit(argc == 3);
    bool after = argc == 4 && !strcmp(argv[2], "--after");
    unsigned delay = 0;
    if (after)
    {
        char *end = nullptr;
        long ms = std::strtol(argv[3], &end, 10);
        VerifyOrQuit(mtu && end != argv[3] && *end == 0 && ms >= 0 && ms < 100);
        delay = static_cast<unsigned>(ms);
        argc -= 2;
    }
    bool inFlight = argc == 3 && !strcmp(argv[2], "--in-flight");
    if (inFlight) --argc;
    VerifyOrQuit((argc == 2 || argc == 3) && !OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE);
    bool oldIngress = !strcmp(argv[1], "ingress");
    bool late = oldIngress && !after;
    bool cancel = !strcmp(argv[1], "cancel");
    bool staged = !strcmp(argv[1], "staged") || cancel;
    bool keep = cancel || !strcmp(argv[1], "equal") || !strcmp(argv[1], "early-equal");
    bool early = staged || !strcmp(argv[1], "early-stop") || !strcmp(argv[1], "early-equal");
    bool settled = !strcmp(argv[1], "settled");
    VerifyOrQuit(firstRio || oldIngress || early || keep || (settled && !after) || !strcmp(argv[1], "return"));
    if (keep || (early && !staged)) VerifyOrQuit(!after && !inFlight);
    VerifyOrQuit(!inFlight || (mtu && !late && !settled));
    unsigned lead = settled ? 100 : 0;
    if (argc == 3 && !firstRio)
    {
        char *end = nullptr;
        long ms = std::strtol(argv[2], &end, 10);
        VerifyOrQuit(!strcmp(argv[1], "return") && *end == 0 && ms > 0 && ms < 100);
        lead = static_cast<unsigned>(ms);
    }
    Core sim;
    Node &b = sim.CreateNode(), &a = sim.CreateNode(), &peer = sim.CreateNode(), &lan = sim.CreateNode();
    sim.AdvanceTime(0);
    auto &leader = inverted ? a : b;
    auto &router = inverted ? b : a;
    leader.Form();
    sim.AdvanceTime(13000);
    router.Join(leader);
    peer.Join(leader);
    sim.AdvanceTime(200000);
    auto *old = &a.GetInstance(), *live = &b.GetInstance();
    VerifyOrQuit(router.Get<Mle::Mle>().IsRouter() && peer.Get<Mle::Mle>().IsRouter());
    Trial t(a, b, peer, lan);
    if (mtu) t.bytes = 1280;
    sim.SetInfraIfImpairmentHook(Trial::Observe, &t);
    // Keep OMR renumbering out of this path-selection experiment.
    SuccessOrQuit(t.omr.FromString("fd11:1234::/64"));
    for (auto *ot : {old, live})
    {
        SuccessOrQuit(otBorderRoutingInit(ot, 1, true));
        SuccessOrQuit(otBorderRoutingSetOmrConfig(ot, OT_BORDER_ROUTING_OMR_CONFIG_CUSTOM, &t.omr, OT_ROUTE_PREFERENCE_LOW));
        SuccessOrQuit(otBorderRoutingSetEnabled(ot, true));
        sim.AdvanceTime(60000);
    }
    Ip6::Prefix link;
    SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(live, &link));
    auto *host = lan.mInfraIf.FindAddress(link);
    VerifyOrQuit(host);
    t.host = *host;
    unsigned count = 0;
    for (auto *ip = otIp6GetUnicastAddresses(&peer.GetInstance()); ip; ip = ip->mNext)
    {
        if (!AsCoreType(&ip->mAddress).MatchesPrefix(t.omr)) continue;
        VerifyOrQuit(ip->mAddressOrigin == OT_ADDRESS_ORIGIN_SLAAC && ip->mPreferred && ip->mValid);
        t.dst = AsCoreType(&ip->mAddress);
        ++count;
    }
    const uint16_t prior = otThreadGetRloc16(old), next = otThreadGetRloc16(live);
    VerifyOrQuit(count == 1 && t.Hop() == prior);
    Trial::Path departing{t, a, discovered_a}, survivor{t, b, discovered_b};
    for (auto *path : {&departing, &survivor})
    {
        path->api.init(t.host.mFields.m8, t.dst.mFields.m8, Now());
        path->api.off();
        otIp6SetReceiveCallback(&path->node.GetInstance(), Trial::Reply, path);
    }
    Ip6::Icmp::Handler handler(Trial::Request, &t);
    SuccessOrQuit(peer.Get<Ip6::Icmp>().RegisterHandler(handler));
    if (firstRio)
    {
        FirstRio(sim, departing, survivor, argv[2]);
        SuccessOrQuit(peer.Get<Ip6::Icmp>().UnregisterHandler(handler));
        return 0;
    }
    uint64_t survivorReplies = 0;
    if (t.tap)
    {
        lab_return_trace active{};
        active.start = true;
        memcpy(active.host, t.host.mFields.m8, 16);
        memcpy(active.peer, t.dst.mFields.m8, 16);
        survivor.api.set_time(Now());
        survivor.api.return_control(&active);
        VerifyOrQuit(active.ok);
        printf("return_trace=armed\n");
    }
    lab_drop_trace trace{};
    trace.start = true;
    memcpy(trace.host, t.host.mFields.m8, 16);
    memcpy(trace.peer, t.dst.mFields.m8, 16);
    if (!keep)
    {
        departing.api.drop_control(&trace);
        VerifyOrQuit(trace.ok);
        printf("drop_trace=armed\n");
    }
    auto stop = [&]() {
        // Match infra_stop's ordering while leaving both Thread radios up.
        // No pause between disabling the policy and withdrawing the route.
        VerifyOrQuit(t.Hop() == (staged ? next : prior));
        t.stopped = Now();
        t.stoppedUs = sim.GetNowMicro64();
        departing.api.stop(Now());
        SuccessOrQuit(otBorderRoutingSetEnabled(old, false));
        SuccessOrQuit(otPlatInfraIfStateChanged(old, 1, false));
    };
    unsigned replies = 0;
    const char *outcome = nullptr;
    const unsigned start = Now();
    t.zeroRio = 0;
    auto expiries = [&]() { return otLinkGetCounters(&peer.GetInstance())->mTxDirectMaxRetryExpiry; };
    const auto initialRetries = expiries();
    t.CheckPreference(prior, OT_ROUTE_PREFERENCE_MED);
    t.CheckPreference(next, OT_ROUTE_PREFERENCE_MED);
    for (t.seq = 0; t.seq < 24; ++t.seq)
    {
        if (staged && t.seq == 1)
        {
            t.lowRio = 0;
            otBorderRoutingSetRoutePreference(old, OT_ROUTE_PREFERENCE_LOW);
            otBorderRoutingSetRouteInfoOptionPreference(old, OT_ROUTE_PREFERENCE_LOW);
        }
        if (t.seq == 9) t.InspectSurvivorCache();
        if (t.seq == 9 && !inFlight && !after)
        {
            if (cancel)
            {
                t.CheckPreference(prior, OT_ROUTE_PREFERENCE_LOW);
                t.CheckPreference(next, OT_ROUTE_PREFERENCE_MED);
                VerifyOrQuit(t.Hop() == next && t.lowRio >= start);
                t.mediumRio = 0;
                otBorderRoutingClearRoutePreference(old);
                otBorderRoutingClearRouteInfoOptionPreference(old);
            }
            else if (!keep) stop();
            if (lead) sim.AdvanceTime(lead);
        }
        VerifyOrQuit(Now() == start + 1000 * t.seq);
        bool viaOld = t.seq < (early ? 6u : oldIngress ? 10u : 9u);
        if (staged && t.seq == 6) VerifyOrQuit(t.lowRio && t.Hop() == next);
        bool forwarded = t.Send(viaOld ? departing : survivor);
        bool completed = false, replying = false;
        if (t.seq == 9 && after)
        {
            // The chosen gateway has already accepted the entire IPv6
            // packet. Sample the phase before changing either route.
            VerifyOrQuit(forwarded && !t.stopped);
            if (delay) sim.AdvanceTime(delay);
            VerifyOrQuit(Now() - t.sentAt == delay);
            completed = t.returned != 0xffff;
            replying = t.reached && !completed;
            if (completed) VerifyOrQuit(t.delivered && t.returned == (staged ? next : prior));
            printf("stop9 after_ms=%u phase=%s\n", delay, completed ? "complete" : replying ? "reply" : "request");
            stop();
        }
        if (t.seq == 9 && inFlight)
        {
            // Trigger the same stop after request reassembly but before
            // the echo reply reaches either gateway. No radio faults.
            while (!t.reached && Now() - t.sentAt < 100) sim.AdvanceTime(1);
            VerifyOrQuit(t.reached && t.returned == 0xffff);
            stop();
        }
        sim.AdvanceTime((t.seq == 8 ? 1000 - lead : 1000) - (Now() - t.sentAt));
        printf("seq=%u ingress=%s accepted=%d peer=%d selected=%04x return=%04x delivered=%d\n",
               t.seq, viaOld ? "old" : "new", forwarded, t.reached, t.selected, t.returned, t.delivered);
        VerifyOrQuit(forwarded == !(late && t.seq == 9) && t.reached == forwarded);
        VerifyOrQuit(t.delivered == (t.returned == next || (t.returned == prior && (!t.stopped || completed))));
        // Compare the local observer to actual Thread arrivals, independently
        // of the host's ingress choice and the peer's route lookup.
        if (t.returned == next) survivorReplies |= 1ULL << t.seq;
        replies += t.delivered;
        if (t.seq == 9 && !late)
            printf("probe9 bytes=%u peer_ms=%u return_ms=%u\n", t.bytes, t.peerAt - t.sentAt, t.replyAt - t.peerAt);
        if (keep || (early && !staged && t.seq < 9))
        {
            // With both paths available the ingress and return routers
            // may differ. Check the actual reply independently of lookup.
            VerifyOrQuit(t.delivered && (t.selected == prior || t.selected == next));
            VerifyOrQuit(t.returned == prior || t.returned == next);
            if (!staged)
            {
                t.CheckPreference(prior, OT_ROUTE_PREFERENCE_MED);
                t.CheckPreference(next, OT_ROUTE_PREFERENCE_MED);
            }
            continue;
        }
        if (t.seq == 9)
        {
            VerifyOrQuit(t.withdrawal && t.Hop() == next);
            if (late)
            {
                VerifyOrQuit(t.returned == 0xffff && !t.delivered);
                outcome = "stale-ingress";
            }
            else
            {
                VerifyOrQuit(t.returned == prior || t.returned == next);
                VerifyOrQuit(t.selected == next || t.selected == prior);
                if (staged || settled || t.selected == next)
                    VerifyOrQuit(t.delivered && t.selected == next);
                if (after && !t.delivered) VerifyOrQuit(replying && t.returned == prior);
                outcome = completed ? "completed" : !t.delivered ? "stale-return" :
                          t.selected == prior ? "old-lookup" : "new-lookup";
            }
        }
        else
        {
            VerifyOrQuit(t.delivered);
            if (!staged || !t.seq || t.seq >= 6)
            {
                const uint16_t expected = viaOld ? prior : next;
                VerifyOrQuit(t.selected == expected && t.returned == expected);
            }
        }
    }
    VerifyOrQuit(a.Get<Mle::Mle>().IsRouter() && b.Get<Mle::Mle>().IsLeader() && peer.Get<Mle::Mle>().IsRouter());
    if (t.tap)
    {
        lab_return_trace active{};
        survivor.api.set_time(Now());
        survivor.api.return_control(&active);
        VerifyOrQuit(active.ok && !active.conflict && active.elapsed_us == 24000000 &&
                     active.identifier == (survivorReplies ? 123u : 0u) &&
                     active.payload == (survivorReplies ? t.bytes - 48u : 0u) &&
                     active.seen == survivorReplies && active.admitted == survivorReplies &&
                     active.accepted == survivorReplies && !active.failed);
        printf("return_trace=end id=%u payload=%u seen=%016llx admitted=%016llx accepted=%016llx "
               "failed=%016llx elapsed_us=%u conflict=%u\n",
               active.identifier, active.payload, static_cast<unsigned long long>(active.seen),
               static_cast<unsigned long long>(active.admitted), static_cast<unsigned long long>(active.accepted),
               static_cast<unsigned long long>(active.failed), active.elapsed_us, unsigned(active.conflict));
    }
    if (keep)
    {
        VerifyOrQuit(replies == 24 && !t.stopped && !t.zeroRio && expiries() == initialRetries);
        t.CheckPreference(prior, OT_ROUTE_PREFERENCE_MED);
        t.CheckPreference(next, OT_ROUTE_PREFERENCE_MED);
        VerifyOrQuit(!cancel || t.mediumRio > t.lowRio);
        printf("PASS  stop mode=%s seq9=retained delivered=%u/24 rio_ms=0 lead_ms=0\n", argv[1], replies);
        return 0;
    }
    trace = {};
    departing.api.drop_control(&trace);
    VerifyOrQuit(trace.ok && !trace.conflict);
    bool rejected = !strcmp(outcome, "stale-return");
    VerifyOrQuit(trace.rejected == (rejected ? 1ULL << 9 : 0));
    if (rejected)
        VerifyOrQuit(trace.identifier == 123 && trace.payload == t.bytes - 48u && trace.first_seq == 9);
    printf("drop_trace=end id=%u payload=%u rejected=%016llx first_seq=%u first_us=%u conflict=%u\n",
           trace.identifier, trace.payload, static_cast<unsigned long long>(trace.rejected),
           trace.first_seq, trace.first_us, static_cast<unsigned>(trace.conflict));
    printf("PASS  stop mode=%s seq9=%s delivered=%u/24 rio_ms=%u lead_ms=%u\n",
           argv[1], outcome, replies, t.withdrawal - t.stopped, lead);
}
