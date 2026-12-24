#pragma once
#include <openthread/platform/infra_if.h>

#include "discovered_api.h"

// A LAN-only node generates and validates real ICMP datagrams. The chosen
// Ethernet next hop is a test input. Sample actual manager prefixes without
// pretending to run the board worker, address DAD or host route selection.
struct CableEcho {
    struct Path {
        CableEcho &trial;
        Node &router;
        const DiscoveredApi &api;
        Ip6::Prefix link{}, omr{};
        bool installed = false;

        bool Matches() const
        {
            VerifyOrQuit(installed && trial.host.MatchesPrefix(link));
            return trial.dst.MatchesPrefix(omr);
        }

        void Sync(bool up)
        {
            otRoutePreference preference;
            auto *ot = &router.GetInstance();
            installed = up && otBorderRoutingGetFavoredOnLinkPrefix(ot, &link) == OT_ERROR_NONE &&
                        otBorderRoutingGetFavoredOmrPrefix(ot, &omr, &preference) == OT_ERROR_NONE &&
                        link.mLength == 64 && omr.mLength == 64;
            if (installed) api.routes(link.mPrefix.mFields.m8, omr.mPrefix.mFields.m8);
            else api.routes(nullptr, nullptr);
        }
    };
    Node *lan;
    Path a, b;
    Path *via = nullptr, *returned = nullptr;
    Ip6::Address host, dst;
    unsigned id = 0, sent = 0, replyAt = 0, received = 0;
    bool attempted = false, accepted = false, emitted = false;

    CableEcho(Node *client, Node &first, Node &second) :
        lan(client), a{*this, first, discovered_a}, b{*this, second, discovered_b} {}

    static unsigned Now() { return Core::Get().GetNow().GetValue(); }

    void Start(const Ip6::Address &peer)
    {
        Ip6::Prefix link;
        SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(&b.router.GetInstance(), &link));
        const auto *source = lan->mInfraIf.FindAddress(link);
        VerifyOrQuit(source);
        host = *source;
        lan->mInfraIf.SetEchoReplyHandler([](void *ctx, const Ip6::Address &src, uint16_t ident, uint16_t seq) {
            auto &t = *static_cast<CableEcho *>(ctx);
            VerifyOrQuit(t.emitted && !t.received && t.dst == src && ident == t.id && !seq);
            t.received = Now();
        }, this);
        for (auto *path : {&a, &b}) {
            path->api.init(host.mFields.m8, peer.mFields.m8, Now());
            path->api.off();
            path->Sync(true);
            otIp6SetReceiveCallback(&path->router.GetInstance(), Reply, path);
        }
    }

    void Send(Path &path, const Ip6::Address &target)
    {
        VerifyOrQuit(!via && lan->mInfraIf.HasAddress(host));
        via = &path;
        dst = target;
        received = replyAt = 0;
        returned = nullptr;
        attempted = accepted = emitted = false;
        sent = Now();
        lan->mInfraIf.SendEchoRequest(host, dst, ++id, 8, 64);
    }

    void Ingress(const std::vector<uint8_t> &bytes)
    {
        const auto *in = bytes.data();
        VerifyOrQuit(via && !attempted && bytes.size() == 56 && in[6] == 58 && in[7] == 64 &&
                     in[40] == 128 && !memcmp(in + 8, &host, 16) && !memcmp(in + 24, &dst, 16));
        attempted = true;
        uint8_t out[1280];
        accepted = via->api.forward(true, in, bytes.size(), Now(), out) == 56;
        VerifyOrQuit(accepted == via->Matches());
        if (!accepted) return;
        auto *ot = &via->router.GetInstance();
        auto *message = otIp6NewMessage(ot, nullptr);
        VerifyOrQuit(message);
        otMessageSetOrigin(message, OT_MESSAGE_ORIGIN_HOST_UNTRUSTED);
        otMessageSetLoopbackToHostAllowed(message, false);
        SuccessOrQuit(otMessageAppend(message, out, 56));
        SuccessOrQuit(otIp6Send(ot, message));
    }

    static void Reply(otMessage *message, void *ctx)
    {
        auto &path = *static_cast<Path *>(ctx);
        auto &t = path.trial;
        uint8_t in[56], out[1280];
        if (otMessageGetLength(message) == sizeof(in) && otMessageRead(message, 0, in, sizeof(in)) == sizeof(in) &&
            in[6] == 58 && in[40] == 129 && !memcmp(in + 24, &t.host, 16)) {
            VerifyOrQuit(t.via && t.accepted && !t.returned && !memcmp(in + 8, &t.dst, 16) &&
                         in[44] == 0 && in[45] == t.id && !in[46] && !in[47] &&
                         otMessageGetOrigin(message) == OT_MESSAGE_ORIGIN_THREAD_NETIF);
            t.returned = &path;
            t.replyAt = Now();
            t.emitted = path.api.forward(false, in, sizeof(in), Now(), out) == sizeof(in);
            VerifyOrQuit(t.emitted == path.Matches());
            if (t.emitted) SuccessOrQuit(path.router.mInfraIf.SendRawIp6(out, sizeof(in)));
        }
        otMessageFree(message);
    }

    void Check(Path *expectedReturn, bool deniedReply = false)
    {
        printf("wired id=%u via=%c attempted=%d accepted=%d return=%c emitted=%d delay=%u\n", id,
               via == &a ? 'A' : 'B', attempted, accepted, returned == &a ? 'A' : returned ? 'B' : '-',
               emitted, received ? received - sent : 0);
        VerifyOrQuit(attempted && accepted == (expectedReturn != nullptr) && returned == expectedReturn);
        VerifyOrQuit(emitted == (accepted && !deniedReply) && !!received == emitted);
        via = nullptr;
    }
};

// During the cut B's advertisements remain observable on the wire but
// must not be delivered to the disconnected A.
struct CableTrace {
    uint32_t a, b;
    unsigned start;
    bool custom;
    CableEcho &echo;
    bool down = true;
    unsigned blocked = 0, takeover = 0, low = 0, zero = 0, returned = 0;
    unsigned reverse = 0, resumed = 0;
};

static void CablePacket(const InfraIfPacketInfo &info, std::vector<uint8_t> &bytes, PacketAction &action, void *context)
{
    auto &t = *static_cast<CableTrace *>(context);
    if (t.echo.lan && info.mSrcNodeId == t.echo.lan->GetId() && bytes.size() == 56 &&
        bytes[6] == 58 && bytes[40] == 128) {
        // Nexus would fan a Thread destination out to every interface.
        // Give one copy to the selected lwIP input only.
        action.mDrop = true;
        VerifyOrQuit(!t.down || t.echo.via != &t.echo.a);
        t.echo.Ingress(bytes);
        return;
    }
    if (!t.start) return;
    const bool owner = info.mSrcNodeId == t.a;
    if (t.down && (owner || info.mDstNodeId == t.a || info.mDstNodeId == kBroadcastNodeId))
        action.mDrop = true;
    if ((!owner && info.mSrcNodeId != t.b) || bytes.size() < 56 || bytes[6] != Ip6::kProtoIcmp6 ||
        bytes[40] != Ip6::Icmp6Header::kTypeRouterAdvert) return;
    Ip6::Nd::Icmp6Packet packet;
    packet.Init(bytes.data() + 40, bytes.size() - 40);
    Ip6::Nd::RouterAdvert::RxMessage ra(packet);
    VerifyOrQuit(ra.IsValid());
    unsigned elapsed = Core::Get().GetNow().GetValue() - t.start;
    for (const auto &option : ra) {
        if (option.GetType() != Ip6::Nd::Option::kTypeRouteInfo) continue;
        const auto &rio = static_cast<const Ip6::Nd::RouteInfoOption &>(option);
        VerifyOrQuit(rio.IsValid());
        Ip6::Prefix prefix;
        rio.GetPrefix(prefix);
        const unsigned ttl = rio.GetRouteLifetime();
        if (prefix != original && prefix != replacement) continue;
        if (owner && t.down) {
            VerifyOrQuit(action.mDrop && !ttl);
            if (prefix == original) ++t.blocked;
            continue;
        }
        const bool old = prefix == original;
        if (owner) {
            VerifyOrQuit(old == t.custom && ttl > 300);
            if (!t.returned) t.returned = elapsed;
        } else if (ttl > 300) {
            if (old) {
                if (!t.low) continue; // A periodic RA may precede Network Data convergence.
                VerifyOrQuit(t.custom && !t.down);
                if (!t.resumed) t.resumed = elapsed;
            } else {
                VerifyOrQuit(!t.reverse);
                if (!t.takeover) t.takeover = elapsed;
            }
        } else {
            VerifyOrQuit(rio.GetPreference() == NetworkData::kRoutePreferenceLow);
            if (old) VerifyOrQuit(!t.resumed);
            else VerifyOrQuit(t.custom && !t.down && t.takeover);
            unsigned &since = old ? t.low : t.reverse;
            if (!since) {
                VerifyOrQuit(ttl == 300);
                since = elapsed;
            }
            if (ttl) {
                const unsigned deadline = elapsed - since + ttl * 1000;
                VerifyOrQuit(!t.zero && deadline > 299000 && deadline <= 300000);
            } else {
                // A fractional second can round to zero. The final RA must
                // also respect the three-second minimum transmission gap.
                VerifyOrQuit(old != t.custom && elapsed - since > 299000 && elapsed - since < 303000);
                if (!t.zero) t.zero = elapsed;
            }
        }
    }
}

static void Cable(Core &sim, Node &leader, Node &a, Node &b, Node &child,
                  Probes &probes, bool custom, Node *lan, int offsetMs, unsigned pollMs, unsigned phaseMs)
{
    const auto aid = otThreadGetRloc16(&a.GetInstance()), bid = otThreadGetRloc16(&b.GetInstance());
    CableEcho echo(lan, a, b);
    if (lan) echo.Start(probes.oldAddr);
    CableTrace trace{a.GetId(), b.GetId(), sim.GetNow().GetValue(), custom, echo};
    sim.SetInfraIfImpairmentHook(CablePacket, &trace);
    if (lan) {
        trace.start = 0;
        trace.down = false;
        echo.Send(echo.a, probes.oldAddr);
        sim.AdvanceTime(8000);
        echo.Check(&echo.a);
        trace.start = sim.GetNow().GetValue();
        trace.down = true;
        echo.a.Sync(false);
    }
    SuccessOrQuit(otPlatInfraIfStateChanged(&a.GetInstance(), 1, false));
    unsigned oldLow = 0, newLive = 0, expired = 0, reverse = 0, restored = 0;
    unsigned winnerOnB = 0, favoredOnB = 0;
    bool repliedBeforeSwitch = false;
    const unsigned probeAt = 60000 + offsetMs;
    for (unsigned elapsed = 100; elapsed <= 450000; elapsed += 100) {
        sim.AdvanceTime(100);
        VerifyOrQuit(a.IsPowered() && a.Get<Mle::Mle>().IsRouter() && otThreadGetRloc16(&a.GetInstance()) == aid);
        VerifyOrQuit(b.Get<Mle::Mle>().IsRouter() && otThreadGetRloc16(&b.GetInstance()) == bid);
        VerifyOrQuit(leader.Get<Mle::Mle>().IsLeader() && child.Get<Mle::Mle>().IsChild());
        VerifyOrQuit(otBorderRoutingGetState(&a.GetInstance()) ==
                     (trace.down ? OT_BORDER_ROUTING_STATE_STOPPED : OT_BORDER_ROUTING_STATE_RUNNING));
        if (elapsed % 10000 == 0) {
            for (Node *peer : {&leader, &b}) {
                otRouterInfo info{};
                SuccessOrQuit(otThreadGetRouterInfo(&peer->GetInstance(), aid, &info));
                VerifyOrQuit(info.mLinkEstablished && info.mLinkQualityOut);
            }
        }
        Ip6::Address prev, next;
        const auto old = Address(child, original, &prev), fresh = Address(child, replacement, &next);
        if (custom) VerifyOrQuit(old != Absent);
        if (old != Absent) VerifyOrQuit(prev == (custom && elapsed > 400000 ? probes.newAddr : probes.oldAddr));
        if (elapsed > 30000 && fresh != Absent)
            VerifyOrQuit(next == (custom && elapsed > 400000 ? probes.oldAddr : probes.newAddr));
        if (!oldLow && old == Deprecated) oldLow = elapsed;
        if (!newLive && fresh == Preferred) newLive = elapsed;
        if (custom && !reverse && fresh == Deprecated) reverse = elapsed;
        if (newLive && !expired && (custom ? fresh : old) == Absent) expired = elapsed;
        const auto &winner = custom ? original : replacement;
        if (!trace.down && !restored && (custom ? old : fresh) == Preferred &&
            Favored(a, winner) && Favored(b, winner)) restored = elapsed;
        if (elapsed >= 30000 && (trace.down || !custom || elapsed >= 90000)) {
            const bool reclaim = custom && !trace.down;
            VerifyOrQuit(Published(leader, original, aid) == reclaim);
            VerifyOrQuit(Published(leader, replacement, bid) != reclaim);
            VerifyOrQuit((reclaim ? old : fresh) == Preferred);
            VerifyOrQuit((reclaim ? fresh : old) == (expired ? Absent : Deprecated));
        }
        // Sample B's manager every 100 ms independently of the simulated
        // worker. Only Sync changes the forwarding policy used by the echo.
        if (lan && elapsed >= 60000 && elapsed <= 68000) {
            if (Favored(b, winner)) {
                if (!favoredOnB) favoredOnB = elapsed;
            } else {
                VerifyOrQuit(!favoredOnB);
            }
        }
        if (lan && elapsed % 500 == 0) echo.a.Sync(!trace.down);
        if (lan && elapsed % 500 == phaseMs) {
            echo.b.Sync(true);
            if (elapsed >= 60000 && !winnerOnB && echo.b.installed && echo.b.omr == winner) {
                winnerOnB = elapsed;
                // A reply callback and the route change can share a millisecond.
                // Record actual event order independently of forwarding success.
                repliedBeforeSwitch = echo.id == 4 && echo.returned;
            }
        }
        if (lan && elapsed % 500 == 0) {
            const auto &current = custom ? probes.oldAddr : probes.newAddr;
            const auto &loser = custom ? probes.newAddr : probes.oldAddr;
            if (elapsed == 32000) echo.Send(echo.b, probes.newAddr);
            if (elapsed == 39000) echo.Check(&echo.b);
            if (elapsed == 45000) echo.Send(echo.b, probes.oldAddr);
            if (elapsed == 52000) echo.Check(nullptr);
            if (elapsed == 68000) {
                VerifyOrQuit(winnerOnB && echo.b.omr == winner && !trace.returned);
                VerifyOrQuit(favoredOnB && winnerOnB >= favoredOnB && winnerOnB - favoredOnB < 500);
                printf("phase_ms=%u favored_on_b=%u\n", phaseMs, favoredOnB);
                unsigned reply = echo.returned ? echo.replyAt - trace.start : 0;
                VerifyOrQuit(echo.sent - trace.start == probeAt);
                bool stale = custom && probeAt >= winnerOnB;
                bool crossed = custom && !stale && !repliedBeforeSwitch;
                if (custom && !stale)
                    VerifyOrQuit(repliedBeforeSwitch ? reply <= winnerOnB : reply >= winnerOnB);
                printf("replied_before_switch=%d\n", repliedBeforeSwitch);
                echo.Check(stale ? nullptr : &echo.b, crossed);
                if (!offsetMs && pollMs == 5000) VerifyOrQuit(!stale && crossed == custom);
                printf("crossing ms winner_on_b=%u reply_at=%u\n", winnerOnB, reply);
                printf("offset_ms=%d outcome=%s\n", offsetMs,
                       stale ? "ingress-drop" : crossed ? "reply-drop" : "delivered");
            }
            if (elapsed == 71000) {
                VerifyOrQuit(trace.returned && restored);
                echo.Send(echo.a, current);
            }
            if (elapsed == 79000) echo.Check(&echo.b);
            if (elapsed == 81000) echo.Send(echo.b, current);
            if (elapsed == 89000) echo.Check(&echo.b);
            if (elapsed == 91000) echo.Send(echo.a, loser);
            if (elapsed == 99000) echo.Check(nullptr);
            if (elapsed == 425000) {
                VerifyOrQuit(expired && trace.zero);
                echo.Send(echo.a, probes.newAddr); // addresses swapped at 400 s for custom
            }
            if (elapsed == 435000) echo.Check(&echo.b);
        }
        if (elapsed == 30000) {
            VerifyOrQuit(old == Deprecated && Address(child, replacement, &probes.newAddr) == Preferred);
            VerifyOrQuit(Favored(b, replacement));
            probes.Send(leader, 1);
        } else if (elapsed == 40000) {
            VerifyOrQuit(probes.received[1]);
            probes.Send(leader, 2);
        } else if (elapsed == 60000) {
            VerifyOrQuit(probes.received[2] && old == Deprecated && fresh == Preferred);
            VerifyOrQuit(Published(a, replacement, bid) && !Published(a, original, aid));
            trace.down = false;
            SuccessOrQuit(otPlatInfraIfStateChanged(&a.GetInstance(), 1, true));
        } else if (elapsed == 400000) {
            VerifyOrQuit(expired && Favored(a, winner) && Favored(b, winner));
            if (custom) std::swap(probes.oldAddr, probes.newAddr);
            probes.Send(leader, 3);
        } else if (elapsed == 410000) {
            probes.Send(leader, 4);
        }
        if (lan && elapsed == probeAt) {
            // A fast poll can deprecate NEW before B samples the route change.
            VerifyOrQuit((fresh == Preferred ||
                         (custom && pollMs != 5000 && elapsed > 60000 && fresh == Deprecated)) && next == probes.newAddr);
            printf("probe_new=%s\n", fresh == Preferred ? "preferred" : "deprecated");
            echo.Send(echo.b, probes.newAddr);
        }
    }
    VerifyOrQuit(trace.blocked && trace.takeover && trace.takeover < 30000 && trace.low && trace.low < 30000);
    VerifyOrQuit(trace.returned && trace.returned <= 90000 && restored && restored <= 90000);
    VerifyOrQuit(!custom || (trace.reverse && trace.resumed && reverse && reverse <= 90000));
    VerifyOrQuit(oldLow && newLive && probes.received[4] && trace.zero);
    const unsigned lifetime = expired - (custom ? reverse : oldLow);
    VerifyOrQuit(lifetime >= 299900 && lifetime <= 300100);
    sim.SetInfraIfImpairmentHook(nullptr);
    printf("cable ms takeover=%u deprecated=%u preferred=%u restored=%u returned=%u expired=%u zero=%u\n",
           trace.takeover, oldLow, newLive, restored, trace.returned, expired, trace.zero);
    if (lan) {
        VerifyOrQuit(echo.id == 8 && !echo.via);
        for (Node *node : {&a, &b}) otIp6SetReceiveCallback(&node->GetInstance(), nullptr, nullptr);
        lan->mInfraIf.SetEchoReplyHandler(nullptr, nullptr);
        if (offsetMs || pollMs != 5000) puts("PASS  wired cable offset");
        else puts(custom ? "PASS  wired cable reclaim rejects the in-flight reply from NEW" :
                           "PASS  wired cable automatic return delivers the in-flight reply from NEW");
    }
    printf("PASS  cable\n");
}
