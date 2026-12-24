#pragma once
#include <openthread/platform/infra_if.h>

#include "cable_service.hpp"
#include "../main/forward.h"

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
    bool traceTx = false, txDone = false;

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
        VerifyOrQuit(accepted == (via->installed && via->Matches()));
        if (!accepted) return;
        auto *ot = &via->router.GetInstance();
        auto *message = otIp6NewMessage(ot, nullptr);
        VerifyOrQuit(message);
        otMessageSetOrigin(message, OT_MESSAGE_ORIGIN_HOST_UNTRUSTED);
        otMessageSetLoopbackToHostAllowed(message, false);
        SuccessOrQuit(otMessageAppend(message, out, 56));
        if (traceTx) {
            txDone = false;
            otMessageRegisterTxCallback(message, [](const otMessage *, otError error, void *context) {
                auto &t = *static_cast<CableEcho *>(context);
                VerifyOrQuit(!t.txDone);
                t.txDone = true;
                printf("resolver id=%u tx=%s delay_ms=%u\n", t.id, otThreadErrorToString(error), Now() - t.sent);
            }, this);
        }
        SuccessOrQuit(otIp6Send(ot, message));
    }

    CableService service;

    static void Reply(otMessage *message, void *ctx)
    {
        auto &path = *static_cast<Path *>(ctx);
        auto &t = path.trial;
        uint8_t in[56], out[1280];
        if (otMessageGetLength(message) == 49 && otMessageRead(message, 0, in, 49) == 49 && in[6] == 17) {
            VerifyOrQuit(&path.api == t.service.api);
            t.service.Forward(path.router, message, in);
        }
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

    void CheckUnresolved()
    {
        VerifyOrQuit(attempted && accepted && !returned && !emitted && !received);
        via = nullptr;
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
    bool watchOld = false;
    unsigned oldAdvertisement = 0;
};

static void CablePacket(const InfraIfPacketInfo &info, std::vector<uint8_t> &bytes, PacketAction &action, void *context)
{
    auto &t = *static_cast<CableTrace *>(context);
    if (t.echo.service.controlSent && info.mSrcNodeId == t.echo.lan->GetId() && bytes.size() == 49 && bytes[6] == 17) {
        action.mDrop = true; // inject only through the selected gateway
        auto &path = t.echo.service.api == &t.echo.a.api ? t.echo.a : t.echo.b;
        VerifyOrQuit(&path.api == t.echo.service.api && (!t.down || &path != &t.echo.a));
        t.echo.service.ControlIngress(path.router, bytes.data());
        return;
    }
    if (t.echo.lan && info.mSrcNodeId == t.echo.lan->GetId() && bytes.size() == 56 &&
        bytes[6] == 58 && bytes[40] == 128) {
        // Nexus would fan a Thread destination out to every interface.
        // Give one copy to the selected lwIP input only.
        action.mDrop = true;
        VerifyOrQuit(!t.down || t.echo.via != &t.echo.a);
        t.echo.Ingress(bytes);
        return;
    }
    if (!t.start && !t.watchOld) return;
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
        if (t.watchOld) {
            if (owner && prefix == original && ttl > 300 && !t.oldAdvertisement)
                t.oldAdvertisement = CableEcho::Now();
            continue;
        }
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

// This topology has a single sleepy child on the independent leader.
static bool Registered(Node &leader, Node &child, const Ip6::Address &target)
{
    otChildInfo info;
    SuccessOrQuit(otThreadGetChildInfoByIndex(&leader.GetInstance(), 0, &info));
    VerifyOrQuit(info.mRloc16 == otThreadGetRloc16(&child.GetInstance()));
    otChildIp6AddressIterator it = OT_CHILD_IP6_ADDRESS_ITERATOR_INIT;
    otIp6Address address;
    otError error;
    while ((error = otThreadGetChildNextIp6Address(&leader.GetInstance(), 0, &it, &address)) == OT_ERROR_NONE)
        if (AsCoreType(&address) == target) return true;
    VerifyOrQuit(error == OT_ERROR_NOT_FOUND);
    return false;
}

// Independent of the reconnect tests. Sample the router's forwarding policy,
// the parent's child table and the survivor's address resolver separately.
struct Takeover {
    const char *gate;
    unsigned installed = 0, registered = 0, advertised = 0, firstSend = 0;
    unsigned query = 0, retry = 0, eligible = 0, cached = 0, learned = 0;

    Probes upstream{};

    bool Upstream() const { return gate && !strcmp(gate, "upstream"); }

    bool Late() const { return gate && !strcmp(gate, "late"); }
    bool Cold() const { return gate && !strcmp(gate, "cold"); }
    bool StopEarly() const { return gate && !strcmp(gate, "limited"); }
    bool Controller() const { return StopEarly() || (gate && (!strcmp(gate, "train") || !strcmp(gate, "single"))); }
    bool Report() const { return gate && (!strcmp(gate, "report") || !strcmp(gate, "denied") || Late()); }

    bool Ready(unsigned elapsed) const
    {
        if (!strcmp(gate, "child")) return true;
        if (!advertised) return false;
        if (Cold()) return installed;
        if (!strcmp(gate, "settled")) return elapsed >= advertised + 500;
        if (!strcmp(gate, "registered")) return installed && registered;
        return true;
    }

    void ObserveCache(Node &b, Node &child, const Ip6::Address &target, unsigned elapsed)
    {
        otCacheEntryIterator it{};
        otCacheEntryInfo entry;
        otError error;
        while ((error = otThreadGetNextCacheEntry(&b.GetInstance(), &entry, &it)) == OT_ERROR_NONE) {
            if (AsCoreType(&entry.mTarget) != target) continue;
            if (entry.mState == OT_CACHE_ENTRY_STATE_QUERY && !query) query = elapsed;
            if (entry.mState == OT_CACHE_ENTRY_STATE_RETRY_QUERY) {
                if (!retry) {
                    VerifyOrQuit(!entry.mRampDown && registered && query && !cached);
                    retry = elapsed;
                } else if (entry.mRampDown && !eligible) eligible = elapsed;
            }
            if (entry.mState == OT_CACHE_ENTRY_STATE_CACHED && !cached) {
                if ((Controller() || Cold()) && retry) {
                    VerifyOrQuit(eligible && entry.mValidLastTrans &&
                                 otIp6IsAddressEqual(&entry.mMeshLocalEid, otThreadGetMeshLocalEid(&child.GetInstance())));
                }
                cached = elapsed;
            }
            if ((entry.mState == OT_CACHE_ENTRY_STATE_CACHED || entry.mState == OT_CACHE_ENTRY_STATE_SNOOPED)
                && !learned) learned = elapsed;
        }
        VerifyOrQuit(error == OT_ERROR_NOT_FOUND);
    }

    void Tick(CableTrace &trace, Node &leader, Node &child, unsigned elapsed,
              bool preferred, const Ip6::Address &next)
    {
        auto &echo = trace.echo;
        const bool active = echo.b.installed && echo.b.omr == replacement;
        if (active && !installed) installed = elapsed;
        if (installed) VerifyOrQuit(active);
        if (preferred && !registered && Registered(leader, child, next)) registered = elapsed;
        if (preferred && trace.takeover && !advertised) advertised = elapsed;
        if (firstSend) {
            VerifyOrQuit(preferred && next == echo.dst);
            ObserveCache(echo.b.router, child, next, elapsed);
            if (Cold()) {
                echo.service.ColdTick(child);
                return;
            }
            if (Controller() && retry) {
                auto &service = echo.service;
                if (elapsed == retry) {
                    VerifyOrQuit(echo.b.Matches());
                    service.Start(child, echo.lan, echo.host, next, true);
                } else if (elapsed == eligible && !StopEarly()) {
                    service.Probe(true);
                } else if (!eligible && strcmp(gate, "single") && (elapsed - retry) % 1000 == 0) {
                    service.Probe(false);
                }
                return; // No ICMP retry or report to resolve the child.
            }
            // Keep the first probe independent. If the query timed out,
            // retry at +1 s with or without a child-originated message.
            if (Report() && retry) {
                auto &service = echo.service;
                if (elapsed == retry) {
                    VerifyOrQuit(echo.b.Matches());
                    service.Start(child, echo.lan, echo.host, next, !strcmp(gate, "report"));
                    service.SendReport(child);
                }
                if (Late() && elapsed == retry + 1000) {
                    VerifyOrQuit(service.atRouter == 1 && !service.emittedUdp);
                    service.Grant();
                }
                if (Late() && elapsed == retry + 10000) {
                    VerifyOrQuit(echo.id == 3 && echo.received);
                    service.SendReport(child);
                }
                if (echo.received && !service.controlSent && (!Late() || service.atHost)) service.SendControl();
            }
            if (retry == elapsed && Upstream()) {
                Ip6::Address gateway;
                VerifyOrQuit(Address(echo.b.router, replacement, &gateway) == Preferred);
                upstream.source = next;
                upstream.Send(child, 1, &gateway);
            }
            if ((echo.id == 2 && retry && elapsed == retry + 1000) || (echo.id == 3 && eligible)) {
                echo.CheckUnresolved();
                echo.Send(echo.b, next);
            }
        } else if (preferred && Ready(elapsed)) {
            firstSend = elapsed;
            if (Cold()) {
                echo.dst = next;
                VerifyOrQuit(echo.b.Matches());
                echo.service.cold = true;
                echo.service.Start(child, echo.lan, echo.host, next, true);
                echo.service.ColdTick(child);
            } else echo.Send(echo.b, next);
        }
    }

    void Finish(CableTrace &trace, unsigned newLive)
    {
        auto &echo = trace.echo;
        VerifyOrQuit(trace.blocked && advertised && installed && registered && firstSend && newLive);
        printf("query_timeout=%u retry_delay=%u maximum=%u\n",
               unsigned(OPENTHREAD_CONFIG_TMF_ADDRESS_QUERY_TIMEOUT),
               unsigned(OPENTHREAD_CONFIG_TMF_ADDRESS_QUERY_INITIAL_RETRY_DELAY),
               unsigned(OPENTHREAD_CONFIG_TMF_ADDRESS_QUERY_MAX_RETRY_DELAY));
        unsigned response = echo.received ? echo.received - trace.start : 0;
        if (Cold()) response = firstSend + echo.service.received;
        printf("takeover gate=%s rio=%u child=%u installed=%u sent=%u reply=%u\n",
               gate, trace.takeover, newLive, installed, firstSend, retry ? 0 : response);
        printf("parent=%u query=%u retry=%u cached=%u\n", registered, query, retry, cached);
        if (Cold()) {
            VerifyOrQuit(echo.id == 1 && !echo.via && cached && learned == cached);
            if (retry) {
                VerifyOrQuit(eligible && cached > eligible);
                printf("eligible=%u recovered=%u\n", eligible, response);
            }
            return;
        }
        VerifyOrQuit(echo.accepted == (firstSend >= installed));
        if (retry) {
            if (Controller()) {
                VerifyOrQuit(echo.id == 2 && eligible && !echo.received);
                echo.CheckUnresolved();
                VerifyOrQuit(StopEarly() ? (!cached && !learned) : (cached > eligible && learned == cached));
                printf("eligible=%u recovered=%u\n", eligible, StopEarly() ? 0 : retry + echo.service.acted);
                return;
            }
            if (Upstream() || Report()) {
                printf("learned=%u id=%u\n", learned, echo.id);
                VerifyOrQuit((Report() || upstream.received[1]) && learned > retry && learned <= retry + 1000 &&
                             echo.id == 3 && !eligible && echo.received);
            } else VerifyOrQuit(echo.id == 4 && eligible && cached >= eligible && echo.received);
            printf("eligible=%u recovered=%u\n", eligible, echo.received - trace.start);
        } else VerifyOrQuit(echo.id == 2);
        echo.Check(echo.accepted ? &echo.b : nullptr);
    }
};

static void Cable(Core &sim, Node &leader, Node &a, Node &b, Node &child,
                  Probes &probes, bool custom, Node *lan, int offsetMs, unsigned pollMs, unsigned phaseMs,
                  const char *takeover)
{
    const auto aid = otThreadGetRloc16(&a.GetInstance()), bid = otThreadGetRloc16(&b.GetInstance());
    CableEcho echo(lan, a, b);
    auto armReturn = [&](const Ip6::Address &target) {
        lab_return_trace observation{};
        observation.start = true;
        memcpy(observation.host, echo.host.mFields.m8, 16);
        memcpy(observation.peer, target.mFields.m8, 16);
        echo.b.api.set_time(CableEcho::Now());
        echo.b.api.return_control(&observation);
        VerifyOrQuit(observation.ok);
        printf("return_window router=B id=%u\n", echo.id + 1);
        puts("return_trace=armed");
    };
    auto endReturn = [&](unsigned id, unsigned durationUs, bool conflict) {
        lab_return_trace observation{};
        echo.b.api.set_time(CableEcho::Now());
        echo.b.api.return_control(&observation);
        VerifyOrQuit(echo.id == id && observation.ok && observation.elapsed_us == durationUs &&
                     observation.conflict == conflict);
        // A changed prefix invalidates the entire window, even when the
        // in-flight reply reached the LAN before the worker switched.
        if (!conflict)
            VerifyOrQuit(echo.returned == &echo.b && echo.received && observation.identifier == id &&
                         observation.payload == 8 && observation.seen == 1 && observation.admitted == 1 &&
                         observation.accepted == 1 && !observation.failed);
        printf("return_trace=end id=%u payload=%u seen=%016llx admitted=%016llx accepted=%016llx "
               "failed=%016llx elapsed_us=%u conflict=%u\n",
               observation.identifier, observation.payload, static_cast<unsigned long long>(observation.seen),
               static_cast<unsigned long long>(observation.admitted), static_cast<unsigned long long>(observation.accepted),
               static_cast<unsigned long long>(observation.failed), observation.elapsed_us, unsigned(observation.conflict));
    };
    Takeover early{takeover};
    if (lan) echo.Start(probes.oldAddr);
    CableTrace trace{a.GetId(), b.GetId(), sim.GetNow().GetValue(), custom, echo};
    sim.SetInfraIfImpairmentHook(CablePacket, &trace);
    if (lan) {
        trace.start = 0;
        trace.down = false;
        echo.Send(echo.a, probes.oldAddr);
        sim.AdvanceTime(8000);
        echo.Check(&echo.a);
        if (early.Report() || early.Controller() || early.Cold()) {
            echo.b.api.arm(CableEcho::Now());
            VerifyOrQuit(echo.b.api.matter_enabled(CableEcho::Now()));
        }
        trace.start = sim.GetNow().GetValue();
        trace.down = true;
        echo.a.Sync(false);
    }
    SuccessOrQuit(otPlatInfraIfStateChanged(&a.GetInstance(), 1, false));
    unsigned oldLow = 0, newLive = 0, expired = 0, reverse = 0, restored = 0;
    unsigned winnerOnB = 0, favoredOnB = 0;
    Ip6::Icmp::Handler upstreamReply(Reply, &early.upstream);
    if (early.Upstream()) SuccessOrQuit(child.Get<Ip6::Icmp>().RegisterHandler(upstreamReply));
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
        if (takeover) {
            early.Tick(trace, leader, child, elapsed, fresh == Preferred, next);
            if (early.firstSend) probes.newAddr = echo.dst;
            if (elapsed < 40000) continue;
            VerifyOrQuit(old == Deprecated && fresh == Preferred);
            if (early.Report() && early.retry) echo.service.Finish(child, early.Late());
            if (early.Controller() && early.retry) echo.service.FinishProbes(child, !early.StopEarly());
            if (early.Cold()) echo.service.FinishCold(child);
            early.Finish(trace, newLive);
            if (early.Upstream()) SuccessOrQuit(child.Get<Ip6::Icmp>().UnregisterHandler(upstreamReply));
            sim.SetInfraIfImpairmentHook(nullptr);
            otIp6SetReceiveCallback(&a.GetInstance(), nullptr, nullptr);
            otIp6SetReceiveCallback(&b.GetInstance(), nullptr, nullptr);
            lan->mInfraIf.SetEchoReplyHandler(nullptr, nullptr);
            puts("PASS  wired takeover");
            return;
        }
        if (lan && elapsed % 500 == 0) {
            const auto &current = custom ? probes.oldAddr : probes.newAddr;
            const auto &loser = custom ? probes.newAddr : probes.oldAddr;
            if (elapsed == 32000) echo.Send(echo.b, probes.newAddr);
            if (elapsed == 39000) echo.Check(&echo.b);
            if (elapsed == 45000) echo.Send(echo.b, probes.oldAddr);
            if (elapsed == 52000) {
                echo.Check(nullptr);
                VerifyOrQuit(trace.down && probeAt > elapsed);
                armReturn(probes.newAddr);
            }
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
                endReturn(4, 16000000, custom);
                if (!offsetMs && pollMs == 5000) VerifyOrQuit(!stale && crossed == custom);
                printf("crossing ms winner_on_b=%u reply_at=%u\n", winnerOnB, reply);
                printf("offset_ms=%d outcome=%s\n", offsetMs,
                       stale ? "ingress-drop" : crossed ? "reply-drop" : "delivered");
            }
            if (elapsed == 71000) {
                VerifyOrQuit(trace.returned && restored);
                armReturn(current);
                echo.Send(echo.a, current);
            }
            if (elapsed == 79000) {
                echo.Check(&echo.b);
                endReturn(5, 8000000, false);
            }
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
