#include "../main/route_repair.h"

// Test-only delay in acting on Network Data. The radio and the passive
// route observer keep running throughout the blackout.
static unsigned blackoutMs = 0, holdWindow = LAB_ELECTION_MS;
static int sendPhase = -1;

// Sample B's favored prefix and the peer's address independently.
// Installation models the selected worker interval from a fixed phase.
struct AddressTimeline
{
    int prior = -1;
    Echo first;
    WeightIngress ingress;
    unsigned available = 0, installedAt = 0, sendOffset = 0;
    bool installed = false, ready = false, observed = false;
    otInstance *a = nullptr, *bOt = nullptr, *peerOt = nullptr;
    char selected[31]{};

    static void Observe(void *ctx, otMessage *message, const otMessageInfo *info, const otIcmp6Header *header)
    {
        auto &test = *static_cast<AddressTimeline *>(ctx);
        Echo::Observe(&test.first, message, info, header);
        if (header->mType != OT_ICMP6_TYPE_ECHO_REQUEST || !otIp6IsAddressEqual(&info->mPeerAddr, &test.first.src))
            return;
        const auto *bytes = reinterpret_cast<const uint8_t *>(header);
        const unsigned id = bytes[4] * 256u + bytes[5];
        VerifyOrQuit(id && id <= 30);
        uint16_t next;
        auto err = AsCoreType(test.peerOt).Get<NetworkData::Leader>().RouteLookup(test.first.dst, test.first.src, next);
        test.selected[id] = err != kErrorNone ? '-' : next == otThreadGetRloc16(test.a) ? 'A' :
                            next == otThreadGetRloc16(test.bOt) ? 'B' : '?';
    }

    void Poll(unsigned ms, unsigned interval, bool waitRoute, Node &b, Gateway &leader, Gateway &live, otInstance *peer, Echo &wire)
    {
        Ip6::Prefix omr;
        otRoutePreference pref;
        SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(live.ot, &omr, &pref));
        bool changed = !(omr == live.omr);
        bool valid = false, preferred = false, fresh = false;
        Ip6::Address candidate;
        for (auto *addr = otIp6GetUnicastAddresses(peer); addr; addr = addr->mNext)
        {
            if (addr->mAddressOrigin != OT_ADDRESS_ORIGIN_SLAAC || !addr->mValid) continue;
            if (otIp6IsAddressEqual(&addr->mAddress, &wire.dst))
            {
                valid = true;
                preferred = addr->mPreferred;
            }
            else if (addr->mPreferred && AsCoreType(&addr->mAddress).MatchesPrefix(omr))
            {
                fresh = true;
                candidate = AsCoreType(&addr->mAddress);
            }
        }
        if (changed && fresh && !available)
        {
            available = ms;
            first.src = wire.src;
            first.dst = candidate;
            // Before B samples its new OMR, check admission only. Do not
            // inject the old frame into Nexus or prime the new lookup.
            weight_wire_target(wire.dst.mFields.m8);
            VerifyOrQuit(weight_wire_ping(501, Now()) == 1);
            weight_wire_target(first.dst.mFields.m8);
            VerifyOrQuit(weight_wire_ping(502, Now()) == 0);
        }
        if (ms % interval == 0 && installed != changed)
        {
            VerifyOrQuit(changed && fresh && available && candidate == first.dst);
            Ip6::Prefix link;
            SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(live.ot, &link));
            VerifyOrQuit(link == live.link);
            weight_wire_routes(omr.mPrefix.mFields.m8);
            installed = true;
            installedAt = Now();
            // Use the same origin for both installation intervals. A probe
            // before the later installation would test a different OMR.
            if (sendPhase >= 0)
            {
                sendOffset = (500 - ms % 500) % 500 + unsigned(sendPhase) * 100;
            }
            weight_wire_target(wire.dst.mFields.m8);
            VerifyOrQuit(weight_wire_ping(503, Now()) == 0);
            weight_wire_target(first.dst.mFields.m8);
            a = leader.ot;
            bOt = live.ot;
            peerOt = peer;
            wire.handler.mReceiveCallback = Observe;
            wire.handler.mContext = this;
            SuccessOrQuit(otIcmp6RegisterHandler(peer, &wire.handler));
            otIp6SetReceiveCallback(leader.ot, Echo::ReceiveA, &first);
            otIp6SetReceiveCallback(live.ot, Echo::Receive, &first);
        }
        // Consult only B's Network Data. The peer is a passive observer
        // of requests and its route lookup never releases this queue.
        if (installed && !ready && (Now() - installedAt) % 100 == 0)
        {
            uint16_t next;
            const bool lookup = b.Get<NetworkData::Leader>().RouteLookup(first.dst, first.src, next) == kErrorNone;
            otNetworkDataIterator it = OT_NETWORK_DATA_ITERATOR_INIT;
            otExternalRouteConfig route;
            bool learned = false;
            otError error;
            while ((error = otNetDataGetNextRoute(live.ot, &it, &route)) == OT_ERROR_NONE)
                if (lab_repair_ula(&route)) learned = true;
            VerifyOrQuit(error == OT_ERROR_NOT_FOUND && learned == lookup);
            const unsigned elapsed = Now() - installedAt;
            if (learned && !observed)
            {
                observed = true;
                printf("local_route delay_ms=%u wait=%d\n", elapsed, waitRoute);
            }
            if (ingress.holding && elapsed >= holdWindow) ingress.Cancel(Now());
            if (learned && elapsed >= blackoutMs)
            {
                ready = true;
                if (ingress.holding) ingress.Release(b, first.dst, first.src, Now());
            }
            else if (waitRoute && !ingress.holding && !ingress.released) ingress.Hold(Now(), holdWindow);
        }
        if (installed && Now() - installedAt == sendOffset + 1000 * first.sent && first.sent < 30)
        {
            VerifyOrQuit(changed && fresh && candidate == first.dst);
            if (sendPhase >= 0) printf("send_grid id=%u ms=%u\n", first.sent + 1, ms);
            ingress.Ping(b, first.dst, first.src, ++first.sent, Now());
        }
        int state = changed | (valid << 1) | (preferred << 2) | (fresh << 3) | (installed << 4);
        if (state != prior)
        {
            printf("timeline ms=%u changed=%d valid=%d preferred=%d fresh=%d installed=%d\n",
                   ms, changed, valid, preferred, fresh, installed);
            prior = state;
        }
    }

    void Finish(Gateway &leader, Gateway &live, Echo &wire)
    {
        if (!installed) return;
        weight_wire_verify(ingress.queued, ingress.expired, ingress.cancelled, ingress.waited);
        VerifyOrQuit(ingress.submitted + ingress.expired + ingress.cancelled == first.sent);
        if (blackoutMs)
            printf("blackout ms=%u window=%u queued=%u expired=%u cancelled=%u wait_ms=%u\n",
                   blackoutMs, holdWindow, ingress.queued, ingress.expired, ingress.cancelled, ingress.waited);
        unsigned seen = 0;
        for (unsigned id = 1; id <= first.sent; ++id)
        {
            printf("early id=%u peer_ms=%d choice=%c arrival_ms=%d via=%c\n", id,
                   first.peerAt[id] ? int(first.peerAt[id] - installedAt) : -1, selected[id] ? selected[id] : '-',
                   first.arrived[id] ? int(first.arrived[id] - installedAt) : -1, first.via[id] ? first.via[id] : '-');
            if (first.peerAt[id]) ++seen;
            if (first.arrived[id])
                VerifyOrQuit(first.peerAt[id] && first.arrived[id] >= first.peerAt[id]);
        }
        printf("admission sent=%u seen=%u replies=%u first=%u delay_ms=%u via=%c\n", first.sent, seen, first.count,
               first.first, first.first ? first.arrived[first.first] - installedAt : 0,
               first.first ? first.via[first.first] : '-');
        VerifyOrQuit(ready && !ingress.holding && first.sent == 30 && first.count && first.arrived[first.first] >= installedAt);
        // The handler is registered through the later two-address probes.
        wire.handler.mReceiveCallback = Echo::Observe;
        wire.handler.mContext = &wire;
        otIp6SetReceiveCallback(leader.ot, nullptr, nullptr);
        otIp6SetReceiveCallback(live.ot, Echo::Receive, &wire);
    }
};

// Independently observe the peer's mesh-local-source probes and the
// Ethernet path. Only wire packets admitted by lwIP enter OpenThread.
struct AddressTrial
{
    struct Probe
    {
        Ip6::Address target;
        unsigned issued = 0, wireId = 0;
        bool received = false, replied = false;
    } probes[25]{};
    otIcmp6Handler request{}, reply{};
    Ip6::Address source;
    unsigned sent = 0;

    static void Observe(void *ctx, otMessage *, const otMessageInfo *info, const otIcmp6Header *header)
    {
        auto &test = *static_cast<AddressTrial *>(ctx);
        bool echo = header->mType == OT_ICMP6_TYPE_ECHO_REQUEST;
        if (!echo && header->mType != OT_ICMP6_TYPE_ECHO_REPLY) return;
        const auto *bytes = reinterpret_cast<const uint8_t *>(header);
        unsigned id = bytes[4] * 256u + bytes[5];
        if (id < 1000) return;
        id -= 1000;
        VerifyOrQuit(id && id <= test.sent && !header->mCode);
        auto &probe = test.probes[id];
        VerifyOrQuit(otIp6IsAddressEqual(&info->mPeerAddr, echo ? &test.source : &probe.target) &&
                     otIp6IsAddressEqual(&info->mSockAddr, echo ? &probe.target : &test.source));
        if (echo)
        {
            VerifyOrQuit(!probe.received);
            probe.received = true;
        }
        else
        {
            VerifyOrQuit(probe.received && !probe.replied && Now() - probe.issued <= 1000);
            probe.replied = true;
        }
    }

    void Run(Core &sim, Node &b, Node &peer, Gateway &leader, Gateway &live, Echo &wire)
    {
        const auto original = wire.dst;
        auto *p = &peer.GetInstance();
        if (!wire.handler.mContext)
        {
            wire.handler.mReceiveCallback = Echo::Observe;
            wire.handler.mContext = &wire;
            SuccessOrQuit(otIcmp6RegisterHandler(p, &wire.handler));
        }
        source = AsCoreType(otThreadGetMeshLocalEid(live.ot));
        wire.native = &source;
        request.mReceiveCallback = reply.mReceiveCallback = Observe;
        request.mContext = reply.mContext = this;
        SuccessOrQuit(otIcmp6RegisterHandler(p, &request));
        SuccessOrQuit(otIcmp6RegisterHandler(live.ot, &reply));
        otIp6SetReceiveCallback(leader.ot, Echo::ReceiveA, &wire);
        WeightIngress ingress;
        const unsigned start = Now();
        for (unsigned phase = 0; phase < 2; ++phase)
        {
            if (phase) sim.AdvanceTime(310000 - (Now() - start));
            Ip6::Prefix omr, other;
            otRoutePreference pref;
            SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(live.ot, &omr, &pref));
            SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(leader.ot, &other, &pref));
            VerifyOrQuit(omr == other);
            SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(live.ot, &other));
            VerifyOrQuit(other == live.link);
            const bool changed = !(omr == live.omr);
            bool valid = false, preferred = false;
            Ip6::Address current;
            unsigned found = 0;
            for (auto *addr = otIp6GetUnicastAddresses(p); addr; addr = addr->mNext)
            {
                if (addr->mAddressOrigin != OT_ADDRESS_ORIGIN_SLAAC) continue;
                if (otIp6IsAddressEqual(&addr->mAddress, &original))
                {
                    valid = addr->mValid;
                    preferred = addr->mPreferred;
                }
                if (addr->mValid && addr->mPreferred && AsCoreType(&addr->mAddress).MatchesPrefix(omr))
                {
                    current = AsCoreType(&addr->mAddress);
                    ++found;
                }
            }
            VerifyOrQuit(found == 1 && (current == original) != changed);
            unsigned emitted[2]{}, returned[2]{}, direct[2]{};
            for (unsigned target = 0; target < 2; ++target)
            {
                wire.dst = target ? current : original;
                weight_wire_target(wire.dst.mFields.m8);
                for (unsigned i = 0; i < 6; ++i)
                {
                    unsigned id = ++sent;
                    probes[id].target = wire.dst;
                    probes[id].issued = Now();
                    b.SendEchoRequest(wire.dst, 1000 + id, 0, 64, &source);
                    const unsigned count = weight_wire_ping(wire.sent + 1, Now());
                    VerifyOrQuit(count == unsigned(target || !changed));
                    if (count)
                    {
                        ingress.Submit(b, wire.dst, wire.src, 0, ++wire.sent);
                        probes[id].wireId = wire.sent;
                        ++emitted[target];
                    }
                    sim.AdvanceTime(1000);
                }
                for (unsigned id = sent - 5; id <= sent; ++id) direct[target] += probes[id].replied;
                for (unsigned id = wire.sent - emitted[target] + 1; id <= wire.sent; ++id)
                    returned[target] += wire.arrived[id] != 0;
            }
            printf("address phase=%s changed=%d valid=%d preferred=%d old_sent=%u old_replies=%u "
                   "new_sent=%u new_replies=%u direct_old=%u direct_new=%u\n",
                   phase ? "expired" : "overlap", changed, valid, preferred,
                   emitted[0], returned[0], emitted[1], returned[1], direct[0], direct[1]);
        }
        // A response after the nominal one-second window is an explicit
        // failure, including a delayed response to an expired address.
        sim.AdvanceTime(5000);
        for (unsigned id = 1; id <= sent; ++id)
        {
            const auto &probe = probes[id];
            if (probe.wireId)
            {
                VerifyOrQuit(wire.arrived[probe.wireId] && wire.arrived[probe.wireId] - probe.issued <= 1000);
                VerifyOrQuit(wire.peerAt[probe.wireId] && wire.arrived[probe.wireId] >= wire.peerAt[probe.wireId]);
            }
        }
        live.CheckIdentity();
        leader.CheckIdentity();
    }
};
