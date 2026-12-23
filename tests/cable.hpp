#pragma once
#include <openthread/platform/infra_if.h>

// Only A and B use Ethernet. During the cut B's advertisements remain
// observable on the wire but must not be delivered to the disconnected A.
struct CableTrace {
    uint32_t a, b;
    unsigned start;
    bool custom;
    bool down = true;
    unsigned blocked = 0, takeover = 0, low = 0, zero = 0, returned = 0;
    unsigned reverse = 0, resumed = 0;
};

static void CablePacket(const InfraIfPacketInfo &info, std::vector<uint8_t> &bytes, PacketAction &action, void *context)
{
    auto &t = *static_cast<CableTrace *>(context);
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

static void Cable(Core &sim, Node &leader, Node &a, Node &b, Node &child, Probes &probes, bool custom)
{
    const auto aid = otThreadGetRloc16(&a.GetInstance()), bid = otThreadGetRloc16(&b.GetInstance());
    CableTrace trace{a.GetId(), b.GetId(), sim.GetNow().GetValue(), custom};
    sim.SetInfraIfImpairmentHook(CablePacket, &trace);
    SuccessOrQuit(otPlatInfraIfStateChanged(&a.GetInstance(), 1, false));
    unsigned oldLow = 0, newLive = 0, expired = 0, reverse = 0, restored = 0;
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
        if (elapsed == 30000) {
            VerifyOrQuit(old == Deprecated && Address(child, replacement, &probes.newAddr) == Preferred);
            VerifyOrQuit(Favored(b, replacement));
            probes.Send(leader, 1);
        } else if (elapsed == 40000) {
            VerifyOrQuit(probes.delay[1]);
            probes.Send(leader, 2);
        } else if (elapsed == 60000) {
            VerifyOrQuit(probes.delay[2] && old == Deprecated && fresh == Preferred);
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
    }
    VerifyOrQuit(trace.blocked && trace.takeover && trace.takeover < 30000 && trace.low && trace.low < 30000);
    VerifyOrQuit(trace.returned && trace.returned <= 90000 && restored && restored <= 90000);
    VerifyOrQuit(!custom || (trace.reverse && trace.resumed && reverse && reverse <= 90000));
    VerifyOrQuit(oldLow && newLive && probes.delay[4] && trace.zero);
    const unsigned lifetime = expired - (custom ? reverse : oldLow);
    VerifyOrQuit(lifetime >= 299900 && lifetime <= 300100);
    sim.SetInfraIfImpairmentHook(nullptr);
    printf("cable ms takeover=%u deprecated=%u preferred=%u restored=%u returned=%u expired=%u zero=%u\n",
           trace.takeover, oldLow, newLive, restored, trace.returned, expired, trace.zero);
    printf("PASS  cable\n");
}
