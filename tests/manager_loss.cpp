// Radio-only Thread return path. RoutingManager generates the routes.
// The optional merge trial pins A to B's OMR and records both egresses.
// The LAN remains up. Optional lwIP ingress and egress exercise packet
// forwarding and the hold queue. There is no RTOS or physical Ethernet.
#include <openthread/border_router.h>
#include <openthread/border_routing.h>
#include <openthread/link.h>
#include <openthread/icmp6.h>
#include <openthread/netdata.h>
#include <openthread/platform/infra_if.h>
#include <openthread/thread_ftd.h>
#include "platform/nexus_core.hpp"
#include "platform/nexus_node.hpp"
#ifdef OPENBR_WEIGHT_RECOVERY
#include "thread/network_data_notifier.hpp"
extern "C" void WeightTrialGateway(ot::NetworkData::Notifier *owner, uint16_t leader);
#endif
#include "../main/election_neighbor.h"

using namespace ot;
using namespace ot::Nexus;

#ifdef OPENBR_WEIGHT_WIRE
#include "thread/address_resolver.hpp"
#include "thread/router_table.hpp"
#include "weight_wire.h"
#include "weight_ingress.hpp"
#endif

static unsigned Now() { return Core::Get().GetNow().GetValue(); }

#include "manager_commit.hpp"
#include "manager_attach.hpp"

struct Gateway
{
    otInstance *ot;
    otOperationalDatasetTlvs dataset{};
    otExtendedPanId xpan;
    lab_partition partition{};
    uint32_t retained[32]{};
    Ip6::Prefix link, omr;
    unsigned next = 0, promotion = 0, neighbor = 0, datasetEvents = 0, favored = 0;
    bool valid = false;
    unsigned restarted = 0;

    explicit Gateway(Node &node) : ot(&node.GetInstance()), xpan(*otThreadGetExtendedPanId(ot))
    {
        SuccessOrQuit(otDatasetGetActiveTlvs(ot, &dataset));
        SuccessOrQuit(otBorderRoutingInit(ot, 1, false));
        SuccessOrQuit(otBorderRoutingGetOnLinkPrefix(ot, &link));
        VerifyOrQuit(link.GetLength() == 64 && lab_local_prefix_matches(link.mPrefix.mFields.m8, xpan.m8));
        CheckIdentity();
        SuccessOrQuit(otSetStateChangedCallback(ot, Changed, this));
        VerifyOrQuit(otThreadGetLocalLeaderWeight(ot) == 65);
    }

    void CheckIdentity()
    {
        otOperationalDatasetTlvs current{};
        SuccessOrQuit(otDatasetGetActiveTlvs(ot, &current));
        VerifyOrQuit(lab_same_dataset(&current, &dataset) && !strcmp(otThreadGetNetworkName(ot), LAB_NAME) &&
                     !memcmp(&xpan, otThreadGetExtendedPanId(ot), sizeof(xpan)));
    }

    static void Changed(otChangedFlags flags, void *context)
    {
        auto &g = *static_cast<Gateway *>(context);
        if (!(flags & (OT_CHANGED_THREAD_ROLE | OT_CHANGED_THREAD_PARTITION_ID | OT_CHANGED_ACTIVE_DATASET |
                       OT_CHANGED_THREAD_NETWORK_NAME | OT_CHANGED_THREAD_EXT_PANID))) return;
        g.CheckIdentity();
        if (flags & OT_CHANGED_ACTIVE_DATASET)
        {
            ++g.datasetEvents;
            flags &= ~OT_CHANGED_ACTIVE_DATASET;
        }
        auto role = otThreadGetDeviceRole(g.ot);
        auto action = lab_transition(flags, role, true);
        VerifyOrQuit(action == LAB_KEEP || action == LAB_RESUME);
        if (!(flags & OT_CHANGED_THREAD_PARTITION_ID)) return;
        VerifyOrQuit(action == LAB_RESUME && role == OT_DEVICE_ROLE_LEADER && !g.promotion &&
                     otBorderRoutingGetState(g.ot) == OT_BORDER_ROUTING_STATE_RUNNING);
        g.next = g.promotion = Now();
        VerifyOrQuit(lab_takeover(&g.partition, otThreadGetPartitionId(g.ot), g.promotion));
        lab_neighbor_ready(g.ot, true, 0, g.retained, &g.partition);
    }

    void Poll()
    {
        unsigned now = Now();
        if (now < next) return;
        auto role = otThreadGetDeviceRole(ot);
        VerifyOrQuit(lab_role_allowed(role, true));
        bool adjacent = lab_neighbor_ready(ot, false, now, retained, &partition);
        bool ready = lab_partition_ready(&partition, otThreadGetPartitionId(ot), adjacent, now);
        next = now + 500;
        if (!ready)
        {
            VerifyOrQuit(otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_DISABLED);
            return;
        }
        if (otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_DISABLED)
        {
            SuccessOrQuit(otBorderRoutingSetEnabled(ot, true));
            SuccessOrQuit(otPlatInfraIfStateChanged(ot, 1, true));
        }
        VerifyOrQuit(otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_RUNNING);
        partition.qualified_router = role == OT_DEVICE_ROLE_ROUTER;
        if (promotion && !partition.election_until_ms && !neighbor) neighbor = now;
        Ip6::Prefix prefix;
        otRoutePreference preference;
        SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(ot, &prefix));
        SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(ot, &omr, &preference));
        valid = prefix.GetLength() == 64 && omr.GetLength() == 64;
        if (valid)
        {
            VerifyOrQuit(prefix == link && preference == OT_ROUTE_PREFERENCE_LOW);
            if (promotion && !favored) favored = now;
            if (partition.retry_until_ms && lab_retry_queries(ot, &omr, now, retained, &partition))
            {
                VerifyOrQuit(neighbor && now < promotion + LAB_ELECTION_MS);
                if (!restarted) restarted = now;
            }
        }
        // Both gateways start at 65, with no operator overrides.
        uint8_t weight = partition.qualified_router && valid ? 66 : 65;
        if (otThreadGetLocalLeaderWeight(ot) != weight) otThreadSetLocalLeaderWeight(ot, weight);
        if (lab_retry_due(&partition, now)) next = now + 100;
    }
};

static bool Route(Node &node, uint16_t rloc, otRoutePreference pref)
{
    otNetworkDataIterator it = OT_NETWORK_DATA_ITERATOR_INIT;
    otExternalRouteConfig route;
    Ip6::Prefix ula;
    SuccessOrQuit(ula.FromString("fc00::/7"));
    otError err;
    while ((err = otNetDataGetNextRoute(&node.GetInstance(), &it, &route)) == OT_ERROR_NONE)
    {
        VerifyOrQuit(AsCoreType(&route.mPrefix) == ula && route.mStable);
        if (route.mRloc16 == rloc && route.mPreference == pref) return true;
    }
    VerifyOrQuit(err == OT_ERROR_NOT_FOUND);
    return false;
}

static bool Published(Node &node, uint16_t owner, const Ip6::Prefix &omr)
{
    otNetworkDataIterator it = OT_NETWORK_DATA_ITERATOR_INIT;
    otBorderRouterConfig entry;
    otError err;
    while ((err = otNetDataGetNextOnMeshPrefix(&node.GetInstance(), &it, &entry)) == OT_ERROR_NONE)
    {
        if (entry.mRloc16 == owner && AsCoreType(&entry.mPrefix) == omr)
            return entry.mStable && entry.mPreferred && entry.mOnMesh && entry.mSlaac;
    }
    VerifyOrQuit(err == OT_ERROR_NOT_FOUND);
    return false;
}

struct Echo
{
    Ip6::Address src, dst;
    const Ip6::Address *native = nullptr;
    const bool *readyA = nullptr;
    bool stoppedB = false;
    unsigned cut = 0;
    uint64_t cutUs = 0;
    void Timestamp(unsigned id, const char *event) const
    {
        if (cutUs)
            printf("withdraw_time id=%u %s_us=%llu\n", id, event,
                   static_cast<unsigned long long>(Core::Get().GetNowMicro64() - cutUs));
    }
    static constexpr unsigned kRegular = 285, kExtension = 360, kFollowup = 180;
    static constexpr unsigned kCapacity = kRegular + kExtension + kFollowup + 1;
    bool blocked[kCapacity]{};
    unsigned sent = 0, first = 0, count = 0;
    unsigned arrived[kCapacity]{};
    char via[kCapacity]{};
    unsigned peerAt[kCapacity]{};
    unsigned extra = 0;
    bool Expected(unsigned id) const
    {
        return id && (id <= sent || (id > kRegular && id <= kRegular + extra));
    }
    otIcmp6Handler handler{};

    static void Observe(void *ctx, otMessage *, const otMessageInfo *info, const otIcmp6Header *header)
    {
        auto &echo = *static_cast<Echo *>(ctx);
        if (header->mType != OT_ICMP6_TYPE_ECHO_REQUEST || !otIp6IsAddressEqual(&info->mPeerAddr, &echo.src)) return;
        const auto *bytes = reinterpret_cast<const uint8_t *>(header);
        const unsigned id = bytes[4] * 256u + bytes[5];
        VerifyOrQuit(otIp6IsAddressEqual(&info->mSockAddr, &echo.dst) && !header->mCode && !bytes[6] && !bytes[7] &&
                     echo.Expected(id) && !echo.peerAt[id]);
        echo.peerAt[id] = Now();
        echo.Timestamp(id, "peer");
    }

    static void ReceiveA(otMessage *msg, void *ctx) { Record(msg, ctx, 'A'); }
    static void Receive(otMessage *msg, void *ctx) { Record(msg, ctx, 'B'); }

    static void Record(otMessage *msg, void *ctx, char gateway)
    {
        auto &echo = *static_cast<Echo *>(ctx);
        uint8_t buf[1280];
        const unsigned length = otMessageGetLength(msg);
        if (length >= 48 && length <= sizeof(buf) && otMessageRead(msg, 0, buf, length) == length &&
            buf[6] == Ip6::kProtoIcmp6 && buf[40] == Ip6::Icmp6Header::kTypeEchoReply)
        {
            unsigned id = (buf[44] << 8) | buf[45];
            // OpenThread also offers a copy of mesh-local control replies
            // to the host. Their ICMP handler verifies them separately.
            if (echo.native && id > 1000 && id <= 1024 && !memcmp(buf + 24, echo.native, 16))
            {
                otMessageFree(msg);
                return;
            }
            VerifyOrQuit(otMessageGetOrigin(msg) == OT_MESSAGE_ORIGIN_THREAD_NETIF &&
                         !memcmp(buf + 8, echo.dst.mFields.m8, 16) && !memcmp(buf + 24, echo.src.mFields.m8, 16) &&
                         echo.Expected(id) && !echo.arrived[id]);
#ifdef OPENBR_WEIGHT_WIRE
            VerifyOrQuit(length == weight_wire_length_for(id) && !echo.blocked[id]);
            if (gateway == 'B' && echo.stoppedB)
            {
                VerifyOrQuit(echo.peerAt[id]);
                echo.blocked[id] = true;
                printf("withdraw_blocked id=%u ms=%u\n", id, Now() - echo.cut);
                otMessageFree(msg);
                return;
            }
            // The single simulated lwIP stack belongs to B until A has
            // routes. Do not credit a Thread callback on unready A as
            // Ethernet output through B's installed route.
            if (gateway == 'A' && echo.readyA && !*echo.readyA)
            {
                VerifyOrQuit(echo.peerAt[id]);
                echo.blocked[id] = true;
                printf("return_blocked id=%u ms=%u\n", id, Now() - echo.cut);
                otMessageFree(msg);
                return;
            }
            weight_wire_reply(buf);
#endif
            echo.via[id] = gateway;
            echo.arrived[id] = Now();
            echo.Timestamp(id, "arrival");
            if (!echo.count++) echo.first = id;
        }
        otMessageFree(msg);
    }
};

#ifdef OPENBR_WEIGHT_WIRE
#include "manager_renumber.hpp"
#endif
#include "manager_isolation.hpp"

int main(int argc, char **argv)
{
    bool suppress = false, haveSettle = false, gate = false;
    uint8_t timeout = 0;
    unsigned settle = 0;
    int isolation = -1;
    unsigned renumber = 0;
    bool waitRoute = false;
    const char *custom = nullptr, *transit = nullptr;
    for (int i = 1; i < argc; ++i)
    {
#ifdef OPENBR_WEIGHT_WIRE
        if (!strcmp(argv[i], "--send-phase"))
        {
            VerifyOrQuit(sendPhase < 0 && i + 1 < argc);
            const char *phase = argv[++i];
            VerifyOrQuit(phase[0] >= '0' && phase[0] <= '9' && !phase[1]);
            sendPhase = phase[0] - '0';
            continue;
        }
        if (!strcmp(argv[i], "--blackout-ms"))
        {
            VerifyOrQuit(!blackoutMs && i + 1 < argc);
            for (const char *p = argv[++i]; *p; ++p)
            {
                VerifyOrQuit(*p >= '0' && *p <= '9');
                blackoutMs = blackoutMs * 10 + (*p - '0');
                VerifyOrQuit(blackoutMs <= 10000);
            }
            VerifyOrQuit(blackoutMs && blackoutMs % 100 == 0);
            continue;
        }
        if (!strcmp(argv[i], "--short-hold"))
        {
            VerifyOrQuit(holdWindow == LAB_ELECTION_MS);
            holdWindow = 3000;
            continue;
        }
        if (!strcmp(argv[i], "--wait-route"))
        {
            VerifyOrQuit(!waitRoute);
            waitRoute = true;
            continue;
        }
        if (!strcmp(argv[i], "--renumber") || !strcmp(argv[i], "--renumber-fast"))
        {
            VerifyOrQuit(!renumber);
            renumber = !strcmp(argv[i], "--renumber") ? 500 : 100;
            continue;
        }
        if (!strcmp(argv[i], "--transit"))
        {
            VerifyOrQuit(!transit && i + 1 < argc);
            transit = argv[++i];
#ifdef OPENBR_CONTACT
            if (!strcmp(transit, "leader-proof-119") || !strcmp(transit, "leader-proof-130") ||
                !strcmp(transit, "leader-proof-135") || !strcmp(transit, "leader-proof-150") ||
                !strcmp(transit, "leader-foreign-119") || !strcmp(transit, "leader-foreign-130") ||
                !strcmp(transit, "leader-foreign-135") || !strcmp(transit, "leader-foreign-150")) continue;
#endif
            VerifyOrQuit(!strcmp(transit, "keep") || !strcmp(transit, "withdraw") ||
                         !strcmp(transit, "staged") || !strcmp(transit, "promote") ||
                         !strcmp(transit, "fixed-return") || !strcmp(transit, "checked-return") ||
                         !strcmp(transit, "peer-return") || !strcmp(transit, "retry-50") ||
                         !strcmp(transit, "retry-100") || !strcmp(transit, "retry-250") ||
                         !strcmp(transit, "retry-750") || !strcmp(transit, "survivor-250") ||
                         !strcmp(transit, "four-stop-rolling") || !strcmp(transit, "stop-rolling") ||
                         !strcmp(transit, "four-stop-now") || !strcmp(transit, "four-stop-adaptive") ||
                         !strcmp(transit, "four-stop-wait") || !strcmp(transit, "four-stop-witness") ||
                         !strcmp(transit, "stop-now") || !strcmp(transit, "stop-later") ||
                         !strcmp(transit, "stop-staged") || !strcmp(transit, "stop-isolated") ||
                         !strcmp(transit, "leader-scan-119") || !strcmp(transit, "leader-wake-119") ||
                         !strcmp(transit, "leader-scan-130") || !strcmp(transit, "leader-wake-130") ||
                         !strcmp(transit, "leader-scan-135") || !strcmp(transit, "leader-wake-135") ||
                         !strcmp(transit, "leader-scan-150") || !strcmp(transit, "leader-wake-150") ||
                         !strcmp(transit, "leader-poll-119") || !strcmp(transit, "leader-poll-130") ||
                         !strcmp(transit, "leader-poll-135") || !strcmp(transit, "leader-poll-150") ||
                         !strcmp(transit, "leader-short") || !strcmp(transit, "leader-long") ||
                         !strcmp(transit, "leader-local") || !strcmp(transit, "leader-local-short") ||
                         !strcmp(transit, "leader-watch-119") || !strcmp(transit, "leader-local-119") ||
                         !strcmp(transit, "leader-watch-130") || !strcmp(transit, "leader-local-130") ||
                         !strcmp(transit, "leader-watch-135") || !strcmp(transit, "leader-local-135") ||
                         !strcmp(transit, "leader-local-grace-119") || !strcmp(transit, "leader-local-grace-130") ||
                         !strcmp(transit, "leader-local-grace-135") || !strcmp(transit, "leader-local-grace-150") ||
                         !strcmp(transit, "leader-watch-0") || !strcmp(transit, "leader-local-0") ||
                         !strcmp(transit, "leader-plain") || !strcmp(transit, "leader-reattach") ||
                         !strcmp(transit, "stop-adaptive") || !strcmp(transit, "stop-refresh") ||
                         !strcmp(transit, "stop-early") || !strcmp(transit, "stop-refresh-early") ||
                         !strcmp(transit, "stop-wait") ||
                         !strcmp(transit, "stop-growth") ||
                         !strcmp(transit, "stop-snapshot") ||
                         !strcmp(transit, "stop-witness") ||
                         !strcmp(transit, "stop-wait-fixed") ||
                         !strcmp(transit, "stop-retry-250") || !strcmp(transit, "stop-retry-500") ||
                         !strcmp(transit, "stop-retry") || !strcmp(transit, "stop-retry-900"));
            continue;
        }
#endif
        if (!strcmp(argv[i], "--role-gate"))
        {
            VerifyOrQuit(!gate);
            gate = true;
            continue;
        }
        if (!strcmp(argv[i], "--leader-omr"))
        {
            VerifyOrQuit(!custom && i + 1 < argc);
            custom = argv[++i];
            VerifyOrQuit(!strcmp(custom, "own") || !strcmp(custom, "shared"));
            continue;
        }
        if (!strcmp(argv[i], "--isolate-s"))
        {
            VerifyOrQuit(isolation < 0 && i + 1 < argc);
            const char *value = argv[++i];
            isolation = !strcmp(value, "0") ? 0 : !strcmp(value, "15") ? 15 :
                        !strcmp(value, "45") ? 45 : !strcmp(value, "75") ? 75 :
                        !strcmp(value, "135") ? 135 : !strcmp(value, "150") ? 150 : -1;
            VerifyOrQuit(isolation >= 0);
            continue;
        }
        if (!strcmp(argv[i], "--network-id-timeout"))
        {
            VerifyOrQuit(!timeout && i + 1 < argc);
            const char *value = argv[++i];
            timeout = !strcmp(value, "30") ? 30 : !strcmp(value, "60") ? 60 : !strcmp(value, "120") ? 120 : 0;
            VerifyOrQuit(timeout);
            continue;
        }
        if (!strcmp(argv[i], "--suppress-ack"))
        {
            VerifyOrQuit(haveSettle && !suppress);
            suppress = true;
            continue;
        }
        VerifyOrQuit(!strcmp(argv[i], "--settle-ms") && !haveSettle && i + 1 < argc && *argv[i + 1]);
        haveSettle = true;
        for (const char *p = argv[++i]; *p; ++p)
        {
            VerifyOrQuit(*p >= '0' && *p <= '9');
            settle = settle * 10 + (*p - '0');
            VerifyOrQuit(settle <= 60000);
        }
    }
#ifdef OPENBR_WEIGHT_WIRE
    VerifyOrQuit(!blackoutMs || waitRoute);
    VerifyOrQuit(sendPhase < 0 || (renumber && !blackoutMs));
    VerifyOrQuit(holdWindow == LAB_ELECTION_MS || blackoutMs);
#endif
    VerifyOrQuit(!waitRoute || renumber);
    VerifyOrQuit(!renumber || gate);
    const bool stockGap = (isolation == 135 || isolation == 150) && timeout == 120 && gate;
    VerifyOrQuit(isolation < 135 || stockGap);
    VerifyOrQuit(!gate || (!transit && (stockGap || (isolation == 45 && timeout == 30))));
    VerifyOrQuit(!transit || (custom && !strcmp(custom, "shared")));
    VerifyOrQuit(!custom || stockGap || (isolation == 45 && timeout == 30));
    VerifyOrQuit(!OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE);
    Core sim;
    Node &a = sim.CreateNode(), &b = sim.CreateNode(), &peer = sim.CreateNode(), &lan = sim.CreateNode();
    sim.AdvanceTime(0);
    MeshCoP::Dataset::Info data;
    SuccessOrQuit(data.GenerateRandom(a));
    SuccessOrQuit(data.Update<MeshCoP::Dataset::kNetworkName>().Set(LAB_NAME));
    a.Get<MeshCoP::ActiveDatasetManager>().SaveLocal(data);
    a.Get<ThreadNetif>().Up();
    SuccessOrQuit(a.Get<Mle::Mle>().Start());
    sim.AdvanceTime(13000);
    b.Join(a);
    peer.Join(a);
    sim.AdvanceTime(200000);
    VerifyOrQuit(a.Get<Mle::Mle>().IsLeader() && b.Get<Mle::Mle>().IsRouter() && peer.Get<Mle::Mle>().IsRouter());
    const auto failed = a.Get<Mle::Mle>().GetRloc16();
    const auto survivor = b.Get<Mle::Mle>().GetRloc16();
    Gateway live(b);
    auto step = [&]() { live.Poll(); sim.AdvanceTime(1); };
    for (unsigned i = 0; i < 60000; ++i) step();
    Ip6::Prefix omr;
    SuccessOrQuit(otBorderRoutingGetOmrPrefix(live.ot, &omr));
    VerifyOrQuit(live.valid && live.omr == omr && Published(peer, survivor, omr));
    Gateway leader(a);
    for (unsigned i = 0; i < 30000; ++i) { leader.Poll(); step(); }
    VerifyOrQuit(leader.valid && leader.omr == omr && leader.link == live.link && live.valid && live.omr == omr);
    VerifyOrQuit(otThreadGetLocalLeaderWeight(leader.ot) == 65 && otThreadGetLocalLeaderWeight(live.ot) == 66 &&
                 otThreadGetLocalLeaderWeight(&peer.GetInstance()) == 65 && otThreadGetLeaderWeight(live.ot) == 65);
    Echo echo;
    const auto *host = lan.mInfraIf.FindAddress(live.link);
    VerifyOrQuit(host);
    echo.src = *host;
    unsigned addresses = 0;
    for (auto *addr = otIp6GetUnicastAddresses(&peer.GetInstance()); addr; addr = addr->mNext)
    {
        if (!AsCoreType(&addr->mAddress).MatchesPrefix(omr)) continue;
        VerifyOrQuit(addr->mAddressOrigin == OT_ADDRESS_ORIGIN_SLAAC && addr->mPreferred && addr->mValid);
        echo.dst = AsCoreType(&addr->mAddress);
        ++addresses;
    }
    VerifyOrQuit(addresses == 1);
    auto hop = [&]() {
        uint16_t next;
        return peer.Get<NetworkData::Leader>().RouteLookup(echo.dst, echo.src, next) == kErrorNone ? next : 0xffff;
    };
    VerifyOrQuit(Route(peer, survivor, OT_ROUTE_PREFERENCE_MED) && Route(peer, failed, OT_ROUTE_PREFERENCE_MED));
    printf("manager initial survivor=%04x failed=%04x selected=%04x\n", survivor, failed, hop());
    VerifyOrQuit(hop() == survivor);
    otIp6SetReceiveCallback(live.ot, Echo::Receive, &echo);
#ifdef OPENBR_WEIGHT_RECOVERY
    WeightTrialGateway(&b.Get<NetworkData::Notifier>(), failed);
#endif
    ManagerCommit commit;
    commit.suppress = suppress;
    commit.Start(leader.ot, live.ot);
    const auto startUs = sim.GetNowMicro64();
    const unsigned demote = Now();
    otBorderRoutingSetRoutePreference(live.ot, OT_ROUTE_PREFERENCE_LOW);
    while (Now() - demote < 15000 && (hop() != failed || !Route(peer, survivor, OT_ROUTE_PREFERENCE_LOW))) step();
    VerifyOrQuit(hop() == failed && Route(peer, survivor, OT_ROUTE_PREFERENCE_LOW) && Route(peer, failed, OT_ROUTE_PREFERENCE_MED));
    const unsigned switched = Now();
    while (Now() - switched < settle)
    {
        leader.Poll();
        step();
        VerifyOrQuit(hop() == failed && Route(peer, survivor, OT_ROUTE_PREFERENCE_LOW) &&
                     Route(peer, failed, OT_ROUTE_PREFERENCE_MED));
    }
    VerifyOrQuit(leader.valid && live.valid && live.partition.qualified_router);
    commit.BeforeCut();
    VerifyOrQuit(commit.request >= startUs && commit.request <= startUs + (switched - demote) * 1000);
    const bool observed = commit.ack != 0;
    VerifyOrQuit(!suppress || observed);
    auto failures = [&]() { return otLinkGetCounters(&peer.GetInstance())->mTxDirectMaxRetryExpiry; };
    const unsigned initialFailures = failures();
    const unsigned cut = Now();
#ifdef OPENBR_WEIGHT_WIRE
    WeightIngress ingress;
    weight_wire_init(echo.src.mFields.m8, echo.dst.mFields.m8);
#endif
    ManagerAttach attach(peer);
    if (timeout)
    {
        // Change only B's local MLE timeout, after the complete demotion
        // and ACK observation. No simulated time passes before the cut.
        auto *peerOt = &peer.GetInstance();
        VerifyOrQuit(otThreadGetNetworkIdTimeout(leader.ot) == 120 && otThreadGetNetworkIdTimeout(live.ot) == 120 &&
                     otThreadGetNetworkIdTimeout(peerOt) == 120);
        live.CheckIdentity();
        otThreadSetNetworkIdTimeout(live.ot, timeout);
        live.CheckIdentity();
        VerifyOrQuit(otThreadGetNetworkIdTimeout(live.ot) == timeout && otThreadGetNetworkIdTimeout(leader.ot) == 120 &&
                     otThreadGetNetworkIdTimeout(peerOt) == 120 && Now() == cut);
        printf("timeout leader_s=120 survivor_s=%u peer_s=120 dataset_unchanged=1\n", unsigned(timeout));
    }
    if (isolation >= 0)
    {
        VerifyOrQuit(timeout && observed && !suppress && settle == 10);
        commit.Stop();
        Isolation(sim, a, b, peer, leader, live, isolation, custom, transit, echo, gate, renumber, waitRoute);
#ifdef OPENBR_WEIGHT_WIRE
        AddressTrial addresses;
        if (renumber) addresses.Run(sim, b, peer, leader, live, echo);
#endif
        return 0;
    }
    a.SetPowered(false);
    unsigned published = 0, route = 0, selected = 0, joined = 0, local = 0;
    for (unsigned id = 1; id <= 300; ++id)
    {
        if (id == 6)
        {
            // Leave B's observer active until just before rollback. A frame
            // already transmitted at cut time can still arrive at B.
            commit.Stop();
            printf("cut switch_ms=%u settle_ms=%u request_us=%u ack_us=%u observed=%d suppressed=%d\n",
                   switched - demote, settle, unsigned(commit.request - startUs),
                   commit.ack ? unsigned(commit.ack - startUs) : 0, observed, suppress);
            VerifyOrQuit(!echo.first && hop() == failed && failures() - initialFailures == 4);
            VerifyOrQuit(Route(peer, survivor, OT_ROUTE_PREFERENCE_LOW) && Route(peer, failed, OT_ROUTE_PREFERENCE_MED));
            otBorderRoutingClearRoutePreference(live.ot);
            VerifyOrQuit(otBorderRoutingGetRoutePreference(live.ot) == OT_ROUTE_PREFERENCE_MED);
        }
        echo.sent = id;
#ifdef OPENBR_WEIGHT_WIRE
        ingress.Ping(b, echo.dst, echo.src, id, Now() - cut);
#else
        b.SendEchoRequest(echo.dst, id, 0, 64, &echo.src);
#endif
        for (unsigned i = 0; i < 1000; ++i)
        {
            live.Poll();
#ifdef OPENBR_WEIGHT_WIRE
            if (ingress.holding && live.neighbor && live.valid)
                ingress.Release(b, echo.dst, echo.src, Now() - cut);
#endif
            sim.AdvanceTime(1);
            attach.Poll();
            if (id >= 6 && !local)
            {
                otNetworkDataIterator it = OT_NETWORK_DATA_ITERATOR_INIT;
                otExternalRouteConfig entry;
                SuccessOrQuit(otBorderRouterGetNextRoute(live.ot, &it, &entry));
                if (entry.mPreference == OT_ROUTE_PREFERENCE_MED) local = Now();
            }
            if (!live.promotion) continue;
            if (live.favored) VerifyOrQuit(live.valid && live.omr == omr);
#ifdef OPENBR_WEIGHT_WIRE
            if (!ingress.holding && !ingress.released)
                ingress.Hold(live.promotion - cut);
#endif
            if (!joined && peer.Get<Mle::Mle>().IsAttached() &&
                otThreadGetPartitionId(&peer.GetInstance()) == otThreadGetPartitionId(live.ot))
                joined = Now();
            auto owner = otThreadGetRloc16(live.ot);
            if (!published && Published(b, owner, omr)) published = Now();
            if (!route && Route(b, owner, OT_ROUTE_PREFERENCE_MED)) route = Now();
            if (!selected && Route(peer, owner, OT_ROUTE_PREFERENCE_MED) && hop() == owner) selected = Now();
        }
        if (echo.count >= 6) break;
    }
    attach.Report(cut);
    auto elapsed = [&](unsigned time) { return time ? time - cut : 0; };
    printf("manager demote_ms=%u promotion_ms=%u neighbor_ms=%u favored_ms=%u published_ms=%u route_ms=%u selected_ms=%u "
           "dataset_events=%u restarts=%u first_reply=%u arrival_ms=%u\n", cut - demote, elapsed(live.promotion),
           elapsed(live.neighbor), elapsed(live.favored), elapsed(published), elapsed(route), elapsed(selected),
           live.datasetEvents, live.partition.restarts, echo.first, elapsed(echo.arrived[echo.first]));
    printf("manager local_ms=%u joined_ms=%u restart_ms=%u\n", elapsed(local), elapsed(joined), elapsed(live.restarted));
    live.CheckIdentity();
    if (timeout) VerifyOrQuit(otThreadGetNetworkIdTimeout(live.ot) == timeout &&
                              otThreadGetNetworkIdTimeout(&peer.GetInstance()) == 120);
    VerifyOrQuit(local && local < live.promotion && joined && live.datasetEvents);
    VerifyOrQuit(live.favored <= live.neighbor && live.neighbor < live.promotion + LAB_ELECTION_MS);
    VerifyOrQuit(published >= live.promotion && route >= live.promotion && route <= selected && joined <= selected);
    VerifyOrQuit(live.promotion && live.neighbor && live.favored && published && route && selected && echo.first);
    VerifyOrQuit(live.valid && live.omr == omr && otThreadGetLocalLeaderWeight(live.ot) == 65 &&
                 otThreadGetDeviceRole(live.ot) == OT_DEVICE_ROLE_LEADER && hop() == otThreadGetRloc16(live.ot));
    // A resolver restart may release several queued requests in one poll.
    // Match each reply to its original request, even across probe intervals.
    VerifyOrQuit(echo.count == 6 && echo.first + 5 == echo.sent);
    for (unsigned i = echo.first; i <= echo.sent; ++i)
    {
        VerifyOrQuit(echo.arrived[i] >= selected && elapsed(echo.arrived[i]) >= (i - 1) * 1000);
        printf("manager reply=%u sent_ms=%u arrival_ms=%u\n", i, (i - 1) * 1000, elapsed(echo.arrived[i]));
    }
#ifdef OPENBR_WEIGHT_WIRE
    if (argc == 1) VerifyOrQuit(ingress.queued == 2 && ingress.waited == 1228 && !live.partition.restarts);
    ingress.Check();
    printf("PASS  automatic manager wired ingress and six Ethernet replies\n");
#endif
#ifdef OPENBR_WEIGHT_RECOVERY
    VerifyOrQuit(route == live.promotion && published == live.promotion);
    // Arrival must follow selection. The parent can observe the new child
    // a few milliseconds before the child finishes attaching.
    if (argc == 1) VerifyOrQuit(selected <= live.neighbor && elapsed(echo.arrived[echo.first]) < 132000);
#else
    VerifyOrQuit(published == route);
    if (argc == 1) VerifyOrQuit(route > live.neighbor && echo.first == 174);
#endif
    printf("PASS  automatic manager leader loss\n");
}
