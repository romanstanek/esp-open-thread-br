// Independent simulated nodes. Only the leader runs the firmware's
// Ethernet worker. Peers register through the public Thread APIs.
#include <bitset>
#include <openthread/backbone_router_ftd.h>
#include <openthread/link.h>
#include <openthread/thread_ftd.h>
#include <openthread/udp.h>
#include "platform/nexus_core.hpp"
#include "platform/nexus_node.hpp"

using namespace ot;
using namespace ot::Nexus;
extern "C" {
void mlr_set_owner(otInstance *instance);
void mlr_start(otInstance *instance);
void mlr_step(otInstance *instance, uint32_t elapsed);
bool mlr_ready(void);
bool mlr_joined(void);
void mlr_arm(void);
void mlr_withdraw(otInstance *);
void mlr_restart(otInstance *);
void mlr_auto_start(const uint8_t host[16]);
void mlr_auto_arm(const uint8_t host[16]);
void mlr_regrant_queued(otInstance *, const uint8_t host[16], unsigned fresh_id);
unsigned mlr_queue_before_deadline(const uint8_t host[16]);
bool mlr_expired(unsigned drops);
void mlr_standby(otInstance *, const uint8_t host[16]);
void lab_btmf_role_changed(otInstance *);
void mlr_trial(otInstance *, const uint8_t host[16], unsigned id);
void mlr_auto_send(otInstance *, const uint8_t host[16], unsigned id, bool renumber);
bool mlr_active(void);
void mlr_inject(otInstance *, unsigned id);
void mlr_maximum(otInstance *, unsigned id);
unsigned mlr_reports(void);
void mlr_wired(bool join);
unsigned mlr_frames(void);
void mlr_input(const uint8_t *data);
}

static Ip6::Address group, host;
struct Receiver {
    otUdpSocket socket{};
    unsigned received = 0;
    unsigned id = 0;
    unsigned hops = 1;
    unsigned length = 8;
};

static void Receive(void *context, otMessage *message, const otMessageInfo *info)
{
    Receiver &receiver = *static_cast<Receiver *>(context);
    uint8_t bytes[1232];
    uint16_t offset = otMessageGetOffset(message);
    VerifyOrQuit(otMessageGetLength(message) == offset + receiver.length);
    VerifyOrQuit(otMessageRead(message, offset, bytes, receiver.length) == receiver.length);
    if (receiver.length == 23) {
        VerifyOrQuit(otIp6IsAddressEqual(&info->mPeerAddr, &host) && info->mPeerPort == 49172);
        VerifyOrQuit(otIp6IsAddressEqual(&info->mSockAddr, &group) && info->mSockPort == 49170);
        VerifyOrQuit(info->mHopLimit == 8 - receiver.hops && !info->mIsHostInterface);
        VerifyOrQuit(!memcmp(bytes, "OBR1-1234567890abcdef-", 22));
        VerifyOrQuit(bytes[22] == (receiver.received == 0 ? '0' : '5'));
        receiver.received++;
        return;
    }
    VerifyOrQuit(otIp6IsAddressEqual(&info->mPeerAddr, &host) && info->mPeerPort == 49153);
    VerifyOrQuit(otIp6IsAddressEqual(&info->mSockAddr, &group) && info->mSockPort == 5540);
    VerifyOrQuit(info->mHopLimit == 64 - receiver.hops && !info->mIsHostInterface);
    if (receiver.length == 8) {
        for (unsigned i = 0; i < 7; i++) VerifyOrQuit(!bytes[i]);
        VerifyOrQuit(bytes[7] == receiver.id);
    } else {
        for (unsigned i = 0; i < receiver.length; i++)
            VerifyOrQuit(bytes[i] == static_cast<uint8_t>(48 + i + receiver.id));
    }
    receiver.received++;
}

static void Listen(Node &node, Receiver &receiver)
{
    otSockAddr address{};
    address.mPort = 5540;
    SuccessOrQuit(otUdpOpen(&node.GetInstance(), &receiver.socket, Receive, &receiver));
    SuccessOrQuit(otUdpBind(&node.GetInstance(), &receiver.socket, &address, OT_NETIF_THREAD_INTERNAL));
}

static unsigned Remaining(otInstance *instance)
{
    otBackboneRouterMulticastListenerIterator it = OT_BACKBONE_ROUTER_MULTICAST_LISTENER_ITERATOR_INIT;
    otBackboneRouterMulticastListenerInfo entry;
    while (otBackboneRouterMulticastListenerGetNext(instance, &it, &entry) == OT_ERROR_NONE)
        if (otIp6IsAddressEqual(&entry.mAddress, &group)) return entry.mTimeout;
    return 0;
}

static uint8_t incoming[56];
static unsigned arrivals;

static void FromThread(otMessage *message, void *)
{
    uint8_t bytes[sizeof(incoming)];
    if (otMessageGetLength(message) == sizeof(bytes) &&
        otMessageRead(message, 0, bytes, sizeof(bytes)) == sizeof(bytes) &&
        !memcmp(bytes + 24, group.mFields.m8, 16) && bytes[6] == 17 &&
        bytes[40] == 0x15 && bytes[41] == 0xa4) {
        VerifyOrQuit(otMessageGetOrigin(message) == OT_MESSAGE_ORIGIN_THREAD_NETIF);
        VerifyOrQuit(bytes[7] == 32 && bytes[42] == 0x15 && bytes[43] == 0xa4);
        memcpy(incoming, bytes, sizeof(bytes));
        arrivals++;
    }
    otMessageFree(message);
}

#include "matter_mlr.hpp"

int main(int argc, char **argv)
{
    if (argc == 3 && !strcmp(argv[1], "--matter")) return MatterMlr(argv[2], false);
    if (argc == 3 && !strcmp(argv[1], "--matter-outage")) return MatterMlr(argv[2], true);
    bool single = argc == 2 && !strcmp(argv[1], "--leader-probe");
    bool healthy = argc == 2 && !strcmp(argv[1], "--healthy-probe");
    bool asymmetric = argc == 2 && !strcmp(argv[1], "--asymmetric-probe");
    bool early = argc == 2 && !strcmp(argv[1], "--periodic-30");
    bool late = argc == 2 && !strcmp(argv[1], "--periodic-90");
    bool adaptive = argc == 5 && !strcmp(argv[1], "--adaptive-phase");
    bool phase = adaptive || (argc == 5 && !strcmp(argv[1], "--periodic-phase"));
    bool cadence = argc == 4 && !strcmp(argv[1], "--cadence");
    bool live = argc == 3 && !strcmp(argv[1], "--cadence-live");
    bool periodic = early || late || phase || cadence || live;
    bool bothFaded = live && !strcmp(argv[2], "both");
    unsigned fadeMs = 0;
    unsigned reservationAge = early ? 30000 : late ? 90000 : 2000;
    unsigned leaderOffset = 1000, peerOffset = 1000;
    unsigned period = 5000, retry = 5000;
    if (cadence) {
        VerifyOrQuit(!strcmp(argv[2], "1000") || !strcmp(argv[2], "5000"));
        VerifyOrQuit(!strcmp(argv[3], "1000") || !strcmp(argv[3], "5000"));
        period = !strcmp(argv[2], "1000") ? 1000 : 5000;
        retry = !strcmp(argv[3], "1000") ? 1000 : 5000;
        VerifyOrQuit(retry <= period);
        reservationAge = 90000;
        leaderOffset = peerOffset = 500;
    } else if (live) {
        if (!strcmp(argv[2], "brief")) fadeMs = 2000;
        else if (bothFaded || !strcmp(argv[2], "sustained")) fadeMs = 5000;
        else VerifyOrQuit(!strcmp(argv[2], "healthy"));
        reservationAge = 90000;
        leaderOffset = peerOffset = 500;
        retry = 1000;
    } else if (phase) {
        if (adaptive) retry = 1000;
        auto milliseconds = [](const char *arg) {
            unsigned value = 0;
            VerifyOrQuit(*arg && strlen(arg) <= 5);
            for (; *arg; ++arg) {
                VerifyOrQuit(*arg >= '0' && *arg <= '9');
                value = value * 10 + (*arg - '0');
            }
            return value;
        };
        reservationAge = milliseconds(argv[2]);
        VerifyOrQuit(reservationAge == 30000 || reservationAge == 60000 || reservationAge == 90000);
        leaderOffset = milliseconds(argv[3]);
        peerOffset = milliseconds(argv[4]);
        auto valid = [](unsigned ms) { return ms >= 500 && ms <= 4500 && ms % 100 == 0; };
        VerifyOrQuit(valid(leaderOffset) && valid(peerOffset));
    }
    bool probe = periodic || single || healthy || asymmetric || (argc == 2 && !strcmp(argv[1], "--both-probe"));
    bool cut = probe || (argc == 2 && !strcmp(argv[1], "--power-cut"));
    VerifyOrQuit(argc == 1 || cut);
    Core sim;
    Node &br = sim.CreateNode();
    Node &peer = sim.CreateNode();
    Node &sleepy = sim.CreateNode();
    sim.AdvanceTime(0);
    AllowLinkBetween(br, peer);
    AllowLinkBetween(peer, sleepy);
    br.Form();
    sim.AdvanceTime(15000);
    VerifyOrQuit(br.Get<Mle::Mle>().IsLeader());
    auto *instance = &br.GetInstance();
    if (getenv("OPENBR_BMLR_FIXTURE")) {
        printf("bmlr_prefix ");
        for (auto byte : otThreadGetMeshLocalPrefix(instance)->m8) printf("%02x", byte);
        puts("");
    }
    mlr_set_owner(instance);
    SuccessOrQuit(otSetStateChangedCallback(instance, [](otChangedFlags flags, void *context) {
        if (flags & OT_CHANGED_THREAD_BACKBONE_ROUTER_STATE)
            lab_btmf_role_changed(static_cast<otInstance *>(context));
    }, instance));
    mlr_start(instance);
    auto advance = [&](unsigned ms) {
        for (unsigned i = 0; i < ms; i += 100) {
            sim.AdvanceTime(100);
            mlr_step(instance, 100);
        }
    };
    advance(10000);
    VerifyOrQuit(otBackboneRouterGetState(instance) == OT_BACKBONE_ROUTER_STATE_PRIMARY);
    auto &local = br.Get<BackboneRouter::Local>();
    BackboneRouter::Config config;
    local.GetConfig(config);
    config.mMlrTimeout = 300;
    SuccessOrQuit(local.SetConfig(config));
    SuccessOrQuit(local.AddService(BackboneRouter::Local::kForceRegistration));
    auto attach = [&](Node &node) {
        node.Join(br, Node::kAsFtd);
        // A REED may still be a child at 120 s. Require actual router
        // promotion within Nexus's 200 s formation window.
        unsigned elapsed = 0;
        while (elapsed < 200000 && !node.Get<Mle::Mle>().IsRouter()) {
            advance(1000);
            elapsed += 1000;
        }
        VerifyOrQuit(node.Get<Mle::Mle>().IsRouter());
        printf("router promoted by %u ms\n", elapsed);
        advance(10000);
    };
    attach(peer);
    VerifyOrQuit(peer.Get<BackboneRouter::Leader>().GetConfig().GetMlrTimeout() == 300);
    sleepy.Join(peer, Node::kAsSed);
    SuccessOrQuit(sleepy.Get<DataPollSender>().SetExternalPollPeriod(5000));
    advance(20000);
    VerifyOrQuit(sleepy.Get<Mle::Mle>().IsChild() && !otThreadGetLinkMode(&sleepy.GetInstance()).mRxOnWhenIdle);

    Receiver routerRx, sleepyRx;
    Listen(peer, routerRx);
    Listen(sleepy, sleepyRx);
    SuccessOrQuit(group.FromString("ff35:40:fd01::1234"));
    SuccessOrQuit(host.FromString("fd5a:33b4:1701:1::2"));
    mlr_arm();
    VerifyOrQuit(!mlr_ready() && !Remaining(instance));
    SuccessOrQuit(otIp6SubscribeMulticastAddress(&peer.GetInstance(), &group));
    advance(10000);
    VerifyOrQuit(mlr_ready() && mlr_reports() && Remaining(instance));
    routerRx.id = 1;
    mlr_inject(instance, 1);
    advance(10000);
    VerifyOrQuit(routerRx.received == 1 && sleepyRx.received == 0);
    puts("PASS  peer MLR grants UDP delivery through MPL to the subscribed router");

    // Feed only genuine OT receive callbacks to the lwIP hook. Nexus
    // otherwise forwards to its own simulated infrastructure interface.
    otIp6SetReceiveCallback(instance, FromThread, nullptr);
    otIp6SetReceiveFilterEnabled(instance, true);
    otNetifAddress source{};
    SuccessOrQuit(otIp6AddressFromString("fd5a:33b4:1701:2::3", &source.mAddress));
    source.mPrefixLength = 64;
    source.mPreferred = source.mValid = true;
    SuccessOrQuit(otIp6AddUnicastAddress(&peer.GetInstance(), &source));
    auto reverse = [&](uint8_t id, unsigned frames) {
        unsigned before = arrivals;
        uint8_t data[8] = {0, 0, 0, 0, 0, 0, 0, id};
        otMessageInfo info{};
        info.mPeerAddr = group;
        info.mPeerPort = 5540;
        info.mSockAddr = source.mAddress;
        info.mHopLimit = 32;
        auto *msg = otUdpNewMessage(&peer.GetInstance(), nullptr);
        VerifyOrQuit(msg);
        SuccessOrQuit(otMessageAppend(msg, data, sizeof(data)));
        SuccessOrQuit(otUdpSend(&peer.GetInstance(), &routerRx.socket, msg, &info));
        advance(3000);
        VerifyOrQuit(arrivals == before + 1);
        VerifyOrQuit(!memcmp(incoming + 8, source.mAddress.mFields.m8, 16));
        VerifyOrQuit(!memcmp(incoming + 48, data, sizeof(data)));
        mlr_input(incoming);
        VerifyOrQuit(mlr_frames() == frames);
    };
    reverse(11, 0);
    mlr_wired(true);
    reverse(12, 1);
    mlr_wired(false);
    reverse(13, 1);
    puts("PASS  Thread UDP decapsulates and crosses Ethernet only between MLD report and Done");

    unsigned previous = Remaining(instance);
    unsigned reports = mlr_reports();
    bool renewed = false;
    for (unsigned i = 0; i < 301; i++) {
        advance(1000);
        unsigned left = Remaining(instance);
        VerifyOrQuit(left && mlr_ready());
        if (left > previous) renewed = true;
        previous = left;
    }
    VerifyOrQuit(renewed && mlr_reports() > reports);
    SuccessOrQuit(otIp6UnsubscribeMulticastAddress(&peer.GetInstance(), &group));
    advance(2000);
    unsigned left = Remaining(instance);
    VerifyOrQuit(left > 2 && mlr_ready());
    advance((left - 2) * 1000);
    VerifyOrQuit(Remaining(instance) && mlr_ready());
    advance(5000);
    VerifyOrQuit(!Remaining(instance) && !mlr_ready());
    mlr_inject(instance, 2);
    advance(5000);
    VerifyOrQuit(routerRx.received == 1 && !sleepyRx.received);
    puts("PASS  MLR renewal crosses the original lease and unsubscribe expires the wired join");

    SuccessOrQuit(otIp6SubscribeMulticastAddress(&sleepy.GetInstance(), &group));
    advance(30000);
    VerifyOrQuit(peer.Get<ChildTable>().HasSleepyChildWithAddress(group));
    VerifyOrQuit(mlr_ready() && Remaining(instance));
    unsigned polls = sleepy.Get<Mac::Mac>().GetCounters().mTxDataPoll;
    // The intermediate parent forwards the decapsulated inner packet
    // indirectly to its child. That consumes one additional hop.
    sleepyRx.hops = 2;
    sleepyRx.id = 3;
    mlr_inject(instance, 3);
    advance(20000);
    VerifyOrQuit(sleepy.Get<Mac::Mac>().GetCounters().mTxDataPoll > polls);
    VerifyOrQuit(routerRx.received == 1 && sleepyRx.received == 1);
    puts("PASS  sleepy child receives one UDP group packet through its proxy router");
    sleepyRx.length = 1232;
    sleepyRx.id = 4;
    mlr_maximum(instance, 4);
    advance(30000);
    VerifyOrQuit(routerRx.received == 1 && sleepyRx.received == 2);
    puts("PASS  1280-byte IPv6 multicast reassembled at a sleepy peer through its parent");

    reports = mlr_reports();
    mlr_withdraw(instance);
    advance(30000);
    VerifyOrQuit(!mlr_active() && !mlr_ready() && !Remaining(instance));
    VerifyOrQuit(!peer.Get<BackboneRouter::Leader>().HasPrimary());
    mlr_restart(instance);
    advance(30000);
    VerifyOrQuit(otBackboneRouterGetState(instance) == OT_BACKBONE_ROUTER_STATE_PRIMARY);
    VerifyOrQuit(mlr_reports() > reports && Remaining(instance));
    VerifyOrQuit(!mlr_active() && !mlr_ready());
    mlr_inject(instance, 6);
    advance(10000);
    VerifyOrQuit(sleepyRx.received == 2);
    mlr_arm();
    VerifyOrQuit(mlr_ready());
    sleepyRx.length = 8;
    sleepyRx.id = 7;
    mlr_inject(instance, 7);
    advance(20000);
    VerifyOrQuit(sleepyRx.received == 3 && routerRx.received == 1);
    puts("PASS  proxy registration recovers after primary withdrawal and traffic waits for explicit re-arm");
    Node &alternate = sim.CreateNode();
    Node &wired = sim.CreateNode();
    sim.AdvanceTime(0);
    wired.mInfraIf.AddAddress(host);
    AllowLinkBetween(br, alternate);
    AllowLinkBetween(peer, alternate);
    attach(alternate);
    alternate.Get<BorderRouter::InfraIf>().Init(1, true);
    auto &backup = alternate.Get<BackboneRouter::Local>();
    backup.SetRegistrationJitter(1);
    backup.SetEnabled(true);
    advance(10000);
    VerifyOrQuit(local.IsPrimary() && !backup.IsPrimary() && !Remaining(&alternate.GetInstance()));
    mlr_withdraw(instance);
    unsigned handoff = 0;
    while (handoff < 30000 && !Remaining(&alternate.GetInstance())) {
        advance(100);
        handoff += 100;
    }
    VerifyOrQuit(backup.IsPrimary() && Remaining(&alternate.GetInstance()));
    printf("alternate registration observed by %u ms\n", handoff);
    sleepyRx.id = 9;
    Message *message = wired.Get<Ip6::Ip6>().NewMessage();
    VerifyOrQuit(message);
    uint8_t data[8] = {0, 0, 0, 0, 0, 0, 0, 9};
    SuccessOrQuit(message->AppendBytes(data, sizeof(data)));
    wired.mInfraIf.SendUdp(host, group, 49153, 5540, *message);
    advance(20000);
    VerifyOrQuit(sleepyRx.received == 4 && routerRx.received == 1);
    VerifyOrQuit(!mlr_active() && !mlr_ready() && !Remaining(instance));
    SuccessOrQuit(host.FromString("fd31:42::20"));
    mlr_auto_start(host.mFields.m8);
    mlr_restart(instance);
    advance(10000);
    VerifyOrQuit(backup.IsPrimary() && !local.IsPrimary() && !mlr_active());
    mlr_standby(instance, host.mFields.m8);
    const unsigned expires = 300000 - reservationAge;
    if (!periodic) advance(reservationAge);
    VerifyOrQuit(!mlr_active() && !mlr_ready() && sleepyRx.received == 4);
    reports = mlr_reports();
    const auto partition = otThreadGetPartitionId(instance);
    const auto target = alternate.Get<Mle::Mle>().GetMeshLocalRloc();
    using ReplyMask = std::bitset<94>; // 90 healthy 1 Hz probes and four unanswered
    struct Replies {
        Replies(unsigned id, unsigned offset) : base(id), next(offset) {}
        unsigned base, next;
        ReplyMask mask{};
        unsigned sent = 0, misses = 0, firstMiss = 0, lastSent = 0;
    } leaderReplies{100, leaderOffset}, peerReplies{200, peerOffset};
    auto reply = [](void *context, otMessage *, const otMessageInfo *, const otIcmp6Header *header) {
        const auto &icmp = *AsCoreTypePtr(header);
        if (icmp.GetType() != Ip6::Icmp6Header::kTypeEchoReply) return;
        auto &seen = *static_cast<Replies *>(context);
        unsigned index = icmp.GetId() - seen.base;
        VerifyOrQuit(index < (seen.sent ? seen.sent : 4) && !seen.mask[index]);
        seen.mask[index] = true;
    };
    Ip6::Icmp::Handler leaderHandler(reply, &leaderReplies), peerHandler(reply, &peerReplies);
    if (probe) {
        SuccessOrQuit(br.Get<Ip6::Icmp>().RegisterHandler(leaderHandler));
        SuccessOrQuit(peer.Get<Ip6::Icmp>().RegisterHandler(peerHandler));
    }
    // Each sender uses only its phase and reply history from reservation.
    // Neither schedule is restarted or told about the power cut.
    unsigned clockMs = 0;
    auto periodicSend = [&](Node &node, Replies &seen) {
        if (clockMs != seen.next || seen.misses == 4) return;
        // Check once at the retry deadline. A success preserves the normal
        // period measured from transmission, even with a shorter deadline.
        if (seen.sent && clockMs == seen.lastSent + retry) {
            if (seen.mask[seen.sent - 1]) {
                seen.misses = 0;
                seen.next = seen.lastSent + period;
                if (seen.next > clockMs) return;
            } else {
                if (!seen.misses) seen.firstMiss = seen.lastSent;
                if (++seen.misses == 4) return;
            }
        }
        VerifyOrQuit(seen.sent < seen.mask.size());
        node.SendEchoRequest(target, seen.base + seen.sent, 0, 64);
        seen.lastSent = clockMs;
        seen.next = clockMs + retry;
        ++seen.sent;
    };
    auto tick = [&]() {
        periodicSend(br, leaderReplies);
        periodicSend(peer, peerReplies);
        clockMs += 100;
    };
    const unsigned beforeCut = reservationAge / period;
    ReplyMask expectedMask;
    for (unsigned i = 0; i < beforeCut; ++i) expectedMask[i] = true;
    if (periodic) {
        for (unsigned elapsed = 0; elapsed < reservationAge; elapsed += 100) {
            tick();
            advance(100);
            VerifyOrQuit(backup.IsPrimary() && !local.IsPrimary() && !mlr_joined());
        }
        VerifyOrQuit(leaderReplies.sent == beforeCut && peerReplies.sent == beforeCut &&
                     leaderReplies.mask == expectedMask && peerReplies.mask == expectedMask);
    }
    auto retries = [](Node &node) { return otLinkGetCounters(&node.GetInstance())->mTxDirectMaxRetryExpiry; };
    unsigned leaderStart = retries(br), peerStart = retries(peer);
    auto sendProbe = [&](unsigned elapsed) {
        if (periodic) {
            tick();
            if (elapsed == (phase || cadence ? 25000u : 21000u)) {
                VerifyOrQuit(leaderReplies.misses == 4 && peerReplies.misses == 4 &&
                             leaderReplies.sent == beforeCut + 4 && peerReplies.sent == beforeCut + 4 &&
                             leaderReplies.mask == expectedMask && peerReplies.mask == expectedMask);
                if (cadence || phase) {
                    VerifyOrQuit(leaderReplies.firstMiss == reservationAge + leaderOffset &&
                                 peerReplies.firstMiss == reservationAge + peerOffset &&
                                 leaderReplies.lastSent == leaderReplies.firstMiss + 3 * retry &&
                                 peerReplies.lastSent == peerReplies.firstMiss + 3 * retry);
                }
                if (adaptive) {
                    printf("adaptive age=%u offsets=%u,%u sent=%u,%u first_ms=%u,%u last_ms=%u,%u retry_expiries=%u,%u\n",
                           reservationAge, leaderOffset, peerOffset, leaderReplies.sent, peerReplies.sent,
                           leaderReplies.firstMiss, peerReplies.firstMiss, leaderReplies.lastSent,
                           peerReplies.lastSent, retries(br) - leaderStart, retries(peer) - peerStart);
                } else if (cadence) {
                    printf("cadence period=%u retry=%u sent=%u,%u first_ms=%u,%u last_ms=%u,%u retry_expiries=%u,%u\n",
                           period, retry, leaderReplies.sent, peerReplies.sent,
                           leaderReplies.firstMiss, peerReplies.firstMiss, leaderReplies.lastSent,
                           peerReplies.lastSent, retries(br) - leaderStart, retries(peer) - peerStart);
                } else if (phase) {
                    printf("phase age=%u offsets=%u,%u sent=%u,%u retry_expiries=%u,%u\n", reservationAge,
                           leaderOffset, peerOffset, leaderReplies.sent, peerReplies.sent,
                           retries(br) - leaderStart, retries(peer) - peerStart);
                } else {
                    printf("periodic age=%u sent=%u retry_expiries=%u,%u\n", reservationAge, leaderReplies.sent,
                           retries(br) - leaderStart, retries(peer) - peerStart);
                }
            }
            return;
        }
        if (probe && elapsed == 17000) {
            printf("probe replies=%lu,%lu retry_expiries=%u,%u\n",
                   leaderReplies.mask.to_ulong(), peerReplies.mask.to_ulong(),
                   retries(br) - leaderStart, retries(peer) - peerStart);
            VerifyOrQuit(leaderReplies.mask == (healthy ? 15u : 0u) && peerReplies.mask == leaderReplies.mask);
        }
        if (!probe || elapsed > 16000 || elapsed % 5000 != 1000) return;
        br.SendEchoRequest(target, 100 + elapsed / 5000, 0, 64);
        if (!single) peer.SendEchoRequest(target, 200 + elapsed / 5000, 0, 64);
    };
    if (healthy || asymmetric || live) {
        // Drop ACK-requested data toward the primary from selected neighbors.
        struct Fade {
            unsigned parent, leader, primary, hits;
            bool both;
        } fade{peer.GetId(), br.GetId(), alternate.GetId(), 0, bothFaded};
        if (fadeMs) {
            sim.SetRadioImpairmentHook([](const RadioPacketInfo &info, std::vector<uint8_t> &frame,
                                          PacketAction &action, void *context) {
                auto &f = *static_cast<Fade *>(context);
                if ((info.mTxNodeId == f.parent || (f.both && info.mTxNodeId == f.leader)) &&
                    info.mRxNodeId == f.primary && !info.mIsAck &&
                    !frame.empty() && (frame[0] & 0x27) == 0x21) {
                    ++f.hits;
                    action.mDrop = true;
                }
            }, &fade);
        }
        if (asymmetric) {
            alternate.SetPosition(10.0f, 0.0f);
            alternate.SetRadioRange(5.0f);
            br.SetRadioRange(100.0f);
            peer.SetRadioRange(100.0f);
        }
        for (unsigned elapsed = 0; elapsed < 310000; elapsed += 100) {
            if (live) {
                if (fadeMs && elapsed == fadeMs) sim.SetRadioImpairmentHook(nullptr);
                if (elapsed < 20000) tick();
            } else sendProbe(elapsed);
            if (asymmetric && elapsed == 17000) alternate.SetRadioRange(100.0f);
            advance(100);
            VerifyOrQuit(backup.IsPrimary() && !local.IsPrimary() && !mlr_joined() &&
                         br.Get<Mle::Mle>().IsLeader() && otThreadGetPartitionId(instance) == partition);
        }
        VerifyOrQuit(!mlr_active() && Remaining(&alternate.GetInstance()));
        if (live) {
            printf("cadence_live mode=%s sent=%u,%u received=%zu,%zu\n", argv[2], leaderReplies.sent,
                   peerReplies.sent, leaderReplies.mask.count(), peerReplies.mask.count());
            VerifyOrQuit((fadeMs == 0 || fade.hits) && leaderReplies.misses == (bothFaded ? 4u : 0u) &&
                         peerReplies.misses == (fadeMs == 5000 ? 4u : 0u));
        }
        leaderReplies.mask = peerReplies.mask = 0;
        br.SendEchoRequest(target, 100, 0, 64);
        peer.SendEchoRequest(target, 200, 0, 64);
        advance(5000);
        VerifyOrQuit(leaderReplies.mask == 1 && peerReplies.mask == 1 &&
                     backup.IsPrimary() && !mlr_joined());
        SuccessOrQuit(otUdpClose(&peer.GetInstance(), &routerRx.socket));
        SuccessOrQuit(otUdpClose(&sleepy.GetInstance(), &sleepyRx.socket));
        puts("PASS  live primary retained during probe control");
        return 0;
    }
    // Track each observer's direct link separately from the leader
    // removing the original router ID. Neither observation drives probes.
    const uint16_t originalRloc = alternate.Get<Mle::Mle>().GetRloc16();
    unsigned lostLeader = 0, lostParent = 0, removed = 0, zeroLeader = 0, zeroParent = 0;
    // Sample the leader's release conditions without altering the route.
    unsigned lastVia = 0, lastFinite = 0, lastAge = 0, resets = 0;
    unsigned previousCost = 0, increases = 0;
    auto observeRelease = [&](unsigned elapsed) {
        auto &table = br.Get<RouterTable>();
        auto *router = table.FindRouterByRloc16(originalRloc);
        if (!router) return;
        unsigned age = TimerMilli::GetNow() - router->GetLastHeard();
        bool via = table.FindNextHopTowards(*router) != nullptr;
        bool finite = table.GetLinkCost(*router) < Mle::kMaxRouteCost;
        if (via) {
            if (previousCost && router->GetCost() > previousCost) ++increases;
            previousCost = router->GetCost();
            lastVia = elapsed + 100;
        }
        if (finite) lastFinite = elapsed + 100;
        if (elapsed && age != lastAge + 100) {
            // Distinguish direct quality loss from later indirect route loss.
            VerifyOrQuit(age <= 100 && elapsed == (resets ? lastVia : lastFinite));
            ++resets;
        }
        lastAge = age;
    };
    auto observeLink = [&](Node &node, unsigned elapsed, unsigned &lost, unsigned &zero) {
        otRouterInfo info{};
        auto error = otThreadGetRouterInfo(&node.GetInstance(), originalRloc, &info);
        VerifyOrQuit(error == OT_ERROR_NONE || error == OT_ERROR_NOT_FOUND);
        if (error == OT_ERROR_NONE && !info.mLinkQualityOut && !zero) {
            VerifyOrQuit(elapsed);
            zero = elapsed;
        }
        if (error == OT_ERROR_NOT_FOUND || !info.mLinkEstablished) {
            VerifyOrQuit(elapsed);
            if (!lost) lost = elapsed;
        } else VerifyOrQuit(!lost);
        if (&node == &br && error == OT_ERROR_NOT_FOUND && !removed) removed = elapsed;
    };
    if (cut) {
        alternate.SetPowered(false);
        VerifyOrQuit(!alternate.IsPowered() && br.Get<BackboneRouter::Leader>().HasPrimary());
    } else {
        backup.SetEnabled(false);
    }
    const unsigned limit = cut ? 420000 : 30000;
    unsigned primary = 0, registered = 0, ready = 0;
    for (; ready < limit; ready += 100) {
        if (cut) {
            if (cadence && !removed) observeRelease(ready);
            observeLink(br, ready, lostLeader, zeroLeader);
            observeLink(peer, ready, lostParent, zeroParent);
        }
        sendProbe(ready);
        VerifyOrQuit(br.Get<Mle::Mle>().IsLeader() && otThreadGetPartitionId(instance) == partition);
        if (!primary && local.IsPrimary()) primary = ready;
        if (!registered && Remaining(instance) && mlr_reports() > reports) registered = ready;
        if (mlr_joined()) {
            VerifyOrQuit(primary && registered && ready < expires);
            break;
        }
        // A fresh registration must be reflected by the next worker
        // snapshot unless the original permission has already expired.
        if (cut && registered && ready >= expires) break;
        VerifyOrQuit(!registered || ready - registered < 1000);
        advance(100);
    }
    VerifyOrQuit(primary && registered && ready < limit && local.IsPrimary() && Remaining(instance));
    VerifyOrQuit(cut ? !alternate.IsPowered() : !backup.IsPrimary());
    if (cut) {
        VerifyOrQuit(lostLeader && lostParent && removed && removed <= primary);
        if (cadence) VerifyOrQuit(increases > 0);
        if (cadence) printf("release via_until_ms=%u finite_until_ms=%u age_ms=%u resets=%u\n",
                            lastVia, lastFinite, lastAge, resets);
        printf("zero_quality leader_ms=%u parent_ms=%u\n", zeroLeader, zeroParent);
        printf("links leader_ms=%u parent_ms=%u removed_ms=%u\n", lostLeader, lostParent, removed);
    }
    printf("standby primary by %u ms\n", primary);
    printf("original registration observed by %u ms\n", registered);
    const bool rearm = !mlr_joined();
    if (rearm) {
        VerifyOrQuit(cut && ready >= expires);
        advance(5000);
        VerifyOrQuit(!mlr_joined() && !mlr_active() && !mlr_ready());
        mlr_auto_arm(host.mFields.m8);
        ready += 5000;
        printf("explicit rearm by %u ms\n", ready);
    } else {
        printf("standby joined by %u ms\n", ready);
    }
    VerifyOrQuit(mlr_joined() && mlr_active() && mlr_ready());
    sleepyRx.id = 8;
    mlr_auto_send(instance, host.mFields.m8, 8, false);
    unsigned delivery = 0;
    while (delivery < 20000 && sleepyRx.received == 4) {
        advance(100);
        delivery += 100;
    }
    VerifyOrQuit(sleepyRx.received == 5);
    printf("%s delivered by %u ms\n", rearm ? "rearmed" : "standby", ready + delivery);
    advance(20000 - delivery); // keep observing for duplicates
    VerifyOrQuit(sleepyRx.received == 5 && routerRx.received == 1);
    puts("PASS  sleepy proxy registers with alternate primary and returns after failback");
    if (cut) {
        // Token expiry is immediate. lwIP leaves on the next 1 s worker tick.
        if (!rearm && ready + 20000 < expires + 1000)
            advance(expires + 1000 - ready - 20000);
        VerifyOrQuit(mlr_joined() == rearm && !alternate.IsPowered());
        VerifyOrQuit(sleepyRx.received == 5 && local.IsPrimary() && Remaining(instance));
        // Restore power without provisioning a new dataset. Nexus replaces
        // the OT instance on reset, so reacquire all component references.
        alternate.SetPowered(true);
        auto *restored = &alternate.GetInstance();
        SuccessOrQuit(otIp6SetEnabled(restored, true));
        SuccessOrQuit(otThreadSetEnabled(restored, true));
        unsigned reboot = 0;
        while (reboot < 200000 && !alternate.Get<Mle::Mle>().IsRouter()) {
            advance(100);
            reboot += 100;
            VerifyOrQuit(local.IsPrimary() && br.Get<Mle::Mle>().IsLeader() &&
                         otThreadGetPartitionId(instance) == partition && mlr_joined() == rearm);
        }
        VerifyOrQuit(alternate.Get<Mle::Mle>().IsRouter() && otThreadGetPartitionId(restored) == partition);
        printf("restored router by %u ms\n", reboot);
        alternate.Get<BorderRouter::InfraIf>().Init(1, true);
        auto &returning = alternate.Get<BackboneRouter::Local>();
        returning.SetRegistrationJitter(1);
        returning.SetEnabled(true);
        auto stable = [&]() {
            VerifyOrQuit(local.IsPrimary() && br.Get<Mle::Mle>().IsLeader() &&
                         otThreadGetPartitionId(instance) == partition && Remaining(instance));
            VerifyOrQuit(otBackboneRouterGetState(restored) == OT_BACKBONE_ROUTER_STATE_SECONDARY &&
                         !Remaining(restored) && otThreadGetPartitionId(restored) == partition);
        };
        for (unsigned i = 0; i < 300; ++i) {
            advance(100);
            stable();
            VerifyOrQuit(mlr_joined() == rearm && mlr_active() == rearm);
        }
        // A consumed standby deadline stays closed across the reboot.
        // Preserve a still-live direct grant instead of replacing it.
        if (!rearm) mlr_auto_arm(host.mFields.m8);
        sleepyRx.id = 10;
        mlr_auto_send(instance, host.mFields.m8, 10, false);
        unsigned received = 0;
        for (unsigned elapsed = 100; elapsed <= 20000; elapsed += 100) {
            advance(100);
            stable();
            if (!received && sleepyRx.received == 6) received = elapsed;
        }
        VerifyOrQuit(received && sleepyRx.received == 6 && routerRx.received == 1);
        printf("restored delivery by %u ms\n", received);
        // A stale queue entry must not acquire the replacement permission.
        // The receiver checks the payload ID as well as the delivery count.
        sleepyRx.id = 12;
        mlr_regrant_queued(instance, host.mFields.m8, sleepyRx.id);
        for (unsigned i = 0; i < 200; ++i) {
            advance(100);
            stable();
            VerifyOrQuit(mlr_joined() && routerRx.received == 1);
        }
        VerifyOrQuit(sleepyRx.received == 7);
        puts("PASS  regrant after restoration drops the old queued packet and delivers the fresh packet once");
        puts("PASS  restored router stays secondary and sleepy delivery uses the survivor");
        SuccessOrQuit(otUdpClose(&peer.GetInstance(), &routerRx.socket));
        SuccessOrQuit(otUdpClose(&sleepy.GetInstance(), &sleepyRx.socket));
        puts("PASS  sleepy proxy recovers after abrupt primary power cut");
        return 0;
    }
    // Measure from the original reservation, including 2 s spent on
    // standby. The packet is only 100 ms old at drain, below the 500 ms cap.
    advance(expires - ready - 20000 - 100);
    unsigned dropped = mlr_queue_before_deadline(host.mFields.m8);
    advance(100);
    VerifyOrQuit(mlr_expired(dropped) && Remaining(instance) && local.IsPrimary());
    advance(10000);
    VerifyOrQuit(sleepyRx.received == 5 && !mlr_active());
    puts("PASS  standby expires with a queued packet while the primary and listener stay live");
    mlr_auto_arm(host.mFields.m8);
    mlr_auto_send(instance, host.mFields.m8, 10, true);
    advance(30000);
    VerifyOrQuit(!mlr_active() && !local.IsPrimary() && sleepyRx.received == 5);
    mlr_restart(instance);
    advance(30000);
    VerifyOrQuit(local.IsPrimary() && Remaining(instance) && !mlr_active());
    mlr_auto_arm(host.mFields.m8);
    sleepyRx.id = 11;
    mlr_auto_send(instance, host.mFields.m8, 11, false);
    advance(20000);
    VerifyOrQuit(sleepyRx.received == 6 && routerRx.received == 1);
    puts("PASS  automatic group drops queued traffic on OMR replacement and recovers after fresh registration");
    SuccessOrQuit(otUdpClose(&peer.GetInstance(), &routerRx.socket));
    SuccessOrQuit(otUdpClose(&sleepy.GetInstance(), &sleepyRx.socket));
    // Repeat the physical trial pattern after the OMR recovery. Join the
    // parent as well as its sleepy child. Keep the former primary unjoined.
    SuccessOrQuit(otIp6SubscribeMulticastAddress(&peer.GetInstance(), &group));
    advance(10000);
    Receiver control;
    for (auto pair : {std::make_pair(&peer, &routerRx), std::make_pair(&sleepy, &sleepyRx),
                      std::make_pair(&alternate, &control)}) {
        otSockAddr addr{};
        addr.mAddress = group;
        addr.mPort = 49170;
        auto *ot = &pair.first->GetInstance();
        pair.second->length = 23;
        pair.second->received = 0;
        SuccessOrQuit(otUdpOpen(ot, &pair.second->socket, Receive, pair.second));
        SuccessOrQuit(otUdpBind(ot, &pair.second->socket, &addr, OT_NETIF_THREAD_INTERNAL));
    }
    polls = sleepy.Get<Mac::Mac>().GetCounters().mTxDataPoll;
    for (unsigned i = 0; i < 6; ++i) {
        mlr_trial(instance, host.mFields.m8, i);
        advance(2000);
    }
    advance(20000);
    VerifyOrQuit(sleepy.Get<Mac::Mac>().GetCounters().mTxDataPoll > polls);
    VerifyOrQuit(routerRx.received == 2 && sleepyRx.received == 2 && !control.received);
    SuccessOrQuit(otUdpClose(&alternate.GetInstance(), &control.socket));
    SuccessOrQuit(otUdpClose(&peer.GetInstance(), &routerRx.socket));
    SuccessOrQuit(otUdpClose(&sleepy.GetInstance(), &sleepyRx.socket));
    puts("PASS  six wired probes reach awake and sleepy subscribers twice each and skip the control");
}
